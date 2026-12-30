import contextlib
import importlib
import io
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

SUMMARY_PATH = ROOT / "public" / "data" / "summary.json"
RECORDS_DIR = ROOT / "public" / "data" / "records"
DETAILED_QUERY = {
    "operacao": "analisar_registros",
    "ano": 2023,
    "uf": "MG",
    "agrupar_por": "causa_acidente",
}


class FakeJsException(Exception):
    """Stands in for the errors that Pyodide raises when a JavaScript promise rejects."""


def rejected(*_args):
    raise FakeJsException("D1_ERROR: exceeded daily quota")


def fake_env(**overrides):
    values = {
        "ANALYST_AI_ENABLED": "true",
        "AI": types.SimpleNamespace(run=rejected),
        "ANALYST_RATE_LIMITER": types.SimpleNamespace(
            limit=lambda _options: types.SimpleNamespace(success=True)
        ),
    }
    return types.SimpleNamespace(**{**values, **overrides})


class WorkerAITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        js_module = types.ModuleType("js")

        def from_entries(entries):
            return dict(entries)

        js_module.Object = types.SimpleNamespace(fromEntries=from_entries)

        pyodide_module = types.ModuleType("pyodide")
        pyodide_module.__path__ = []
        ffi_module = types.ModuleType("pyodide.ffi")
        ffi_module.run_sync = lambda value: value
        ffi_module.JsException = FakeJsException

        def to_js(value, dict_converter):
            if isinstance(value, dict):
                return dict_converter(value.items())
            return value

        ffi_module.to_js = to_js

        workers_module = types.ModuleType("workers")
        workers_module.__path__ = []
        wsgi_module = types.ModuleType("workers.wsgi")
        wsgi_module.entrypoint = lambda app: app
        workers_module.wsgi = wsgi_module

        cls._previous_worker = sys.modules.pop("worker", None)
        with patch.dict(
            sys.modules,
            {
                "js": js_module,
                "pyodide": pyodide_module,
                "pyodide.ffi": ffi_module,
                "workers": workers_module,
                "workers.wsgi": wsgi_module,
            },
        ):
            cls.worker = importlib.import_module("worker")

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("worker", None)
        if cls._previous_worker is not None:
            sys.modules["worker"] = cls._previous_worker

    def test_ai_response_is_used_without_pyodide_conversion(self):
        model_response = {
            "choices": [{
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "consultar_distribuicao",
                                "arguments": json.dumps({
                                    "ano": 2023,
                                    "dimensao": "uf",
                                    "metrica": "acidentes",
                                    "por_pagina": 1,
                                }),
                            },
                        },
                        {
                            "function": {
                                "name": "listar_causas",
                                "arguments": json.dumps({"ano": 2023, "limite": 1}),
                            },
                        },
                    ],
                },
            }],
        }
        ai_calls = []

        def run_ai(model, options, gateway_options):
            self.assertEqual(model, self.worker.MODEL_ID)
            self.assertIn("messages", options)
            self.assertEqual(gateway_options, {"gateway": {"id": "default"}})
            ai_calls.append(options)
            if "tools" in options:
                return model_response
            context = json.loads(options["messages"][1]["content"])
            self.assertEqual(len(context["consultas"]), 2)
            self.assertEqual(context["consultas"][0]["resultado"][0]["valor"], "MG")
            self.assertEqual(context["consultas"][0]["resultado"][0]["acidentes"], 9007)
            self.assertEqual(
                context["consultas"][1]["resultado"][0]["causa"],
                "Reação tardia ou ineficiente do condutor",
            )
            self.assertEqual(context["consultas"][1]["resultado"][0]["acidentes"], 9855)
            return {
                "choices": [{
                    "message": {
                        "content": (
                            "Em 2023, MG teve 9.007 acidentes. A causa registrada mais "
                            "frequente foi Reação tardia ou ineficiente do condutor, "
                            "com 9.855 acidentes."
                        ),
                    },
                }],
            }

        ai_binding = types.SimpleNamespace(run=run_ai)
        rate_limiter = types.SimpleNamespace(
            limit=lambda options: types.SimpleNamespace(success=bool(options))
        )
        env = types.SimpleNamespace(
            ANALYST_AI_ENABLED="true",
            AI=ai_binding,
            ANALYST_RATE_LIMITER=rate_limiter,
        )
        summaries = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))

        def load_distribution(year, state, dimension):
            parts = []
            if year is not None:
                parts.append(f"year_{year}")
            if state is not None:
                parts.append(f"uf_{state}")
            key = "_".join(parts) or "all"
            path = ROOT / "public" / "data" / "analytics" / f"{key}.json"
            return json.loads(path.read_text(encoding="utf-8"))["dimensoes"][dimension]

        with (
            patch.object(self.worker, "load_summaries", return_value=summaries),
            patch.object(
                self.worker,
                "load_analytics_dimension",
                side_effect=load_distribution,
            ),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            response = self.worker.app.test_client().post(
                "/api/analista/perguntar",
                json={
                    "pergunta": (
                        "Qual estado teve mais acidentes em 2023 e qual a maior causa "
                        "nesse período?"
                    ),
                },
                environ_overrides={
                    "workers.env": env,
                    "HTTP_CF_CONNECTING_IP": "203.0.113.42",
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["status"], "respondida")
        self.assertEqual(len(payload["consultas"]), 2)
        self.assertEqual(payload["consulta"][0]["operacao"], "consultar_distribuicao")
        self.assertEqual(payload["consulta"][1]["operacao"], "listar_causas")
        self.assertEqual(payload["resultado"][0][0]["valor"], "MG")
        self.assertEqual(payload["resultado"][1][0]["causa"], "Reação tardia ou ineficiente do condutor")
        self.assertIn("MG teve 9.007 acidentes", payload["resposta"])
        self.assertIn("9.855 acidentes", payload["resposta"])
        self.assertNotIn("Fonte:", payload["resposta"])
        self.assertIn("Dados PRF pré-processados", payload["fonte"])
        self.assertEqual(len(ai_calls), 2)
        event_line = output.getvalue()
        event = json.loads(event_line)
        self.assertEqual(event["event"], "analyst_request")
        self.assertEqual(event["outcome"], "respondida")
        self.assertEqual(event["ai_calls"], 2)
        self.assertEqual(event["d1_queries"], 0)
        self.assertNotIn("203.0.113.42", event_line)
        self.assertNotIn("Qual estado teve", event_line)

    def test_macro_filters_select_the_matching_summary_and_map_assets(self):
        client = self.worker.app.test_client()
        summaries = {
            "year_2023_uf_MG": {"stats_gerais": {"total_acidentes": 17}},
        }
        with patch.object(self.worker, "load_summaries", return_value=summaries):
            response = client.get("/api/stats_gerais?ano=2023&uf=mg")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"total_acidentes": 17})

        requested_assets = []
        asset_response = types.SimpleNamespace(
            status=200,
            bytes=lambda: b"[]",
        )
        with patch.object(
            self.worker,
            "asset_response",
            side_effect=lambda path: requested_assets.append(path) or asset_response,
        ):
            response = client.get("/api/mapa?ano=2023&uf=mg")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(requested_assets, ["data/maps/year_2023_uf_MG.json"])

    def test_macro_filter_api_rejects_invalid_year_and_state(self):
        client = self.worker.app.test_client()
        for query in ("ano=2016", "uf=XX"):
            with self.subTest(query=query):
                response = client.get(f"/api/stats_gerais?{query}")
                self.assertEqual(response.status_code, 400)
                self.assertIn("erro", response.get_json())

    def test_d1_binding_handles_detailed_deterministic_queries(self):
        calls = []

        class FakeRows:
            def __init__(self, rows):
                self.rows = rows

            def to_py(self):
                return self.rows

        class FakeStatement:
            def __init__(self, sql):
                self.sql = sql
                self.parameters = ()

            def bind(self, *parameters):
                self.parameters = parameters
                return self

            def all(self):
                calls.append((self.sql, self.parameters))
                rows = [{
                    "valor": "Acúmulo de água",
                    "acidentes": 1,
                    "mortes": 1,
                    "feridos": 1,
                    "feridos_leves": 1,
                    "feridos_graves": 0,
                    "pessoas": 3,
                    "ilesos": 1,
                    "ignorados": 0,
                    "veiculos": 2,
                    "total_registros": 1,
                    "total_categorias": 1,
                }]
                return types.SimpleNamespace(results=FakeRows(rows))

        database = types.SimpleNamespace(
            prepare=lambda sql: FakeStatement(sql)
        )
        env = fake_env(DB=database)
        client = self.worker.app.test_client()
        with (
            patch.object(self.worker, "load_summaries", return_value={}),
            patch.object(
                self.worker,
                "load_record_manifest",
                side_effect=AssertionError("D1 must not read the JSON manifest"),
            ),
        ):
            response = client.post(
                "/api/analista/consulta",
                json={
                    "operacao": "analisar_registros",
                    "ano": 2023,
                    "uf": "MG",
                    "agrupar_por": "causa_acidente",
                    "metrica": "acidentes",
                    "limite": 1,
                },
                environ_overrides={"workers.env": env},
            )

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["resultado"][0]["valor"], "Acúmulo de água")
        self.assertEqual(result["total_registros"], 1)
        self.assertEqual(result["total_categorias"], 1)
        # Every scan counts against the D1 daily quota, so one query must be enough.
        self.assertEqual(len(calls), 1)
        self.assertIn("ano = ?", calls[0][0])
        self.assertIn("uf_norm = ?", calls[0][0])

    def test_swapped_dates_of_d1_are_detected_once_and_only_when_needed(self):
        env = fake_env(DB=object())
        client = self.worker.app.test_client()
        with (
            patch.object(self.worker, "_swapped_dates_cache", None),
            patch.object(self.worker, "load_summaries", return_value={}),
            patch.object(self.worker, "has_swapped_dates", return_value=True) as detect,
            patch.object(self.worker, "analyze_d1_records", return_value={
                "filtros": {}, "resultado": [],
            }) as analyze,
        ):
            for filters in ({"br": "101"}, {"mes": "11"}, {"data_inversa": "05/02/2023"}):
                response = client.post(
                    "/api/analista/consulta",
                    json={"operacao": "analisar_registros", "ano": 2023, "filtros": filters,
                          "agrupar_por": "uf"},
                    environ_overrides={"workers.env": env},
                )
                self.assertEqual(response.status_code, 200)
        self.assertEqual([call.args[2] for call in analyze.call_args_list], [False, True, True])
        self.assertEqual(detect.call_count, 1)

    def test_errors_are_always_json_in_portuguese(self):
        client = self.worker.app.test_client()
        with (
            patch.dict(self.worker.app.config, {"PROPAGATE_EXCEPTIONS": False}),
            patch.object(self.worker, "load_summaries", side_effect=ZeroDivisionError),
            self.assertLogs(self.worker.app.logger, level="ERROR"),
        ):
            unexpected = client.get("/api/stats_gerais")
        for expected, response, message in (
            (500, unexpected, "Erro interno"),
            (404, client.get("/api/inexistente"), "não encontrado"),
            (405, client.get("/api/analista/consulta"), "Método não permitido"),
            (400, client.post("/api/analista/consulta", data="{", content_type="application/json"), "JSON"),
            (413, client.post("/api/analista/consulta", json={"operacao": "x" * 20_000}), "tamanho"),
        ):
            with self.subTest(status=expected):
                self.assertEqual(response.status_code, expected)
                self.assertIn(message, response.get_json()["erro"])
        self.assertIn("POST", client.get("/api/analista/consulta").headers["Allow"])

    def test_pagination_rejects_unusual_digits_and_huge_numbers(self):
        client = self.worker.app.test_client()
        manifest = json.loads((RECORDS_DIR / "manifest.json").read_text(encoding="utf-8"))
        with (
            patch.object(self.worker, "load_record_manifest", return_value=manifest),
            patch.object(self.worker, "load_summaries", return_value={}),
        ):
            for route, query in (("/api/registros", {}), ("/api/distribuicao", {"dimensao": "uf"})):
                for page in ("²", "٣", "9" * 5000, "-1", "1.0"):
                    with self.subTest(route=route, page=page[:5]):
                        response = client.get(route, query_string={**query, "pagina": page})
                        self.assertEqual(response.status_code, 400)
                        self.assertIn("pagina", response.get_json()["erro"])

    def test_detailed_queries_share_the_rate_limit_protection(self):
        keys = []
        limiter = types.SimpleNamespace(
            limit=lambda options: keys.append(options["key"]) or types.SimpleNamespace(success=False)
        )
        client = self.worker.app.test_client()

        def post(payload):
            return client.post(
                "/api/analista/consulta",
                json=payload,
                environ_overrides={
                    "workers.env": fake_env(ANALYST_RATE_LIMITER=limiter),
                    "HTTP_CF_CONNECTING_IP": "203.0.113.42",
                },
            )

        self.assertEqual(post(DETAILED_QUERY).status_code, 429)
        self.assertEqual(keys, ["consulta:203.0.113.42"])
        summaries = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
        with patch.object(self.worker, "load_summaries", return_value=summaries):
            self.assertEqual(post({"operacao": "consultar_resumo"}).status_code, 200)
        self.assertEqual(len(keys), 1)

    def test_binding_failures_become_temporary_errors(self):
        client = self.worker.app.test_client()
        question = "Qual causa teve mais acidentes com chuva na BR-116 em MG em 2023?"
        env = fake_env(DB=types.SimpleNamespace(prepare=rejected))
        cases = (
            (503, "/api/analista/consulta", DETAILED_QUERY, None),
            (503, "/api/analista/perguntar", {"pergunta": question}, "data_error"),
            (502, "/api/analista/perguntar", {"pergunta": "Quantos acidentes em 2022?"}, "ai_error"),
        )
        for expected, route, payload, outcome in cases:
            with (
                self.subTest(route=route, status=expected),
                patch.object(self.worker, "load_summaries", return_value={}),
                self.assertLogs(self.worker.app.logger, level="ERROR"),
                contextlib.redirect_stdout(io.StringIO()) as output,
            ):
                response = client.post(
                    route, json=payload, environ_overrides={"workers.env": env}
                )
                self.assertEqual(response.status_code, expected)
                self.assertIn("indisponível", response.get_json()["erro"])
                self.assertNotIn("quota", response.get_json()["erro"])
                if outcome:
                    self.assertEqual(json.loads(output.getvalue())["outcome"], outcome)

    def test_analyst_event_is_one_json_line_apart_from_the_errors(self):
        errors = io.StringIO()
        with (
            patch.object(self.worker, "load_summaries", return_value={}),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            response = self.worker.app.test_client().post(
                "/api/analista/perguntar",
                json={"pergunta": "Quais os acidentes mais impactantes?"},
                environ_overrides={"workers.env": fake_env(), "wsgi.errors": errors},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(errors.getvalue(), "")
        self.assertEqual(output.getvalue().count("\n"), 1)
        event = json.loads(output.getvalue())
        self.assertEqual(event["event"], "analyst_request")
        self.assertEqual(event["outcome"], "esclarecimento")

    def test_common_filtered_cause_question_uses_deterministic_path(self):
        ai_calls = []

        def run_ai(*args):
            ai_calls.append(args)
            raise AssertionError("A pergunta deveria usar a rota determinística.")

        env = types.SimpleNamespace(
            ANALYST_AI_ENABLED="true",
            AI=types.SimpleNamespace(run=run_ai),
            ANALYST_RATE_LIMITER=types.SimpleNamespace(
                limit=lambda options: types.SimpleNamespace(success=bool(options))
            ),
        )
        summaries = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
        manifest = json.loads((RECORDS_DIR / "manifest.json").read_text(encoding="utf-8"))

        def load_chunk(path):
            return json.loads((RECORDS_DIR / path).read_text(encoding="utf-8"))

        with (
            patch.object(self.worker, "load_summaries", return_value=summaries),
            patch.object(self.worker, "load_record_manifest", return_value=manifest),
            patch.object(self.worker, "load_record_chunk", side_effect=load_chunk),
        ):
            response = self.worker.app.test_client().post(
                "/api/analista/perguntar",
                json={
                    "pergunta": (
                        "Qual causa teve mais acidentes com chuva na BR-116 "
                        "em MG em 2023?"
                    ),
                },
                environ_overrides={"workers.env": env},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["status"], "respondida")
        self.assertEqual(payload["consultas"][0]["operacao"], "analisar_registros")
        self.assertEqual(payload["consultas"][0]["total_registros"], 85)
        self.assertIn("causa registrada mais frequente", payload["resposta"])
        self.assertEqual(ai_calls, [])


if __name__ == "__main__":
    unittest.main()
