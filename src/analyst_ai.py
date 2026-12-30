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
    RECORD_FIELD_VALUES,
    RECORD_FILTER_FIELDS,
    RECORD_FLOAT_FIELDS,
    RECORD_GROUPABLE_FIELDS,
    RECORD_INTEGER_FIELDS,
    RECORD_OUTPUT_FIELDS,
)
from record_queries import (
    MONTH_NAMES,
    RecordDataError,
    RecordScopeError,
    RecordValidationError,
)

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
    if _field in RECORD_FIELD_VALUES:
        _RECORD_FILTER_PROPERTIES[_field]["enum"] = list(RECORD_FIELD_VALUES[_field])

_REFUSAL_REASONS = {
    "fora_do_escopo": "Não consigo responder a essa pergunta com as consultas disponíveis no painel.",
    "previsao_futura": "O painel contém registros históricos e não permite prever acidentes futuros.",
    "fora_do_periodo": (
        "O painel reúne registros de 2017 a 2024. Ele não tem dados de outros anos nem faz "
        "previsões."
    ),
    "causalidade": (
        "Os registros mostram quantos acidentes ocorreram e as causas registradas, mas não "
        "permitem explicar por que eles aconteceram. Você pode perguntar, por exemplo, quais "
        "causas registradas são mais frequentes em um ano ou UF."
    ),
    "sem_denominador_de_exposicao": "O painel não contém dados de exposição ao tráfego para calcular risco por veículo ou distância.",
    "dados_insuficientes": "Não encontrei dados suficientes no painel para responder a essa pergunta.",
    "recorte_amplo": (
        "Para consultar registros individuais, informe um ano ou uma UF; para recortes "
        "maiores, especifique ambos."
    ),
}
_CLARIFICATIONS = {
    "impactantes": (
        "O que você quer dizer com ‘mais impactantes’: mais acidentes, mais mortes, "
        "maior taxa de severidade ou maior variação ao longo dos anos? Refaça a pergunta "
        "com o critério escolhido."
    ),
    "perigo": (
        "O painel não mede perigo, porque não tem o volume de tráfego. É possível comparar "
        "o total de acidentes, o total de mortes ou a taxa de severidade (mortes por "
        "acidente). Refaça a pergunta com o critério escolhido."
    ),
    "mes": (
        "Não consegui aplicar o mês da pergunta à consulta, então prefiro não responder com "
        "números de outro período. Refaça a pergunta de forma mais direta, por exemplo: "
        "‘Quantos acidentes houve em novembro de 2023 em MG?’."
    ),
}

# Patterns below run on the question without accents and in lowercase.
_FUTURE_TERMS = re.compile(
    r"\b(?:prev(?:er|eja|ejam|isao|isoes)|projec(?:ao|oes)|amanha|futur[oa]s?"
    r"|proxim[oa]s? (?:\w+ )?(?:dias?|semanas?|mes(?:es)?|anos?)"
    r"|(?:ano|mes|semana) que vem|havera|ocorrerao|acontecerao|morrerao"
    r"|(?:vai|vao) (?:ter|haver|ocorrer|acontecer|morrer))\b"
)
_EXPOSURE_TERMS = re.compile(r"\b(?:riscos?|probabilidades?|chances?)\b")
_CAUSALITY_TERMS = re.compile(r"^\W*porque\b|\bpor que\b(?! causas?\b)")
_IMPACT_TERMS = re.compile(r"\bimpactantes?\b")
_DANGER_TERMS = re.compile(r"\b(?:perigos[oa]s?|pior(?:es)?)\b")
_CRITERION_TERMS = re.compile(
    r"\b(?:mort\w*|obitos?|fata(?:l|is)|ferid\w*|severidade|variacao|numero|quantidade"
    r"|tota(?:l|is)|em acidentes)\b"
)
_YEAR = re.compile(
    r"(?<!km )(?<!mais de )(?<!menos de )(?<!acima de )(?<!abaixo de )\b(?:19|20)\d{2}\b"
    r"(?! (?:acidentes|mort\w*|obitos|ferid\w*|pessoas|veiculos|registros|ocorrencias|casos)\b)"
)
_FULL_PERIOD = re.compile(
    r"\b(?:(?:de|entre|desde) 2017 (?:a|e|ate) 2024|2017 ?(?:a|ate|[-–]) ?2024)\b"
)
_STATE_FILTER = re.compile(rf"\b(?:em|no|na) ({'|'.join(_STATE_ENUM).lower()})\b")
_ROAD_FILTER = re.compile(r"\bbr ?-? ?(\d{1,3})\b")
_STATE_NAMES = {
    "acre": "AC", "alagoas": "AL", "amapa": "AP", "amazonas": "AM", "bahia": "BA",
    "ceara": "CE", "distrito federal": "DF", "espirito santo": "ES", "goias": "GO",
    "maranhao": "MA", "mato grosso do sul": "MS", "mato grosso": "MT",
    "minas gerais": "MG", "para": "PA", "paraiba": "PB", "parana": "PR",
    "pernambuco": "PE", "piaui": "PI", "rio de janeiro": "RJ",
    "rio grande do norte": "RN", "rio grande do sul": "RS", "rondonia": "RO",
    "roraima": "RR", "santa catarina": "SC", "sao paulo": "SP", "sergipe": "SE",
    "tocantins": "TO",
}
_NAMED_STATE_FILTER = re.compile(
    rf"\b(?:em|no|na) ({'|'.join([*_STATE_NAMES, *_STATE_ENUM]).lower()})\b"
)
_MONTH = re.compile(rf"\b({'|'.join(MONTH_NAMES)})\b")
_ANY_MONTH = re.compile(rf"\b(?:mes(?:es)?|mensa(?:l|is)|{'|'.join(MONTH_NAMES)})\b")
# Words that add no filter to the total of one month.
_MONTH_NEUTRAL_WORDS = frozenset(
    """
    a as com da das de do dos e em houve na nas no nos o os teve tiveram foram ha
    acidente acidentes morte mortes mortos obito obitos ferido feridos
    aconteceram ocorreram registrada registradas registrado registrados
    base brasil federais mes numero prf qual quantidade quantas quantos rodovias total
    """.split()
)
# Words that add no filter to a cause ranking. Any other word means that the question
# has something these fixed queries would silently ignore.
_NEUTRAL_WORDS = frozenset(
    """
    a ao aos as com da das de do dos em na nas no nos o os que
    aparecem apresentam esta estao foi foram ha houve sao tem teve tiveram
    acidente acidentes associada associadas causa causas maior maiores mais morte mortes
    mortos numero obito obitos principais principal quais qual quantidade ranking
    registrada registradas total
    base brasil dados painel periodo prf rodovias federais todo
    """.split()
)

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
    "Nunca ignore um mês citado na pergunta: consultar_resumo, consultar_serie, "
    "comparar_estados e listar_causas não filtram por mês. Para totais de um mês ou "
    "comparação entre meses, no máximo com ano e UF, use consultar_distribuicao com "
    "dimensao='mes' e por_pagina=10. Para cruzar o mês com outros campos, use "
    "analisar_registros com o filtro mes. "
    "Use agrupar_por para "
    "comparar vários valores dentro do recorte; sem agrupamento, selecione em campos "
    "apenas as colunas úteis. Para perguntas gerais sem recorte, prefira as distribuições "
    "já preparadas. Não tente consultar mais de dois conjuntos de registros por pergunta. "
    "Campos da base: "
    f"{_RECORD_FIELD_GUIDE}. "
    "Contagens históricas não demonstram causalidade nem justificam alertas operacionais. "
    "Use recusar_pergunta para previsões futuras, anos fora de 2017 a 2024, risco sem "
    "denominador de exposição, explicações de por que acidentes acontecem ou perguntas sem "
    "suporte nos dados. Corrija mentalmente erros ortográficos simples "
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

_NO_RECORDS_ANSWER = (
    "Não encontrei registros com esses filtros. A busca compara os rótulos como estão na "
    "base, então o termo da pergunta pode ter sido registrado de outra forma. Confira os "
    "filtros usados nos detalhes da consulta."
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
        return _clarification(fast_path[1])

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

    asked_months = _find_months(question)
    consultations = []
    for tool_name, arguments in tool_selections:
        if (
            tool_name == "consultar_distribuicao"
            and arguments.get("dimensao") == "mes"
            and (asked_months or arguments.get("por_pagina") != 1)
        ):
            # The ranking is sorted by metric, so a short page could leave a month out.
            arguments = {**arguments, "pagina": 1, "por_pagina": len(MONTH_NAMES)}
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

    if _ANY_MONTH.search(_without_state_names(question)) and not any(
        _uses_month(consultation) for consultation in consultations
    ):
        return _clarification("mes")

    if fast_path and asked_months:
        answer = _format_month_totals(consultations[0], asked_months[0])
    elif fast_path and fast_path[0] == "consultar_distribuicao":
        answer = _format_cause_death_ranking(consultations[0])
    elif fast_path and fast_path[0] == "analisar_registros":
        answer = _format_filtered_cause_ranking(consultations[0])
    elif len(consultations) == 1 and consultations[0].get("total_registros") == 0:
        answer = _NO_RECORDS_ANSWER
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
    """Answer without the model only when every word of the question was understood."""
    normalized = _normalize_question(question)
    unsupported = _find_unsupported_request(normalized)
    if unsupported is not None:
        return unsupported
    month_query = _resolve_month_question(normalized)
    if month_query is not None:
        return month_query

    asks_about_deaths = bool(re.search(r"\b(?:mort\w*|obitos?)\b", normalized))
    if not re.search(r"\bcausas?\b", normalized) or not re.search(
        r"\b(?:mais|maior(?:es)?|principa(?:l|is)|ranking)\b", normalized
    ):
        return None

    remaining = _FULL_PERIOD.sub(" ", normalized)
    years = _YEAR.findall(remaining)
    states = _STATE_FILTER.findall(remaining)
    roads = _ROAD_FILTER.findall(remaining)
    asks_about_rain = "chuva" in remaining
    for pattern in (_YEAR, _STATE_FILTER, _ROAD_FILTER, re.compile("chuva")):
        remaining = pattern.sub(" ", remaining, count=1)
    if not _NEUTRAL_WORDS.issuperset(re.findall(r"\w+", remaining)):
        return None

    if asks_about_rain and years and states and roads:
        return (
            "analisar_registros",
            {
                "ano": int(years[0]),
                "uf": states[0].upper(),
                "filtros": {"br": roads[0], "condicao_metereologica": "Chuva"},
                "agrupar_por": "causa_acidente",
                "metrica": "mortes" if asks_about_deaths else "acidentes",
                "limite": 5 if re.search(r"\bcausas\b", normalized) else 1,
            },
        )
    if asks_about_deaths and not (asks_about_rain or states or roads):
        arguments: dict[str, object] = {
            "dimensao": "causa_acidente",
            "metrica": "mortes",
            "pagina": 1,
            "por_pagina": 5,
        }
        if years:
            arguments["ano"] = int(years[0])
        return ("consultar_distribuicao", arguments)
    return None


def _resolve_month_question(
    normalized: str,
) -> tuple[str, Mapping[str, object]] | None:
    """Read the total of one month from the prepared distribution."""
    remaining = _FULL_PERIOD.sub(" ", normalized)
    states = _NAMED_STATE_FILTER.findall(remaining)
    remaining = _NAMED_STATE_FILTER.sub(" ", remaining, count=1)
    months = _MONTH.findall(remaining)
    years = _YEAR.findall(remaining)
    for pattern in (_MONTH, _YEAR):
        remaining = pattern.sub(" ", remaining, count=1)
    words = set(re.findall(r"\w+", remaining))
    metrics = {
        "mortes": r"mort\w*|obitos?",
        "feridos": r"feridos?",
        "acidentes": r"acidentes?",
    }
    asked = [
        metric for metric, pattern in metrics.items()
        if any(re.fullmatch(pattern, word) for word in words)
    ]
    if len(months) != 1 or not asked or not _MONTH_NEUTRAL_WORDS.issuperset(words):
        return None

    arguments: dict[str, object] = {"dimensao": "mes", "metrica": asked[0]}
    if years:
        arguments["ano"] = int(years[0])
    if states:
        arguments["uf"] = _STATE_NAMES.get(states[0], states[0].upper())
    return ("consultar_distribuicao", arguments)


def _without_state_names(question: str) -> str:
    # "Rio de Janeiro" is a place, not a month.
    return _normalize_question(question).replace("rio de janeiro", " ")


def _find_months(question: str) -> list[str]:
    """Return the months named in the question, as they appear in the base ("11")."""
    return [
        f"{MONTH_NAMES.index(name) + 1:02d}"
        for name in _MONTH.findall(_without_state_names(question))
    ]


def _uses_month(consultation: Mapping[str, object]) -> bool:
    filters = cast(Mapping[str, object], consultation["filtros"])
    fields = filters.get("filtros")
    return (
        filters.get("dimensao") == "mes"
        or filters.get("agrupar_por") in {"mes", "data_inversa"}
        or any(filters.get(name) is not None for name in ("data_inicio", "data_fim"))
        or isinstance(fields, Mapping) and bool({"mes", "data_inversa"} & set(fields))
    )


def _find_unsupported_request(
    normalized: str,
) -> tuple[str, Mapping[str, object]] | tuple[str, str] | None:
    """Refuse or ask for a criterion before the model can guess an answer."""
    if _FUTURE_TERMS.search(normalized):
        return ("recusar_pergunta", {"motivo": "previsao_futura"})
    if any(not 2017 <= int(year) <= 2024 for year in _YEAR.findall(normalized)):
        return ("recusar_pergunta", {"motivo": "fora_do_periodo"})
    if _EXPOSURE_TERMS.search(normalized):
        return ("recusar_pergunta", {"motivo": "sem_denominador_de_exposicao"})
    if _CAUSALITY_TERMS.search(normalized):
        return ("recusar_pergunta", {"motivo": "causalidade"})
    if not _CRITERION_TERMS.search(normalized):
        if _IMPACT_TERMS.search(normalized):
            return ("esclarecimento", "impactantes")
        if _DANGER_TERMS.search(normalized):
            return ("esclarecimento", "perigo")
    return None


def _normalize_question(question: str) -> str:
    decomposed = unicodedata.normalize("NFKD", question.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _format_count(value: object, singular: str, plural: str) -> str:
    return f"{value:,}".replace(",", ".") + f" {singular if value == 1 else plural}"


def _format_cause_rows(rows: object, metric: str) -> list[str]:
    if not isinstance(rows, list):
        return []
    names = ("morte", "mortes") if metric == "mortes" else ("acidente", "acidentes")
    return [
        f"{row['valor']} ({_format_count(row[metric], *names)})"
        for row in rows
        if isinstance(row, Mapping)
        and isinstance(row.get("valor"), str)
        and isinstance(row.get(metric), int)
    ]


def _format_month_totals(consultation: Mapping[str, object], month: str) -> str:
    filters = cast(Mapping[str, object], consultation["filtros"])
    rows = cast(list[Mapping[str, object]], consultation["resultado"])
    row = next((item for item in rows if item["valor"] == month), None)
    name = MONTH_NAMES[int(month) - 1].replace("marco", "março")
    place = f"em {filters['uf']}" if filters["uf"] else "no Brasil"
    period = (
        f"Em {name} de {filters['ano']}" if filters["ano"]
        else f"Somando os meses de {name} de 2017 a 2024"
    )
    if row is None:
        return f"{period}, não há acidentes registrados na base {place}."
    return (
        f"{period}, a base registra {_format_count(row['acidentes'], 'acidente', 'acidentes')} "
        f"{place}, com {_format_count(row['mortes'], 'morte', 'mortes')} e "
        f"{_format_count(row['feridos'], 'ferido', 'feridos')}."
    )


def _format_cause_death_ranking(
    consultation: Mapping[str, object],
) -> str:
    formatted = _format_cause_rows(consultation.get("resultado"), "mortes")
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
    filters = cast(Mapping[str, object], consultation["filtros"])
    record_filters = cast(Mapping[str, object], filters["filtros"])
    scope = f"em {filters['ano']}, em {filters['uf']}, na BR-{record_filters['br']}, com chuva"
    deaths = filters["metrica"] == "mortes"
    formatted = _format_cause_rows(
        consultation.get("resultado"), "mortes" if deaths else "acidentes"
    )
    if not formatted:
        return f"Não encontrei registros para o recorte: {scope}."

    criterion = "com mais mortes" if deaths else "mais frequente"
    if len(formatted) == 1:
        ranking = f"a causa registrada {criterion} foi {formatted[0]}"
    else:
        plural = "com mais mortes" if deaths else "mais frequentes"
        ranking = f"as causas registradas {plural} foram: {'; '.join(formatted)}"
    return (
        f"Para o recorte {scope}, {ranking}. "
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


def _clarification(topic: str) -> dict[str, object]:
    return {
        "status": "esclarecimento",
        "resposta": _CLARIFICATIONS[topic],
        "consulta": None,
        "resultado": None,
        "consultas": [],
        "fonte": SOURCE,
    }


def _refusal(reason: str) -> dict[str, object]:
    return {
        "status": "recusada",
        "resposta": _REFUSAL_REASONS[reason],
        "motivo": reason,
        "consulta": None,
        "resultado": None,
        "consultas": [],
        "fonte": SOURCE,
    }


def _check_arguments(arguments: Mapping[str, object], allowed: set[str]) -> None:
    if set(arguments) - allowed:
        raise AnalystAIError("Workers AI retornou argumentos não suportados.")


def _as_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping) or any(not isinstance(key, str) for key in value):
        raise AnalystAIError("Workers AI retornou uma resposta inválida.")
    return cast(Mapping[str, object], value)
