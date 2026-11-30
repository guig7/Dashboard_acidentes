"""Workers AI query planning and grounded response synthesis."""

import json
import re
import unicodedata
from collections.abc import Callable, Mapping
from typing import cast

from analyst_queries import (
    ANALYTIC_DIMENSIONS,
    DISTRIBUTION_METRICS,
    METRICS,
    DistributionLoader,
    QueryDataError,
    RecordAnalyzer,
    QueryValidationError,
    SOURCE,
    STATES,
    execute_query,
    source_for_backend,
)
from data_schema import (
    RECORD_FIELD_DESCRIPTIONS,
    RECORD_FILTER_FIELDS,
    RECORD_FLOAT_FIELDS,
    RECORD_GROUPABLE_FIELDS,
    RECORD_INTEGER_FIELDS,
    RECORD_OUTPUT_FIELDS,
)
from record_queries import RecordDataError, RecordScopeError, RecordValidationError

MODEL_ID = "@cf/zai-org/glm-4.7-flash"
MAX_QUESTION_LENGTH = 500
MAX_TOOL_CALLS = 5
MAX_RECORD_TOOL_CALLS = 2
MAX_PLAN_COMPLETION_TOKENS = 512
MAX_ANSWER_COMPLETION_TOKENS = 700
MAX_ANSWER_LENGTH = 2000

_STATE_ENUM = sorted(STATES)
_METRIC_ENUM = list(METRICS)
_RECORD_FILTER_PROPERTIES = {}
for _field in sorted(RECORD_FILTER_FIELDS):
    if _field in RECORD_INTEGER_FIELDS:
        _field_type = "integer"
    elif _field in RECORD_FLOAT_FIELDS:
        _field_type = "number"
    else:
        _field_type = "string"
    _RECORD_FILTER_PROPERTIES[_field] = {
        "type": _field_type,
        "description": RECORD_FIELD_DESCRIPTIONS[_field],
    }

_REFUSAL_REASONS = {
    "fora_do_escopo": "Não consigo responder a essa pergunta com as consultas disponíveis no painel.",
    "previsao_futura": "O painel contém registros históricos e não permite prever acidentes futuros.",
    "sem_denominador_de_exposicao": "O painel não contém dados de exposição ao tráfego para calcular risco por veículo ou distância.",
    "dados_insuficientes": "Não encontrei dados suficientes no painel para responder a essa pergunta.",
    "recorte_amplo": (
        "Para consultar registros individuais, informe um ano ou uma UF; para recortes "
        "maiores, especifique ambos."
    ),
}

_TOOL_DEFINITIONS = [
    {
        "name": "consultar_resumo",
        "description": "Consulta totais de acidentes, mortes e feridos no período selecionado.",
        "parameters": {
            "type": "object",
            "properties": {
                "ano": {"type": "integer", "minimum": 2017, "maximum": 2024},
                "uf": {"type": "string", "enum": _STATE_ENUM},
                "metrica": {"type": "string", "enum": _METRIC_ENUM},
            },
        },
    },
    {
        "name": "comparar_estados",
        "description": "Compara uma métrica entre duas ou mais UFs, opcionalmente em um ano.",
        "parameters": {
            "type": "object",
            "properties": {
                "ano": {"type": "integer", "minimum": 2017, "maximum": 2024},
                "ufs": {
                    "type": "array",
                    "items": {"type": "string", "enum": _STATE_ENUM},
                    "minItems": 2,
                    "maxItems": 10,
                },
                "metrica": {"type": "string", "enum": _METRIC_ENUM},
            },
            "required": ["ufs", "metrica"],
        },
    },
    {
        "name": "listar_causas",
        "description": (
            "Lista as causas registradas mais frequentes no período. Para identificar "
            "a causa com mais acidentes, use limite=1."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ano": {"type": "integer", "minimum": 2017, "maximum": 2024},
                "uf": {"type": "string", "enum": _STATE_ENUM},
                "limite": {"type": "integer", "minimum": 1, "maximum": 10},
            },
        },
    },
    {
        "name": "consultar_serie",
        "description": "Consulta uma série anual de acidentes ou mortes.",
        "parameters": {
            "type": "object",
            "properties": {
                "uf": {"type": "string", "enum": _STATE_ENUM},
                "metrica": {"type": "string", "enum": sorted(METRICS)},
                "ano_inicio": {"type": "integer", "minimum": 2017, "maximum": 2024},
                "ano_fim": {"type": "integer", "minimum": 2017, "maximum": 2024},
            },
            "required": ["metrica"],
        },
    },
    {
        "name": "consultar_distribuicao",
        "description": (
            "Consulta distribuições históricas por categorias, inclusive condição "
            "meteorológica e UF/estado. "
            "Use quando perguntarem qual categoria tem mais ou menos acidentes, mortes "
            "ou feridos. Para clima associado ao maior número de mortes, use "
            "dimensao='condicao_metereologica', metrica='mortes' e por_pagina=1. "
            "Interprete 'causou' como mortes registradas naquela condição, sem inferir "
            "causalidade; não recuse essa comparação por causa dessa palavra. "
            "Para causas registradas associadas ao maior número de mortes, use "
            "dimensao='causa_acidente', metrica='mortes' e por_pagina=5; isso soma "
            "as mortes dos acidentes em cada categoria e não afirma causalidade. "
            "Para saber qual estado teve mais acidentes em um ano, use "
            "dimensao='uf', metrica='acidentes' e por_pagina=1."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ano": {"type": "integer", "minimum": 2017, "maximum": 2024},
                "uf": {"type": "string", "enum": _STATE_ENUM},
                "dimensao": {
                    "type": "string",
                    "enum": sorted(ANALYTIC_DIMENSIONS),
                },
                "metrica": {
                    "type": "string",
                    "enum": sorted(DISTRIBUTION_METRICS),
                },
                "pagina": {"type": "integer", "minimum": 1},
                "por_pagina": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": ["dimensao", "metrica"],
        },
    },
    {
        "name": "analisar_registros",
        "description": (
            "Busca registros individuais e cruza vários filtros da base, ou agrupa os "
            "registros por um campo. Para uma agregação de todo o período, use um filtro "
            "exato e um campo de agrupamento em uma única chamada; não divida a consulta "
            "por ano. No D1, esse agrupamento é executado pelo banco; no leitor JSON, "
            "buscas amplas continuam sujeitas ao limite de escopo. Use esta operação para "
            "perguntas que combinem condições, BR, município, causa, data, horário ou km."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "ano": {"type": "integer", "minimum": 2017, "maximum": 2024},
                "uf": {"type": "string", "enum": _STATE_ENUM},
                "filtros": {
                    "type": "object",
                    "properties": _RECORD_FILTER_PROPERTIES,
                    "additionalProperties": False,
                    "description": (
                        "Filtros exatos por coluna; textos ignoram diferenças de caixa e "
                        "acentos. Para BR, informe apenas o número."
                    ),
                },
                "data_inicio": {
                    "type": "string",
                    "pattern": r"^\d{2}/\d{2}/\d{4}$",
                    "description": "Início inclusivo, no formato DD/MM/AAAA.",
                },
                "data_fim": {
                    "type": "string",
                    "pattern": r"^\d{2}/\d{2}/\d{4}$",
                    "description": "Fim inclusivo, no formato DD/MM/AAAA.",
                },
                "km_min": {"type": "number", "minimum": 0},
                "km_max": {"type": "number", "minimum": 0},
                "agrupar_por": {
                    "type": "string",
                    "enum": sorted(RECORD_GROUPABLE_FIELDS),
                    "description": "Campo usado para agrupar e comparar os resultados.",
                },
                "metrica": {
                    "type": "string",
                    "enum": sorted(DISTRIBUTION_METRICS),
                },
                "limite": {"type": "integer", "minimum": 1, "maximum": 10},
                "campos": {
                    "type": "array",
                    "items": {
                        "type": "string",
                        "enum": sorted(RECORD_OUTPUT_FIELDS),
                    },
                    "minItems": 1,
                    "maxItems": len(RECORD_OUTPUT_FIELDS),
                },
            },
        },
    },
    {
        "name": "recusar_pergunta",
        "description": "Use quando a pergunta não puder ser respondida com os dados do painel.",
        "parameters": {
            "type": "object",
            "properties": {
                "motivo": {
                    "type": "string",
                    "enum": sorted(_REFUSAL_REASONS),
                },
            },
            "required": ["motivo"],
        },
    },
]

TOOLS = [
    {"type": "function", "function": definition}
    for definition in _TOOL_DEFINITIONS
]
_TOOLS_BY_NAME = {
    tool["function"]["name"]: tool["function"]
    for tool in TOOLS
}
_RECORD_FIELD_GUIDE = "; ".join(
    f"{field}: {description}"
    for field, description in RECORD_FIELD_DESCRIPTIONS.items()
)
_SYSTEM_PROMPT = (
    "Você classifica perguntas sobre um painel de acidentes da PRF no Brasil, "
    "com dados de 2017 a 2024. Identifique todas as partes da pergunta e selecione "
    "uma chamada de ferramenta para cada parte, com no máximo cinco chamadas. "
    "Não responda apenas a primeira parte de uma pergunta composta. "
    "Extraia somente filtros explicitamente pedidos; nunca invente um ano ou UF. "
    "Use consultar_serie para séries anuais das métricas disponíveis. "
    "Use consultar_distribuicao para comparar categorias, inclusive condições meteorológicas "
    "e UFs. Se perguntarem qual clima/condição meteorológica teve mais mortes, inclusive "
    "com a formulação 'causou mais mortes', consulte a dimensão condicao_metereologica "
    "com metrica='mortes' e por_pagina=1. Interprete a pergunta como 'em qual condição "
    "foram registradas mais mortes'; não recuse por falta de dados nem afirme que o clima "
    "causou as mortes. Se perguntarem qual estado/UF teve mais acidentes, mortes ou feridos em um ano, "
    "use dimensao='uf' e por_pagina=1; por exemplo, 'Qual o estado com mais acidentes em "
    "2020?' corresponde a ano=2020, dimensao='uf', metrica='acidentes', por_pagina=1. "
    "Não recuse essas perguntas por falta de dados: há distribuições por UF preparadas. "
    "Se perguntarem pelas maiores causas de mortes, ou qual causa registrada está associada "
    "a mais mortes, use uma única consulta_distribuicao com dimensao='causa_acidente', "
    "metrica='mortes', por_pagina=5 e página 1. Resuma o ranking como causas registradas "
    "nos acidentes com mortes, sem afirmar que causaram as mortes; não use listar_causas, "
    "que ordena por acidentes, nem recuse por falta de dados. "
    "Para pergunta composta como 'Qual estado teve mais acidentes em 2023 e qual a maior "
    "causa nesse período?', chame consultar_distribuicao para a UF e listar_causas com "
    "ano=2023 e limite=1. "
    "Para saber qual UF teve mais acidentes classificados como 'Com Vítimas Fatais' em "
    "todo o período, faça uma única chamada analisar_registros com filtros="
    "{'classificacao_acidente':'Com Vítimas Fatais'}, agrupar_por='uf', "
    "metrica='acidentes' e limite=1. Omita ano e UF, não divida por ano e não confunda "
    "quantidade de acidentes fatais com quantidade de mortes. "
    "Use analisar_registros quando a pergunta combinar filtros de campos ou pedir "
    "detalhes de ocorrências. Para amostras ou buscas de registros, informe ano ou UF, "
    "prefira ambos; para agregações de todo o período, use filtro exato e agrupamento "
    "em uma única chamada. Use data_inicio/data_fim ou km_min/km_max para faixas. "
    "Use agrupar_por para "
    "comparar vários valores dentro do recorte; sem agrupamento, selecione em campos "
    "apenas as colunas úteis. Para perguntas gerais sem recorte, prefira as distribuições "
    "já preparadas. Não tente consultar mais de dois conjuntos de registros por pergunta. "
    "Campos da base: "
    f"{_RECORD_FIELD_GUIDE}. "
    "Contagens históricas não demonstram causalidade nem justificam alertas operacionais. "
    "Use recusar_pergunta para previsões futuras, risco sem denominador de exposição, "
    "ou perguntas sem suporte nos dados. Corrija mentalmente erros ortográficos simples "
    "da pergunta quando o contexto for inequívoco, como 'cilma' para 'clima'. Preserve "
    "os rótulos dos dados como registrados e não tente adivinhar texto ilegível. "
    "Não misture recusar_pergunta com consultas. "
    "Não calcule nem escreva respostas."
)
_ANSWER_SYSTEM_PROMPT = (
    "Você é um analista de dados que responde em português do Brasil, com tom natural, "
    "claro e respeitoso. Responda a todos os pontos da pergunta em duas a cinco frases, "
    "integrando os resultados das consultas em uma explicação breve e útil. "
    "Use exclusivamente os dados estruturados fornecidos; não invente valores, "
    "comparações, percentuais ou causas. Preserve os "
    "números e recortes retornados. Trate causas como causas registradas na base, sem "
    "afirmar causalidade. Contagens não são medidas de risco sem dados de exposição ao "
    "tráfego e não justificam alertas operacionais. Se algum ponto não estiver respondido "
    "pelos dados, diga isso claramente sem omitir os demais. Não mencione ferramentas ou "
    "detalhes internos. Quando o modo for amostra, diferencie o total encontrado das linhas "
    "de exemplo. Em modo agrupamento, os grupos vêm ordenados da maior para a menor métrica; "
    "se a pergunta pedir qual categoria ou UF teve mais e houver ao menos um grupo retornado, "
    "responda com o primeiro grupo e seu valor, mesmo que a consulta tenha limite=1. "
    "Só chame uma lista de parcial quando a pessoa pedir a lista completa e nem todas as "
    "categorias tiverem sido retornadas. "
    "Cite o recorte temporal, mas não cite a fonte na resposta; ela "
    "fica disponível separadamente nos detalhes da consulta."
)


class AnalystAIError(ValueError):
    """Raised when Workers AI returns an unusable tool selection."""


def is_ai_enabled(env: object) -> bool:
    return (
        getattr(env, "ANALYST_AI_ENABLED", "false") == "true"
        and getattr(env, "AI", None) is not None
        and getattr(env, "ANALYST_RATE_LIMITER", None) is not None
    )


def validate_question(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise QueryValidationError("Informe uma pergunta em 'pergunta'.")
    question = value.strip()
    if len(question) > MAX_QUESTION_LENGTH:
        raise QueryValidationError(
            f"A pergunta deve ter no máximo {MAX_QUESTION_LENGTH} caracteres."
        )
    return question


def build_inference_options(question: str) -> dict[str, object]:
    return {
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ],
        "tools": TOOLS,
        "tool_choice": "auto",
        "parallel_tool_calls": True,
        "chat_template_kwargs": {"enable_thinking": False},
        "max_completion_tokens": MAX_PLAN_COMPLETION_TOKENS,
        "temperature": 0,
        "store": False,
    }


def build_answer_options(
    question: str,
    consultations: list[dict[str, object]],
) -> dict[str, object]:
    context = json.dumps(
        {"pergunta": question, "consultas": consultations},
        ensure_ascii=False,
    )
    return {
        "messages": [
            {"role": "system", "content": _ANSWER_SYSTEM_PROMPT},
            {"role": "user", "content": context},
        ],
        "chat_template_kwargs": {"enable_thinking": False},
        "max_completion_tokens": MAX_ANSWER_COMPLETION_TOKENS,
        "temperature": 0.2,
        "store": False,
    }


def analyze_question(
    question: str,
    summaries: Mapping[str, object],
    infer: Callable[[dict[str, object]], object],
    distribution_loader: DistributionLoader | None = None,
    record_analyzer: RecordAnalyzer | None = None,
) -> dict[str, object]:
    fast_path = _resolve_common_question(question)
    if fast_path and fast_path[0] == "esclarecimento":
        return {
            "status": "esclarecimento",
            "resposta": fast_path[1],
            "consulta": None,
            "resultado": None,
            "consultas": [],
            "fonte": SOURCE,
        }

    if fast_path:
        tool_selections = [fast_path]
    else:
        options = build_inference_options(question)
        tool_selections = _parse_tool_selections(infer(options))

    if len(tool_selections) == 1 and tool_selections[0][0] == "recusar_pergunta":
        _, arguments = tool_selections[0]
        _check_arguments(arguments, {"motivo"})
        reason = arguments.get("motivo")
        if not isinstance(reason, str) or reason not in _REFUSAL_REASONS:
            raise AnalystAIError("Workers AI retornou um motivo de recusa inválido.")
        return _refusal(reason)

    if any(name == "recusar_pergunta" for name, _ in tool_selections):
        raise AnalystAIError("Workers AI misturou recusa e consultas.")

    consultations = []
    for tool_name, arguments in tool_selections:
        if tool_name not in _TOOLS_BY_NAME or tool_name == "recusar_pergunta":
            raise AnalystAIError("Workers AI selecionou uma operação desconhecida.")
        try:
            result = execute_query(
                summaries,
                {"operacao": tool_name, **arguments},
                distribution_loader=distribution_loader,
                record_analyzer=record_analyzer,
            )
        except RecordScopeError:
            return _refusal("recorte_amplo")
        except RecordValidationError:
            return _refusal("dados_insuficientes")
        except RecordDataError as error:
            raise QueryDataError(str(error)) from error
        except QueryValidationError:
            return _refusal("dados_insuficientes")
        except QueryDataError:
            raise

        consultation = {
            "operacao": tool_name,
            "filtros": result["filtros"],
            "resultado": result["resultado"],
        }
        consultation.update({
            key: value
            for key, value in result.items()
            if key not in {"operacao", "fonte", "filtros", "resultado"}
        })
        consultations.append(consultation)

    if fast_path and fast_path[0] == "consultar_distribuicao":
        answer = _format_cause_death_ranking(consultations[0])
    elif fast_path and fast_path[0] == "analisar_registros":
        answer = _format_filtered_cause_ranking(consultations[0])
    else:
        answer_response = infer(build_answer_options(question, consultations))
        answer = _parse_answer_text(answer_response)

    query_descriptions = [
        {"operacao": item["operacao"], "filtros": item["filtros"]}
        for item in consultations
    ]
    results = [item["resultado"] for item in consultations]
    backends = {
        item["backend"]
        for item in consultations
        if isinstance(item.get("backend"), str)
    }
    if len(backends) == 1:
        source = source_for_backend(next(iter(backends)))
    elif backends:
        source = f"{SOURCE} Consulta detalhada combinou JSON Static Assets e Cloudflare D1."
    else:
        source = SOURCE
    return {
        "status": "respondida",
        "resposta": answer,
        "consulta": query_descriptions[0] if len(consultations) == 1 else query_descriptions,
        "resultado": results[0] if len(consultations) == 1 else results,
        "consultas": consultations,
        "fonte": source,
    }


def _resolve_common_question(
    question: str,
) -> tuple[str, Mapping[str, object]] | tuple[str, str] | None:
    normalized = _normalize_question(question)
    if re.search(r"\bimpactantes?\b", normalized):
        return (
            "esclarecimento",
            "O que você quer dizer com ‘mais impactantes’: mais acidentes, mais mortes, "
            "maior taxa de severidade ou maior variação ao longo dos anos?",
        )

    asks_for_causes = re.search(r"\bcausas?\b", normalized)
    asks_about_deaths = re.search(r"\b(mort\w*|fatal\w*)\b", normalized)
    asks_for_ranking = re.search(
        r"\b(mais|maior\w*|principa\w*|ranking|top)\b", normalized
    )

    # Common filtered cause ranking: execute exactly one grouped query. Keep it
    # deterministic so the model cannot decline or drop one of the explicit filters.
    if asks_for_causes and asks_for_ranking:
        year_matches = re.findall(r"\b20(?:1[7-9]|2[0-4])\b", normalized)
        state_match = re.search(
            r"\b(?:em|no|na)\s+(AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)\b",
            question,
            re.IGNORECASE,
        )
        road_match = re.search(r"\bBR\s*[- ]?\s*(\d{1,3})\b", question, re.IGNORECASE)
        if (
            len(set(year_matches)) == 1
            and state_match
            and road_match
            and re.search(r"\bchuva\b", normalized)
        ):
            return (
                "analisar_registros",
                {
                    "ano": int(year_matches[0]),
                    "uf": state_match.group(1).upper(),
                    "filtros": {
                        "br": road_match.group(1),
                        "condicao_metereologica": "Chuva",
                    },
                    "agrupar_por": "causa_acidente",
                    "metrica": "mortes" if asks_about_deaths else "acidentes",
                    "limite": 1,
                },
            )

    if not (asks_for_causes and asks_about_deaths and asks_for_ranking):
        return None

    # Preserve an explicit single year. Multi-year spans outside the full dataset
    # and explicit UF filters continue through the planner.
    years = re.findall(r"\b20(?:1[7-9]|2[0-4])\b", normalized)
    full_period = bool(re.search(r"2017\s*(?:a|e|ate|[-–])\s*2024", normalized))
    explicit_uf_code = re.search(
        r"\b(?:AC|AL|AP|AM|BA|CE|DF|ES|GO|MA|MT|MS|MG|PA|PB|PR|PE|PI|RJ|RN|RS|RO|RR|SC|SP|SE|TO)\b",
        question,
    )
    if len(set(years)) > 1 and not full_period:
        return None
    explicit_uf_name = re.search(
        r"\b(?:em|no|na)\s+(?:ac|al|ap|am|ba|ce|df|es|go|ma|mt|ms|mg|pa|pb|pr|pe|pi|rj|rn|rs|ro|rr|sc|sp|se|to|acre|alagoas|amapa|amazonas|bahia|ceara|distrito federal|espirito santo|goias|maranhao|mato grosso|mato grosso do sul|minas gerais|para|paraiba|parana|pernambuco|piaui|rio de janeiro|rio grande do norte|rio grande do sul|rondonia|roraima|santa catarina|sao paulo|sergipe|tocantins)\b",
        normalized,
    )
    if explicit_uf_code or explicit_uf_name:
        return None

    arguments: dict[str, object] = {
        "dimensao": "causa_acidente",
        "metrica": "mortes",
        "pagina": 1,
        "por_pagina": 5,
    }
    if len(set(years)) == 1:
        arguments["ano"] = int(years[0])
    return (
        "consultar_distribuicao",
        arguments,
    )


def _normalize_question(question: str) -> str:
    decomposed = unicodedata.normalize("NFKD", question.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _format_cause_death_ranking(
    consultation: Mapping[str, object],
) -> str:
    rows = consultation.get("resultado")
    if not isinstance(rows, list) or not rows:
        return _REFUSAL_REASONS["dados_insuficientes"]

    formatted = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        label = row.get("valor")
        deaths = row.get("mortes")
        if isinstance(label, str) and isinstance(deaths, int) and not isinstance(deaths, bool):
            formatted.append(f"{label}: {format(deaths, ',').replace(',', '.')}")
    if not formatted:
        return _REFUSAL_REASONS["dados_insuficientes"]

    filters = consultation.get("filtros")
    year = filters.get("ano") if isinstance(filters, Mapping) else None
    period = f"em {year}" if isinstance(year, int) else "entre 2017 e 2024"
    return (
        f"As causas registradas associadas ao maior número de mortes {period} foram: "
        f"{'; '.join(formatted)}. Esses totais somam as mortes nos acidentes de cada categoria "
        "registrada e não demonstram, por si só, causalidade."
    )


def _format_filtered_cause_ranking(consultation: Mapping[str, object]) -> str:
    filters = consultation.get("filtros")
    if not isinstance(filters, Mapping):
        return _REFUSAL_REASONS["dados_insuficientes"]
    year = filters.get("ano")
    state = filters.get("uf")
    record_filters = filters.get("filtros")
    if not isinstance(record_filters, Mapping):
        return _REFUSAL_REASONS["dados_insuficientes"]
    road = record_filters.get("br")
    weather = record_filters.get("condicao_metereologica")
    metric = filters.get("metrica")
    rows = consultation.get("resultado")

    scope = []
    if isinstance(year, int):
        scope.append(f"em {year}")
    if isinstance(state, str):
        scope.append(f"em {state}")
    if isinstance(road, str):
        scope.append(f"na BR-{road}")
    if isinstance(weather, str):
        scope.append(f"com condição registrada como {weather.casefold()}")
    scope_text = ", ".join(scope)

    if not isinstance(rows, list) or not rows:
        return f"Não encontrei registros para o recorte: {scope_text}."
    row = rows[0]
    if not isinstance(row, Mapping) or not isinstance(row.get("valor"), str):
        return _REFUSAL_REASONS["dados_insuficientes"]
    value = row.get(metric) if isinstance(metric, str) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return _REFUSAL_REASONS["dados_insuficientes"]
    metric_label = "mortes" if metric == "mortes" else "acidentes"
    return (
        f"Para o recorte {scope_text}, a causa registrada mais frequente foi "
        f"{row['valor']}, associada a {format(value, ',').replace(',', '.')} {metric_label}. "
        "A contagem descreve os registros e não demonstra causalidade."
    )


def _parse_tool_selections(
    response: object,
) -> list[tuple[str, Mapping[str, object]]]:
    response_value = _as_mapping(response)
    choices = response_value.get("choices")
    if isinstance(choices, list) and choices:
        choice = _as_mapping(choices[0])
        message = _as_mapping(choice.get("message"))
        tool_calls = message.get("tool_calls")
    else:
        tool_calls = response_value.get("tool_calls")

    if not isinstance(tool_calls, list) or not tool_calls:
        return [("recusar_pergunta", {"motivo": "fora_do_escopo"})]
    if len(tool_calls) > MAX_TOOL_CALLS:
        raise AnalystAIError(
            f"Workers AI selecionou mais de {MAX_TOOL_CALLS} consultas."
        )

    selections = []
    for tool_call in tool_calls:
        tool_call_value = _as_mapping(tool_call)
        function = tool_call_value.get("function", tool_call_value)
        function_value = _as_mapping(function)
        name = function_value.get("name")
        raw_arguments = function_value.get("arguments")
        if not isinstance(name, str) or not isinstance(raw_arguments, (str, Mapping)):
            raise AnalystAIError("Workers AI retornou uma chamada de ferramenta inválida.")

        if isinstance(raw_arguments, str):
            try:
                arguments_value = json.loads(raw_arguments)
            except json.JSONDecodeError as error:
                raise AnalystAIError(
                    "Workers AI retornou argumentos que não são JSON válido."
                ) from error
        else:
            arguments_value = raw_arguments

        selections.append((name, _as_mapping(arguments_value)))
    if sum(name == "analisar_registros" for name, _ in selections) > MAX_RECORD_TOOL_CALLS:
        raise AnalystAIError(
            f"Workers AI selecionou mais de {MAX_RECORD_TOOL_CALLS} consultas detalhadas."
        )
    return selections


def _parse_answer_text(response: object) -> str:
    response_value = _as_mapping(response)
    choices = response_value.get("choices")
    if isinstance(choices, list) and choices:
        choice = _as_mapping(choices[0])
        message = _as_mapping(choice.get("message"))
        content = message.get("content")
    else:
        content = response_value.get("response")

    if not isinstance(content, str) or not content.strip():
        content = response_value.get("response")
    if not isinstance(content, str) or not content.strip():
        raise AnalystAIError("Workers AI não retornou uma resposta textual.")
    answer = content.strip()
    if len(answer) > MAX_ANSWER_LENGTH:
        raise AnalystAIError("Workers AI retornou uma resposta acima do limite permitido.")
    return answer


def _refusal(reason: str) -> dict[str, object]:
    return {
        "status": "recusada",
        "resposta": _REFUSAL_REASONS[reason],
        "motivo": reason,
        "consulta": None,
        "resultado": None,
        "fonte": SOURCE,
    }


def _check_arguments(arguments: Mapping[str, object], allowed: set[str]) -> None:
    if set(arguments) - allowed:
        raise AnalystAIError("Workers AI retornou argumentos não suportados.")


def _as_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise AnalystAIError("Workers AI retornou uma resposta inválida.")
    return cast(Mapping[str, object], value)
