"""Cloudflare Worker entry point for the PRF dashboard."""

import json
import time

from flask import Flask, Response, abort, jsonify, request
from js import Object
from pyodide.ffi import JsException, run_sync, to_js
from werkzeug.exceptions import HTTPException
from workers import wsgi

from analyst_ai import (
    MODEL_ID,
    AnalystAIError,
    analyze_question,
    is_ai_enabled,
    validate_question,
)
from analyst_queries import (
    QueryDataError,
    QueryValidationError,
    execute_query,
    source_for_backend,
)
from data_schema import ANALYTIC_DIMENSIONS
from d1_record_queries import analyze_d1_records, has_swapped_dates, uses_dates
from record_queries import (
    RecordDataError,
    RecordValidationError,
    analyze_records,
    query_records,
)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
_summary_cache = None
_record_manifest_cache = None
_swapped_dates_cache = None

YEARS = {str(year) for year in range(2017, 2025)}
STATES = {
    "AC", "AL", "AP", "AM", "BA", "CE", "DF", "ES", "GO", "MA",
    "MT", "MS", "MG", "PA", "PB", "PR", "PE", "PI", "RJ", "RN",
    "RS", "RO", "RR", "SC", "SP", "SE", "TO",
}
DEFAULT_ERROR_MESSAGES = {
    400: "Requisição inválida. Envie um JSON bem formado.",
    404: "Endereço não encontrado.",
    405: "Método não permitido para este endereço.",
    413: "O corpo da requisição ultrapassa o tamanho permitido.",
    500: "Erro interno ao processar a requisição.",
}


def filter_key():
    year = request.args.get("ano", "")
    state = request.args.get("uf", "").upper()
    if year and year not in YEARS:
        abort(400, description="Ano inválido. Use um ano entre 2017 e 2024.")
    if state and state not in STATES:
        abort(400, description="UF inválida.")
    return filter_key_for(year or None, state or None)


def filter_key_for(year, state):
    parts = []
    if year is not None:
        parts.append(f"year_{year}")
    if state is not None:
        parts.append(f"uf_{state}")
    return "_".join(parts) or "all"


def asset_response(path):
    """Read one prebuilt static asset through the Workers Static Assets binding."""
    assets = request.environ["workers.env"].ASSETS
    return run_sync(assets.fetch(f"https://assets.local/{path}"))


def load_summaries():
    global _summary_cache
    if _summary_cache is None:
        response = asset_response("data/summary.json")
        if response.status >= 400:
            abort(503, description="Dados não encontrados. Gere-os com tools/build_data.py.")
        _summary_cache = json.loads(run_sync(response.text()))
    return _summary_cache


def load_analytics_dimension(year, state, dimension):
    if dimension not in ANALYTIC_DIMENSIONS:
        raise QueryValidationError("Dimensão inválida.")
    key = filter_key_for(year, state)
    response = asset_response(f"data/analytics/{key}.json")
    if response.status >= 400:
        raise QueryDataError("Dados das distribuições não foram gerados.")
    try:
        analytics = json.loads(run_sync(response.text()))
    except (TypeError, ValueError) as error:
        raise QueryDataError("Arquivo de distribuições inválido.") from error
    dimensions = analytics.get("dimensoes") if isinstance(analytics, dict) else None
    values = dimensions.get(dimension) if isinstance(dimensions, dict) else None
    if not isinstance(values, list):
        raise QueryDataError(f"Distribuição preparada ausente para '{dimension}'.")
    return values


def load_record_manifest():
    global _record_manifest_cache
    if _record_manifest_cache is None:
        response = asset_response("data/records/manifest.json")
        if response.status >= 400:
            abort(503, description="Manifesto de registros ausente. Gere os dados com tools/build_data.py.")
        try:
            _record_manifest_cache = json.loads(run_sync(response.text()))
        except (TypeError, ValueError) as error:
            raise RecordDataError("Manifesto de registros inválido.") from error
    return _record_manifest_cache


def load_record_chunk(path):
    response = asset_response(f"data/records/{path}")
    if response.status >= 400:
        raise RecordDataError("Bloco de registros ausente. Gere novamente os dados preparados.")
    try:
        return json.loads(run_sync(response.text()))
    except (TypeError, ValueError) as error:
        raise RecordDataError("Bloco de registros inválido.") from error


def analyze_prepared_records(query, telemetry=None):
    env = request.environ["workers.env"]
    database = getattr(env, "DB", None)
    if database is not None:
        def execute_d1(sql, parameters):
            started_at = time.perf_counter()
            try:
                statement = database.prepare(sql)
                if parameters:
                    statement = statement.bind(*parameters)
                result = run_sync(statement.all())
                rows = getattr(result, "results", None)
                if rows is not None and hasattr(rows, "to_py"):
                    rows = rows.to_py()
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise RecordDataError("A consulta D1 retornou linhas inválidas.")
                return rows
            except JsException as error:
                app.logger.error("Falha na consulta D1: %s", error)
                raise RecordDataError(
                    "A consulta detalhada está indisponível no momento. Tente novamente mais tarde."
                ) from error
            finally:
                if telemetry is not None:
                    telemetry["d1_queries"] += 1
                    telemetry["d1_duration_ms"] += round(
                        (time.perf_counter() - started_at) * 1000
                    )

        global _swapped_dates_cache
        if telemetry is not None:
            telemetry["record_backend"] = "d1"
        swapped_dates = False
        if uses_dates(query):
            if _swapped_dates_cache is None:
                _swapped_dates_cache = has_swapped_dates(execute_d1)
            swapped_dates = _swapped_dates_cache
        return {
            **analyze_d1_records(query, execute_d1, swapped_dates),
            "backend": "Cloudflare D1",
        }
    if telemetry is not None:
        telemetry["record_backend"] = "json"
    return {
        **analyze_records(
            load_record_manifest(),
            query,
            load_record_chunk,
        ),
        "backend": "JSON Static Assets",
    }


def enforce_rate_limit(scope=""):
    """Count one call per IP; detailed queries and questions use separate counters."""
    rate_limiter = getattr(request.environ["workers.env"], "ANALYST_RATE_LIMITER", None)
    if rate_limiter is None:
        abort(503, description="Proteção contra excesso de chamadas não configurada.")
    client = request.headers.get("CF-Connecting-IP") or "anonymous"
    options = to_js({"key": f"{scope}{client}"}, dict_converter=Object.fromEntries)
    try:
        success = getattr(run_sync(rate_limiter.limit(options)), "success", None)
    except JsException as error:
        app.logger.error("Falha no limite de chamadas: %s", error)
        success = None
    if success is None:
        abort(503, description="Não foi possível verificar o limite de chamadas.")
    if not bool(success):
        abort(429, description="Limite de consultas atingido. Tente novamente em um minuto.")


def load_analytics_for_request():
    payload = {"operacao": "consultar_distribuicao"}
    for field in ("ano", "uf", "dimensao", "metrica", "pagina", "por_pagina"):
        value = request.args.get(field)
        if value is not None and value != "":
            payload[field] = value
    return execute_query(
        load_summaries(),
        payload,
        distribution_loader=load_analytics_dimension,
    )


def summary_value(name):
    key = filter_key()
    entry = load_summaries().get(key)
    if entry is None:
        abort(503, description="Dados do dashboard ausentes para este filtro.")
    return jsonify(entry[name])


@app.get("/api/stats_gerais")
def stats_gerais():
    return summary_value("stats_gerais")


@app.get("/api/acidentes_por_ano")
def acidentes_por_ano():
    return summary_value("acidentes_por_ano")


@app.get("/api/mortos_por_ano")
def mortos_por_ano():
    return summary_value("mortos_por_ano")


@app.get("/api/causas")
def top_causas():
    return summary_value("causas")


@app.get("/api/estados")
def acidentes_ufs():
    return summary_value("estados")


@app.get("/api/taxa_severidade")
def taxa_severidade():
    return summary_value("taxa_severidade")


@app.get("/api/heatmap_horarios")
def heatmap_horarios():
    return summary_value("heatmap_horarios")


@app.get("/api/ranking_estados")
def ranking_estados():
    return summary_value("ranking_estados")


@app.post("/api/analista/consulta")
def consulta_analista():
    if not request.is_json:
        abort(400, description="Envie o corpo da consulta com Content-Type application/json.")
    payload = request.get_json()
    if isinstance(payload, dict) and payload.get("operacao") == "analisar_registros":
        enforce_rate_limit("consulta:")
    try:
        result = execute_query(
            load_summaries(),
            payload,
            distribution_loader=load_analytics_dimension,
            record_analyzer=analyze_prepared_records,
        )
    except (QueryValidationError, RecordValidationError) as error:
        abort(400, description=str(error))
    except (QueryDataError, RecordDataError) as error:
        abort(503, description=str(error))
    result["fonte"] = source_for_backend(result.get("backend"))
    return jsonify(result)


@app.get("/api/analista/status")
def status_analista():
    env = request.environ["workers.env"]
    return jsonify({"habilitado": is_ai_enabled(env)})


@app.post("/api/analista/perguntar")
def perguntar_analista():
    if not request.is_json:
        abort(400, description="Envie a pergunta com Content-Type application/json.")
    payload = request.get_json()
    if not isinstance(payload, dict) or set(payload) != {"pergunta"}:
        abort(400, description="O corpo deve conter somente o campo 'pergunta'.")
    try:
        question = validate_question(payload["pergunta"])
    except QueryValidationError as error:
        abort(400, description=str(error))

    env = request.environ["workers.env"]
    if getattr(env, "ANALYST_AI_ENABLED", "false") != "true":
        abort(503, description="O analista com IA está desativado.")
    ai_binding = getattr(env, "AI", None)
    if ai_binding is None:
        abort(503, description="Binding Workers AI não configurado.")
    enforce_rate_limit()

    started_at = time.perf_counter()
    telemetry = {
        "ai_calls": 0,
        "ai_duration_ms": 0,
        "d1_queries": 0,
        "d1_duration_ms": 0,
        "record_backend": None,
        "operations": [],
    }
    outcome = "error"

    def log_analyst_event():
        event = {
            "event": "analyst_request",
            "outcome": outcome,
            "http_status": {
                "respondida": 200,
                "recusada": 200,
                "esclarecimento": 200,
                "ai_error": 502,
                "data_error": 503,
                "unexpected_error": 500,
            }.get(outcome),
            "duration_ms": round((time.perf_counter() - started_at) * 1000),
            **telemetry,
        }
        ray_id = request.headers.get("CF-Ray")
        if ray_id:
            event["ray_id"] = ray_id
        # app.logger drops INFO, and the runtime reports what goes to stderr as an error.
        print(json.dumps(event, ensure_ascii=False, sort_keys=True), flush=True)

    def infer(options):
        inference_started_at = time.perf_counter()
        telemetry["ai_calls"] += 1
        try:
            js_options = to_js(options, dict_converter=Object.fromEntries)
            gateway_options = to_js(
                {"gateway": {"id": "default"}},
                dict_converter=Object.fromEntries,
            )
            return run_sync(
                ai_binding.run(MODEL_ID, js_options, gateway_options)
            )
        except JsException as error:
            app.logger.error("Falha no Workers AI: %s", error)
            raise AnalystAIError(
                "O serviço de IA está indisponível no momento. Tente novamente em instantes."
            ) from error
        finally:
            telemetry["ai_duration_ms"] += round(
                (time.perf_counter() - inference_started_at) * 1000
            )

    def analyze_records_for_request(query):
        return analyze_prepared_records(query, telemetry)

    try:
        result = analyze_question(
            question,
            load_summaries(),
            infer,
            distribution_loader=load_analytics_dimension,
            record_analyzer=analyze_records_for_request,
        )
    except AnalystAIError as error:
        outcome = "ai_error"
        abort(502, description=str(error))
    except (QueryDataError, RecordDataError) as error:
        outcome = "data_error"
        abort(503, description=str(error))
    except HTTPException:
        # The asset loaders abort with 503 when a prepared file is missing.
        outcome = "data_error"
        raise
    except Exception:
        outcome = "unexpected_error"
        raise
    else:
        outcome = result.get("status", "success")
        telemetry["operations"] = [
            item["operacao"]
            for item in result.get("consultas", [])
            if isinstance(item, dict) and isinstance(item.get("operacao"), str)
        ]
        return jsonify(result)
    finally:
        log_analyst_event()


@app.get("/api/mapa")
def mapa_acidentes():
    key = filter_key()
    response = asset_response(f"data/maps/{key}.json")
    if response.status >= 400:
        abort(503, description="Dados do mapa ausentes. Gere-os com tools/build_data.py.")
    return Response(
        run_sync(response.bytes()),
        status=response.status,
        content_type="application/json; charset=utf-8",
    )


@app.get("/api/tabela_detalhada")
def tabela_detalhada():
    key = filter_key()
    response = asset_response(f"data/tables/{key}.json")
    if response.status >= 400:
        abort(503, description="Dados da tabela ausentes. Gere-os com tools/build_data.py.")
    return Response(
        run_sync(response.bytes()),
        status=response.status,
        content_type="application/json; charset=utf-8",
    )


@app.get("/api/distribuicao")
def distribuicao():
    try:
        return jsonify(load_analytics_for_request())
    except QueryValidationError as error:
        abort(400, description=str(error))
    except QueryDataError as error:
        abort(503, description=str(error))


@app.get("/api/registros")
def registros():
    try:
        result = query_records(
            load_record_manifest(),
            request.args.get("ano"),
            request.args.get("uf"),
            request.args.get("pagina"),
            request.args.get("por_pagina"),
            load_record_chunk,
        )
    except RecordValidationError as error:
        abort(400, description=str(error))
    except RecordDataError as error:
        abort(503, description=str(error))
    return jsonify(result)


@app.errorhandler(HTTPException)
def json_error(error):
    description = error.description
    if description == type(error).description:
        # The framework default is in English and speaks about browsers and proxies.
        description = DEFAULT_ERROR_MESSAGES.get(error.code, "Recurso indisponível.")
    response = error.get_response()
    response.data = json.dumps({"erro": description}, ensure_ascii=False)
    response.content_type = "application/json"
    return response


Default = wsgi.entrypoint(app)
