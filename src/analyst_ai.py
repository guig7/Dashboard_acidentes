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
# The question may say that the weather caused deaths, but the answer must not.
_CAUSAL_CLAIM = re.compile(
    r"\b(?:clima|tempo|condic(?:ao|oes)|chuva|ceu claro|nublado)\b[^.;]*?"
    r"(?<!nao )\b(?:causou|causaram|provocou|provocaram)\b"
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
_MIN_RANKING_ROWS = 5
_RETRIED_REFUSALS = frozenset({"dados_insuficientes", "fora_do_escopo"})
_IGNORED_FILTERS_ANSWER = (
    "Não consegui aplicar à consulta: {filters}. Prefiro não responder com números de outro "
    "recorte. Refaça a pergunta de forma mais direta, por exemplo: ‘Quantos acidentes houve "
    "em novembro de 2023 em MG?’."
)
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
# "para" is a preposition far more often than the state, so it needs "no" or "do".
_NAMED_STATE = re.compile(
    rf"\b(?:(?:no|do) (para)|({'|'.join(name for name in _STATE_NAMES if name != 'para')}))\b"
)
_STATE_CODE = re.compile(rf"\b(?:{'|'.join(_STATE_ENUM)})\b")
_NUMBER = re.compile(r"\d+(?:\.\d{3})*(?:,\d+)?")
_MONTH = re.compile(rf"\b({'|'.join(MONTH_NAMES)})\b")
_ANY_MONTH = re.compile(rf"\b(?:mes(?:es)?|mensa(?:l|is)|{'|'.join(MONTH_NAMES)})\b")
# Without any of these words, a month or a year in the query was invented by the model.
_DATE_WORDS = re.compile(
    rf"\b(?:mes(?:es)?|mensa(?:l|is)|{'|'.join(MONTH_NAMES)}|verao|outono|inverno|primavera"
    r"|\w+mestres?|natal|reveillon|carnaval|pascoa|ferias|feriad\w*|festas? \w+)\b"
    r"|\d ?[/-] ?\d"
)
_YEAR_WORDS = re.compile(r"\d{2}|\ban(?:o|os|ual|uais)\b|\b(?:ultim|recent|atual|pandemi|hoje)")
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
    "Não acrescente consultas de contexto que a pergunta não pediu: uma pergunta simples, "
    "mesmo com vários filtros, usa uma única chamada com todos eles. "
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
    "Se a pergunta citar de 2 a 10 UFs para comparar, use comparar_estados com todas elas. "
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
    "comparações, percentuais ou causas. Não faça contas: para variações, diferenças, "
    "somas e percentuais, use somente as frases de ‘calculos’, sem trocar anos, itens ou o "
    "sentido (aumento ou queda); se um cálculo não estiver lá, não o cite. Em séries com mais "
    "de três anos, resuma: início, fim, maior e menor valor, sem listar todas as variações. Preserve os "
    "números e recortes retornados. Trate causas como causas registradas na base, sem "
    "afirmar causalidade: escreva que as mortes ‘foram registradas com’ um clima ou uma causa, "
    "nunca que ele as causou. Cite somente o recorte que está em ‘filtros’. Responda só o que foi "
    "perguntado e não diga que um item é o maior em outra métrica além da que ordena a "
    "consulta. Contagens não são medidas de risco sem dados de exposição ao "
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
        {
            "pergunta": question,
            "consultas": consultations,
            "calculos": _calculate_facts(consultations),
        },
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
        return _clarification(_CLARIFICATIONS[fast_path[1]])

    options = build_inference_options(question)
    tool_selections = [fast_path] if fast_path else _parse_tool_selections(infer(options))
    for may_retry in (not fast_path, False):
        if len(tool_selections) == 1 and tool_selections[0][0] == "recusar_pergunta":
            _, arguments = tool_selections[0]
            _check_arguments(arguments, {"motivo"})
            reason = arguments.get("motivo")
            if not isinstance(reason, str) or reason not in _REFUSAL_REASONS:
                raise AnalystAIError("Workers AI retornou um motivo de recusa inválido.")
            if not (may_retry and reason in _RETRIED_REFUSALS and _is_about_accidents(question)):
                return _refusal(reason)
            # The model sometimes gives up on questions that the data can answer.
            tool_selections = _parse_tool_selections(infer(_with_feedback(
                options, tool_selections,
                "a base tem ano, UF, BR, km, município, data, horário, fase do dia, clima, causa, "
                "tipo e classificação do acidente. Só recuse se nada disso responder à pergunta",
            )))
            continue
        if any(name == "recusar_pergunta" for name, _ in tool_selections):
            raise AnalystAIError("Workers AI misturou recusa e consultas.")

        try:
            consultations = _run_consultations(
                question, tool_selections, summaries, distribution_loader, record_analyzer
            )
        except (QueryValidationError, RecordValidationError) as error:
            problem = str(error)
            failure = _refusal(
                "recorte_amplo" if isinstance(error, RecordScopeError) else "dados_insuficientes"
            )
        else:
            ignored = _find_ignored_filters(question, consultations)
            if not ignored:
                break
            problem = f"as consultas ignoraram parte da pergunta: {', '.join(ignored)}"
            failure = _clarification(_IGNORED_FILTERS_ANSWER.format(filters=", ".join(ignored)))
        if not may_retry:
            return failure
        tool_selections = _parse_tool_selections(
            infer(_with_feedback(options, tool_selections, problem))
        )

    asked_months = _find_months(question)
    if fast_path and asked_months:
        answer = _format_month_totals(consultations[0], asked_months[0])
    elif fast_path and fast_path[0] == "consultar_distribuicao":
        answer = _format_cause_death_ranking(consultations[0])
    elif fast_path and fast_path[0] == "analisar_registros":
        answer = _format_filtered_cause_ranking(consultations[0])
    elif len(consultations) == 1 and consultations[0].get("total_registros") == 0:
        answer = _NO_RECORDS_ANSWER
    else:
        answer = _write_answer(question, consultations, infer)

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


def _run_consultations(
    question: str,
    tool_selections: list[tuple[str, Mapping[str, object]]],
    summaries: Mapping[str, object],
    distribution_loader: DistributionLoader | None,
    record_analyzer: RecordAnalyzer | None,
) -> list[dict[str, object]]:
    asked_months = _find_months(question)
    asked_states = list(_find_states(question))
    consultations = []
    for tool_name, arguments in tool_selections:
        if (
            tool_name == "consultar_distribuicao"
            and arguments.get("dimensao") == "uf"
            and arguments.get("metrica") in METRICS
            and 2 <= len(asked_states) <= 10
        ):
            # The model insists on the ranking of Brazil, which may leave some of them out.
            tool_name = "comparar_estados"
            arguments = {
                "ufs": asked_states,
                **{key: arguments[key] for key in ("ano", "metrica") if key in arguments},
            }
        if tool_name not in _TOOLS_BY_NAME or tool_name == "recusar_pergunta":
            raise AnalystAIError("Workers AI selecionou uma operação desconhecida.")
        arguments = _repair_arguments(question, tool_name, arguments)
        if (
            tool_name == "consultar_distribuicao"
            and arguments.get("dimensao") == "mes"
            and (asked_months or arguments.get("por_pagina") != 1)
        ):
            # The ranking is sorted by metric, so a short page could leave a month out.
            arguments = {**arguments, "pagina": 1, "por_pagina": len(MONTH_NAMES)}
        elif tool_name == "consultar_distribuicao" and arguments.get("por_pagina") == 1:
            # The leader alone cannot answer "day or night?" nor show by how much it leads.
            arguments = {**arguments, "por_pagina": _MIN_RANKING_ROWS}
        try:
            result = execute_query(
                summaries,
                {"operacao": tool_name, **arguments},
                distribution_loader=distribution_loader,
                record_analyzer=record_analyzer,
            )
        except RecordDataError as error:
            raise QueryDataError(str(error)) from error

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
    return consultations


def _repair_arguments(
    question: str,
    tool_name: str,
    arguments: Mapping[str, object],
) -> dict[str, object]:
    """Fix the slips of the model that have a single reading, and drop dates nobody asked for."""
    repaired = {key: value for key, value in arguments.items() if value not in (None, "")}
    if tool_name == "analisar_registros" and isinstance(repaired.get("filtros", {}), Mapping):
        nested = cast(Mapping[str, object], repaired.get("filtros", {}))
        # A null filter would look for empty fields, which no question asks this way.
        filters = {key: value for key, value in nested.items() if value not in (None, "")}
        for key in ("ano", "uf"):
            if key in filters:
                repaired.setdefault(key, filters.pop(key))
                filters.pop(key, None)
        for key in [key for key in repaired if key in RECORD_FILTER_FIELDS]:
            filters.setdefault(key, repaired.pop(key))
        if "mes" in filters and not _DATE_WORDS.search(_normalize_question(question)):
            del filters["mes"]
        repaired["filtros"] = filters
        if "agrupar_por" in repaired:
            repaired.pop("campos", None)

    def read_state(value: object) -> object:
        return _STATE_NAMES.get(_normalize_question(value), value) if isinstance(value, str) else value

    if "uf" in repaired:
        repaired["uf"] = read_state(repaired["uf"])
    if isinstance(repaired.get("ufs"), list):
        repaired["ufs"] = [read_state(value) for value in cast(list[object], repaired["ufs"])]
    if repaired.get("metrica") == "mortos":
        repaired["metrica"] = "mortes"
    if "ano" in repaired and not _YEAR_WORDS.search(_normalize_question(question)):
        del repaired["ano"]
    return repaired


def _with_feedback(
    options: Mapping[str, object],
    tool_selections: list[tuple[str, Mapping[str, object]]],
    problem: str,
) -> dict[str, object]:
    previous = json.dumps(
        [{"name": name, "arguments": arguments} for name, arguments in tool_selections],
        ensure_ascii=False,
    )
    messages = cast(list[dict[str, str]], options["messages"])
    return {
        **options,
        "messages": [
            messages[0],
            {
                "role": "user",
                "content": (
                    f"{messages[1]['content']}\n\n"
                    f"[Verificação automática] A seleção {previous} não serve: {problem}. "
                    "Refaça as chamadas de ferramenta aplicando todos os filtros da pergunta."
                ),
            },
        ],
    }


def _write_answer(
    question: str,
    consultations: list[dict[str, object]],
    infer: Callable[[dict[str, object]], object],
) -> str:
    """Let the model write the answer, but only publish what the data supports."""
    options = build_answer_options(question, consultations)
    messages = cast(list[dict[str, str]], options["messages"])
    answer = ""
    for _ in range(2):
        try:
            answer = _parse_answer_text(infer(options))
        except AnalystAIError:
            continue
        problems = _find_answer_problems(answer, question, consultations)
        if not problems:
            return answer
        options = {
            **options,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"{messages[0]['content']} Uma versão anterior foi rejeitada: "
                        f"{'; '.join(problems)}."
                    ),
                },
                messages[1],
            ],
        }
    # The first sentence carries the answer; a wrong detail after it can be left out.
    sentences = re.split(r"(?<=[.!?])\s+", answer)
    supported = [
        sentence for sentence in sentences
        if not _find_answer_problems(sentence, question, consultations)
    ]
    if supported and supported[0] == sentences[0] and re.search(r"\d", supported[0]):
        return " ".join(supported)
    return _format_plain_results(consultations)


def _find_answer_problems(
    answer: str,
    question: str,
    consultations: list[dict[str, object]],
) -> list[str]:
    problems = []
    unsupported = _find_unsupported_numbers(answer, question, consultations)
    if unsupported:
        problems.append(
            f"trouxe números que não estão nos dados ({', '.join(unsupported)}); use só os "
            "fornecidos"
        )
    swapped = _find_swapped_numbers(answer, consultations)
    if swapped:
        problems.append(
            f"atribuiu números ao item errado; o certo é {', '.join(swapped)}"
        )
    if _CAUSAL_CLAIM.search(_normalize_question(answer)):
        problems.append(
            "afirmou que o clima causou acidentes ou mortes; escreva ‘mortes registradas com’, "
            "mesmo que a pergunta diga ‘causou’"
        )
    return problems


def _find_swapped_numbers(
    answer: str,
    consultations: list[dict[str, object]],
) -> list[str]:
    """Find numbers of one row of a ranking written next to the name of another row."""
    swapped = []
    for consultation in consultations:
        filters = cast(Mapping[str, object], consultation["filtros"])
        rows = consultation["resultado"]
        # A series says "fell from 3.136 to 2.775 in 2024", without naming the first year.
        if not isinstance(rows, list) or consultation["operacao"] == "consultar_serie":
            continue
        group = "uf" if "ufs" in filters else filters.get("dimensao") or filters.get("agrupar_por")
        names: dict[str, str] = {}
        owners: dict[float, set[str]] = {}
        for row in cast(list[Mapping[str, object]], rows):
            key = next(key for key in ("causa", "uf", "valor") if key in row)
            name = _describe_category(group, row[key])
            names[_normalize_question(name)] = name
            if group == "uf":
                names |= {state: name for state, code in _STATE_NAMES.items() if code == name}
            elif group == "br":
                names |= {f"br {row[key]}": name, f"br{row[key]}": name}
            for column, value in row.items():
                if column != key and isinstance(value, (int, float)):
                    owners.setdefault(float(value), set()).add(name)
        if len(owners) < 2 or not names:
            continue
        # Longer names first, so that "mato grosso do sul" is not read as "mato grosso".
        options = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
        token = re.compile(rf"\b(?P<name>{options})\b|{_NUMBER.pattern}(?! ?%)")
        for sentence in re.split(r"(?<=[.!?])\s+", _normalize_question(answer)):
            mentioned: list[str] = []
            numbers: list[tuple[str, str]] = []
            for match in token.finditer(sentence):
                if match["name"]:
                    if names[match["name"]] not in mentioned:
                        mentioned.append(names[match["name"]])
                    continue
                owner = owners.get(_read_number(match[0]), set())
                follows_count = re.match(r" (?:mort|obito|acident|ferid)", sentence[match.end():])
                if len(owner) == 1 and (_read_number(match[0]) > 31 or follows_count):
                    numbers.append((next(iter(owner)), match[0]))
            order = list(dict.fromkeys(owner for owner, _ in numbers))
            same_items = set(order) == set(mentioned)
            swapped += [
                f"{owner} com {number}" for owner, number in numbers
                if mentioned and (owner not in mentioned or same_items and order != mentioned)
            ]
    return list(dict.fromkeys(swapped))


def _calculate_facts(consultations: list[dict[str, object]]) -> list[str]:
    """Do the arithmetic here, because the model gets the sign and the years wrong."""
    facts = []
    for consultation in consultations:
        filters = cast(Mapping[str, object], consultation["filtros"])
        rows = consultation["resultado"]
        if not isinstance(rows, list) or not rows:
            continue
        rows = cast(list[Mapping[str, object]], rows)
        if consultation["operacao"] in {"consultar_serie", "comparar_estados"}:
            key = "ano" if "ano" in rows[0] else "uf"
            place = f" em {filters['uf']}" if filters.get("uf") else ""
            metric = f"{filters['metrica']}{place}".replace("_", " ")
            points = [(row[key], cast(int, row["valor"])) for row in rows]
            ranked = sorted(points, key=lambda point: -point[1])
            if len(points) > 1:
                facts.append(
                    f"{metric}: o maior valor foi o de {ranked[0][0]} "
                    f"({_format_number(ranked[0][1])}); o menor foi o de {ranked[-1][0]} "
                    f"({_format_number(ranked[-1][1])}); soma de "
                    f"{_format_number(sum(value for _, value in points))}"
                )
            if key == "ano":
                steps = list(zip(points, points[1:]))
                if len(points) > 3:
                    # Without this the model summed up a mixed series as "yearly increases".
                    rises = [str(last) for (_, before), (last, after) in steps if after > before]
                    falls = [str(last) for (_, before), (last, after) in steps if after < before]
                    facts.append(
                        f"{metric}: aumento sobre o ano anterior em {_join(rises or ['nenhum ano'])}; "
                        f"queda em {_join(falls or ['nenhum ano'])}"
                    )
                if len(points) > 2:
                    steps.append((points[0], points[-1]))
                facts += [
                    f"{metric}, de {first} para {last}: {_describe_change(before, after)}"
                    for (first, before), (last, after) in steps
                ]
            else:
                facts += [
                    f"{metric}: {ranked[0][0]} teve {_format_number(ranked[0][1] - value)} a mais "
                    f"que {name}"
                    for name, value in ranked[1:]
                ]
        elif filters.get("metrica") not in (None, "acidentes"):
            metric = str(filters["metrica"]).replace("_", " ")
            facts.append(
                f"os dados não trazem o total de {metric} do recorte: cite só os valores de cada "
                "item; ‘total_registros’ conta acidentes"
            )
        elif filters.get("metrica") == "acidentes" and "total_registros" in consultation:
            total = cast(int, consultation["total_registros"])
            facts += [
                f"{row['valor']}: {_format_percent(cast(int, row['acidentes']), total)} dos "
                f"{_format_number(total)} acidentes do recorte"
                for row in rows if total
            ]
            top = sum(cast(int, row["acidentes"]) for row in rows)
            if len(rows) > 1 and top < total:
                facts.append(
                    f"soma dos {len(rows)} itens retornados: {_format_number(top)} acidentes, "
                    f"{_format_percent(top, total)} do recorte"
                )

    summaries = [item for item in consultations if item["operacao"] == "consultar_resumo"]
    for previous, current in zip(summaries, summaries[1:]):
        before = cast(Mapping[str, int], previous["resultado"])
        after = cast(Mapping[str, int], current["resultado"])
        names = [
            " ".join(str(value) for value in cast(
                Mapping[str, object], item["filtros"]
            ).values() if value) or "todo o período"
            for item in (previous, current)
        ]
        facts += [
            f"{metric.replace('_', ' ')}, de {names[0]} para {names[1]}: "
            f"{_describe_change(before[metric], after[metric])}"
            for metric in before if metric in after
        ]
    return facts


def _describe_change(before: int, after: int) -> str:
    if before == after:
        return f"sem variação ({_format_number(before)})"
    percent = f" ({_format_percent(abs(after - before), before)})" if before else ""
    return (
        f"{'aumento' if after > before else 'queda'} de {_format_number(abs(after - before))}"
        f"{percent}, de {_format_number(before)} para {_format_number(after)}"
    )


def _format_number(value: object) -> str:
    return f"{value:,}".replace(",", "_").replace(".", ",").replace("_", ".")


def _format_percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%".replace(".", ",")


def _find_unsupported_numbers(
    answer: str,
    question: str,
    consultations: list[dict[str, object]],
) -> list[str]:
    """List the numbers of the answer that are neither in the data nor in our arithmetic."""
    # A query without a year covers the whole period, which the answer may name.
    values: set[float] = {2017, 2024}

    def collect(value: object) -> None:
        if isinstance(value, Mapping):
            for item in value.values():
                collect(item)
        elif isinstance(value, list):
            for item in value:
                collect(item)
        elif isinstance(value, str):
            values.update(_read_number(token) for token in _NUMBER.findall(value))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            values.add(float(value))

    collect(consultations)
    collect(question)
    collect(_calculate_facts(consultations))

    unsupported = []
    for match in _NUMBER.finditer(answer):
        token = match[0]
        number = _read_number(token)
        # Small counts such as "três primeiras" or a day of the month carry no statistic.
        is_percent = answer[match.end():].lstrip().startswith("%")
        if number <= 31 and "," not in token and not is_percent:
            continue
        # "11%" may stand for "11,5%", but a count must be exact.
        precision = 10 ** -len(token.partition(",")[2]) if is_percent else 0
        if not any(abs(number - value) <= precision for value in values):
            unsupported.append(token)
    return unsupported


def _read_number(token: str) -> float:
    return float(token.replace(".", "").replace(",", "."))


def _format_plain_results(consultations: list[dict[str, object]]) -> str:
    """Describe the results without the model, when its text cannot be used."""
    parts = []
    for consultation in consultations:
        filters = cast(Mapping[str, object], consultation["filtros"])
        result = consultation["resultado"]
        metric = filters.get("metrica")
        scope = " em ".join(str(filters[key]) for key in ("uf", "ano") if filters.get(key))
        place = f"Em {scope}" if scope else "De 2017 a 2024"
        if isinstance(result, Mapping):
            totals = cast(Mapping[str, object], result.get("totais", result))
            names = [key for key in ("acidentes", "mortes", "feridos") if key in totals] or totals
            listed = [f"{_format_number(totals[key])} {key.replace('_', ' ')}" for key in names]
            parts.append(f"{place}, a base registra {_join(listed)}.")
            continue
        rows = cast(list[Mapping[str, object]], result)
        key = next(key for key in ("causa", "uf", "ano", "valor") if key in rows[0])
        metric = str(metric or "acidentes")
        group = filters.get("dimensao") or filters.get("agrupar_por")
        # Series and comparisons are already short; rankings only need their top.
        limit = len(rows) if key in {"uf", "ano"} else _MIN_RANKING_ROWS
        listed = [
            f"{_describe_category(group, row[key])} "
            f"({_format_number(row.get(metric, row['valor'] if 'valor' in row else 0))})"
            for row in rows[:limit]
        ]
        metric = metric.replace("_", " ")
        if key in {"uf", "ano"} or len(listed) == 1:
            parts.append(f"{place}, os totais de {metric} são: {_join(listed)}.")
        else:
            parts.append(
                f"{place}, o maior total de {metric} é o de {listed[0]}. "
                f"Em seguida: {_join(listed[1:])}."
            )
    return " ".join(parts)


def _describe_category(group: object, value: object) -> str:
    if group == "br":
        return f"BR-{value}"
    if group == "mes" and str(value).isdigit() and 1 <= int(str(value)) <= 12:
        return MONTH_NAMES[int(str(value)) - 1].replace("marco", "março")
    return str(value)


def _join(items: list[str]) -> str:
    return " e ".join(filter(None, [", ".join(items[:-1]), items[-1]]))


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


def _find_ignored_filters(
    question: str,
    consultations: list[dict[str, object]],
) -> list[str]:
    """List the month, year, state and road of the question that no query applied."""
    normalized = _normalize_question(question)
    remaining = _FULL_PERIOD.sub(" ", normalized)
    scopes = [_read_scope(consultation) for consultation in consultations]

    def missing(kind: str, value: object) -> bool:
        return not any(
            value in scope[kind] or None in scope[kind] for scope in scopes
        )

    ignored = [
        MONTH_NAMES[int(month) - 1].replace("marco", "março")
        for month in dict.fromkeys(_find_months(question)) if missing("mes", month)
    ]
    if not ignored and _ANY_MONTH.search(_without_state_names(question)) and not any(
        scope["mes"] for scope in scopes
    ):
        ignored.append("mês")
    ignored += [
        year for year in dict.fromkeys(_YEAR.findall(remaining)) if missing("ano", int(year))
    ]
    ignored += [
        code for code, name in _find_states(question).items()
        if missing("uf", code) and not any(
            name in cast(str, city) for scope in scopes for city in scope["municipio"]
        )
    ]
    ignored += [
        f"BR-{road}" for road in dict.fromkeys(_ROAD_FILTER.findall(normalized))
        if missing("br", int(road))
    ]
    return ignored


def _is_about_accidents(question: str) -> bool:
    return bool(re.search(
        r"\b(?:acident\w*|mort\w*|morr\w*|obitos?|ferid\w*|colis\w*|atropel\w*|capot\w*)\b",
        _normalize_question(question),
    ))


def _find_states(question: str) -> dict[str, str]:
    """Map the states of the question, in order, to the words that named them."""
    # Removing accents one letter at a time keeps the positions of both texts aligned.
    question = unicodedata.normalize("NFC", question)
    found = [
        (match.start(), _STATE_NAMES[match[1] or match[2]], match[1] or match[2])
        for match in _NAMED_STATE.finditer(_normalize_question(question))
    ]
    # With the accent it is always the state, never the preposition.
    found += [
        (match.start(), "PA", "para") for match in re.finditer(r"\bpará\b", question.casefold())
    ]
    # Two-letter words are only codes when they stand out from the rest of the text.
    if question != question.upper():
        found += [(match.start(), match[0], match[0]) for match in _STATE_CODE.finditer(question)]
    return {code: name for _, code, name in sorted(found)}


def _read_scope(consultation: Mapping[str, object]) -> dict[str, set[object]]:
    """Read which values each query covers; None means that any value is covered."""
    filters = cast(Mapping[str, object], consultation["filtros"])
    fields = cast(Mapping[str, object], filters.get("filtros") or {})
    scope: dict[str, set[object]] = {key: set() for key in ("mes", "ano", "uf", "br", "municipio")}
    group = filters.get("dimensao") or filters.get("agrupar_por")
    if group in scope:
        # A ranking only covers what it returned: a state left out of the page is missing.
        rows = cast(list[Mapping[str, object]], consultation["resultado"])
        scope[cast(str, group)].update([_read_value(group, row["valor"]) for row in rows] or [None])

    year = filters.get("ano")
    if year is not None:
        scope["ano"].add(year)
    if "ano_inicio" in filters:
        scope["ano"].update(range(
            cast(int, filters["ano_inicio"]), cast(int, filters["ano_fim"]) + 1
        ))
    dates = [filters.get("data_inicio"), filters.get("data_fim"), fields.get("data_inversa")]
    if any(dates) or group == "data_inversa":
        # The dates already narrow the month; their year is still worth checking.
        scope["mes"].add(None)
        years = [int(str(value)[-4:]) for value in dates if value]
        if years:
            scope["ano"].update(range(min(years), max(years) + 1))
    if fields.get("mes") is not None:
        scope["mes"].add(_read_value("mes", fields["mes"]))

    scope["uf"].update(cast(list[object], filters.get("ufs") or []))
    scope["uf"].update(value for value in (filters.get("uf"), fields.get("uf")) if value)
    for field in ("br", "municipio"):
        if fields.get(field):
            scope[field].add(_read_value(field, fields[field]))
    return scope


def _read_value(field: object, value: object) -> object:
    """Write a filter or a category the way that the question is read."""
    text = _normalize_question(str(value))
    if field == "mes":
        return (str(MONTH_NAMES.index(text) + 1) if text in MONTH_NAMES else text).zfill(2)
    if field == "br":
        digits = re.sub(r"\D", "", text)
        return int(digits) if digits else text
    return text if field == "municipio" else value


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
        # Keep whole sentences instead of losing the answer.
        answer = answer[:MAX_ANSWER_LENGTH]
        answer = answer[: max(answer.rfind(end) for end in (". ", ".\n", "\n")) + 1].strip()
        if not answer:
            raise AnalystAIError("Workers AI retornou uma resposta acima do limite permitido.")
    return answer


def _clarification(answer: str) -> dict[str, object]:
    return {
        "status": "esclarecimento",
        "resposta": answer,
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
