"""Shared schema for prepared PRF records and deterministic aggregates."""

from datetime import datetime
import re

_SOURCE_DATE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{2}|[0-9]{4})")

RECORD_COLUMNS = (
    "id", "data_inversa", "dia_semana", "horario", "uf", "br", "km", "municipio",
    "causa_acidente", "tipo_acidente", "classificacao_acidente", "fase_dia",
    "sentido_via", "condicao_metereologica", "tipo_pista", "tracado_via", "uso_solo",
    "pessoas", "mortos", "feridos_leves", "feridos_graves", "ilesos", "ignorados",
    "feridos", "veiculos", "latitude", "longitude", "regional", "delegacia", "uop",
)

RECORD_FIELD_DESCRIPTIONS = {
    "id": "Identificador do registro.",
    "data_inversa": "Data registrada no formato DD/MM/AAAA.",
    "dia_semana": "Dia da semana registrado.",
    "horario": "Horário registrado.",
    "uf": "Sigla da unidade federativa.",
    "br": "Número da rodovia, armazenado sem o prefixo BR.",
    "km": "Quilômetro registrado da rodovia.",
    "municipio": "Município registrado.",
    "causa_acidente": "Causa registrada no conjunto de dados.",
    "tipo_acidente": "Tipo de acidente registrado.",
    "classificacao_acidente": "Classificação registrada do acidente.",
    "fase_dia": "Fase do dia registrada.",
    "sentido_via": "Sentido da via registrado.",
    "condicao_metereologica": "Condição meteorológica registrada.",
    "tipo_pista": "Tipo de pista registrado.",
    "tracado_via": "Traçado da via registrado.",
    "uso_solo": "Uso do solo registrado.",
    "pessoas": "Pessoas envolvidas no acidente.",
    "mortos": "Mortos registrados no acidente.",
    "feridos_leves": "Feridos leves registrados no acidente.",
    "feridos_graves": "Feridos graves registrados no acidente.",
    "ilesos": "Pessoas ilesas registradas no acidente.",
    "ignorados": "Pessoas com estado físico ignorado.",
    "feridos": "Total de feridos registrados no acidente.",
    "veiculos": "Veículos envolvidos no acidente.",
    "latitude": "Latitude registrada, quando disponível.",
    "longitude": "Longitude registrada, quando disponível.",
    "regional": "Regional da PRF registrada.",
    "delegacia": "Delegacia da PRF registrada.",
    "uop": "Unidade operacional da PRF registrada.",
    "ano": "Ano derivado da data; datas inválidas não têm ano.",
    "mes": "Mês derivado da data, de 01 a 12.",
    "hora": "Faixa horária derivada do horário, no formato HH:00.",
}

ANALYTIC_DIMENSIONS = {
    "ano": "Ano",
    "mes": "Mês",
    "dia_semana": "Dia da semana",
    "fase_dia": "Fase do dia",
    "sentido_via": "Sentido da via",
    "condicao_metereologica": "Condição meteorológica",
    "tipo_pista": "Tipo de pista",
    "tracado_via": "Traçado da via",
    "uso_solo": "Uso do solo",
    "causa_acidente": "Causa registrada",
    "tipo_acidente": "Tipo de acidente",
    "classificacao_acidente": "Classificação do acidente",
    "uf": "UF",
    "br": "BR",
    "municipio": "Município",
    "regional": "Regional",
    "delegacia": "Delegacia",
    "uop": "Unidade operacional",
    "hora": "Hora do dia",
}

RECORD_FILTER_FIELDS = (
    frozenset(RECORD_COLUMNS) - {"uf"}
) | {"mes", "hora"}
RECORD_GROUPABLE_FIELDS = (
    frozenset(RECORD_COLUMNS) - {"id", "latitude", "longitude"}
) | {"ano", "mes", "hora"}
RECORD_OUTPUT_FIELDS = frozenset(RECORD_COLUMNS) | {"ano", "mes", "hora"}

ANALYTIC_METRICS = (
    "acidentes", "mortos", "feridos", "feridos_leves", "feridos_graves",
    "pessoas", "ilesos", "ignorados", "veiculos",
)

RECORD_INTEGER_FIELDS = frozenset({
    "pessoas", "mortos", "feridos_leves", "feridos_graves", "ilesos",
    "ignorados", "feridos", "veiculos",
})

RECORD_FLOAT_FIELDS = frozenset({"km", "latitude", "longitude"})


# Every label of the low-cardinality text fields, as recorded in the base.
RECORD_FIELD_VALUES = {
    "dia_semana": (
        "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
        "sexta-feira", "sábado", "domingo",
    ),
    "fase_dia": ("Amanhecer", "Pleno dia", "Anoitecer", "Plena Noite"),
    "sentido_via": ("Crescente", "Decrescente", "Não Informado"),
    "condicao_metereologica": (
        "Céu Claro", "Chuva", "Garoa/Chuvisco", "Granizo", "Ignorado", "Neve",
        "Nevoeiro/Neblina", "Nublado", "Sol", "Vento",
    ),
    "tipo_pista": ("Simples", "Dupla", "Múltipla"),
    "uso_solo": ("Sim", "Não"),
    "classificacao_acidente": (
        "Com Vítimas Fatais", "Com Vítimas Feridas", "Sem Vítimas", "NA",
    ),
    "mes": tuple(f"{month:02d}" for month in range(1, 13)),
}


def parse_query_integer(value: object) -> int | None:
    """Read an integer from JSON or from a query string; None when it is not one."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        return int(value)
    return None


def parse_source_date(value: object) -> datetime | None:
    """Parse a date exactly as it is written in the source CSV.

    The source writes the month first in both of its formats, M/D/YY and
    MM/DD/YYYY; only this reading matches the recorded day of the week. A first
    number above 12 can only be a day, so that value is read as DD/MM.
    """
    match = _SOURCE_DATE.fullmatch(value.strip()) if isinstance(value, str) else None
    if match is None:
        return None
    first, second, year = (int(part) for part in match.groups())
    month, day = (first, second) if first <= 12 else (second, first)
    try:
        return datetime(year + 2000 if len(match[3]) == 2 else year, month, day)
    except ValueError:
        return None
