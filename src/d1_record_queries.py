"""Validated detailed-record queries against the Cloudflare D1 binding."""

from collections.abc import Callable, Mapping
from datetime import date, datetime
import math
from typing import cast

from data_schema import (
    RECORD_FLOAT_FIELDS,
    RECORD_INTEGER_FIELDS,
)
from d1_schema import NORMALIZED_FIELDS
from record_queries import (
    RecordDataError,
    ValidatedRecordAnalysis,
    _ANALYSIS_METRIC_FIELDS,
    _normalize_filter,
    _normalize_text,
    _parse_query_date,
    validate_record_analysis,
)

D1_METRICS = tuple(_ANALYSIS_METRIC_FIELDS)
_FILTER_NORMALIZED_FIELDS = frozenset(NORMALIZED_FIELDS)
_FILTER_COLUMNS = {
    field: f"{field}_norm" for field in _FILTER_NORMALIZED_FIELDS
}
_FILTER_COLUMNS.update({"mes": "mes", "hora": "hora"})
# The database may still hold the first load, which swapped day and month whenever both
# fit in a month. Stored days above 12 are right; the others are the month of the accident.
_WEEKDAYS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")
_DATE_SAMPLE_SQL = "SELECT data_iso, dia_semana FROM records LIMIT 50"
_DATE_FIELDS = frozenset({"mes", "data_inversa"})
_STORED_DATE_SQL = {"mes": "mes", "data_iso": "data_iso", "data_inversa": "data_inversa"}
_SWAPPED_DATE_SQL = {
    "mes": "CASE WHEN substr(data_iso, 9, 2) <= '12' THEN substr(data_iso, 9, 2) ELSE mes END",
    "data_iso": (
        "CASE WHEN substr(data_iso, 9, 2) <= '12' THEN substr(data_iso, 1, 5)"
        " || substr(data_iso, 9, 2) || '-' || substr(data_iso, 6, 2) ELSE data_iso END"
    ),
    "data_inversa": (
        "CASE WHEN substr(data_iso, 9, 2) <= '12' THEN substr(data_iso, 6, 2) || '/'"
        " || substr(data_iso, 9, 2) || '/' || substr(data_iso, 1, 4) ELSE data_inversa END"
    ),
}
_METRIC_SQL = {
    metric: (
        "COUNT(*)" if field is None else f"COALESCE(SUM({field}), 0)"
    )
    for metric, field in _ANALYSIS_METRIC_FIELDS.items()
}


def has_swapped_dates(
    execute: Callable[[str, tuple[object, ...]], list[Mapping[str, object]]],
) -> bool:
    """Compare stored dates with the weekday that the PRF recorded for each accident."""
    stored = swapped = 0
    for row in execute(_DATE_SAMPLE_SQL, ()):
        try:
            value = date.fromisoformat(cast(str, row["data_iso"]))
            weekday = _WEEKDAYS.index(cast(str, row["dia_semana"]).strip().lower()[:3])
        except (AttributeError, TypeError, ValueError):
            continue
        if value.day <= 12 and value.day != value.month:
            stored += value.weekday() == weekday
            swapped += date(value.year, value.day, value.month).weekday() == weekday
    return swapped > stored


def uses_dates(payload: object) -> bool:
    analysis = validate_record_analysis(payload)
    return bool(
        _DATE_FIELDS & {*analysis.filters, analysis.group_by, *analysis.fields}
        or analysis.start_date
        or analysis.end_date
    )


def analyze_d1_records(
    payload: object,
    execute: Callable[[str, tuple[object, ...]], list[Mapping[str, object]]],
    swapped_dates: bool = False,
) -> dict[str, object]:
    analysis = validate_record_analysis(payload)
    date_sql = _SWAPPED_DATE_SQL if swapped_dates else _STORED_DATE_SQL
    where_sql, parameters = _build_where(analysis, swapped_dates)
    metrics_sql = ", ".join(
        f"{expression} AS {metric}" for metric, expression in _METRIC_SQL.items()
    )
    response_filters = {
        "ano": analysis.year,
        "uf": analysis.state,
        "filtros": dict(analysis.filters),
        "data_inicio": analysis.data_start,
        "data_fim": analysis.data_end,
        "km_min": analysis.km_min,
        "km_max": analysis.km_max,
    }

    if analysis.group_by is not None:
        group_expression, display_expression, order_expression = _group_expressions(
            analysis.group_by, date_sql
        )
        # The window totals cover every group before LIMIT, so one scan answers it all.
        group_sql = (
            f"SELECT {display_expression} AS valor, {metrics_sql},"
            " SUM(COUNT(*)) OVER () AS total_registros,"
            " COUNT(*) OVER () AS total_categorias"
            f" FROM records WHERE {where_sql}"
            + f" GROUP BY {group_expression}"
            + f" ORDER BY {analysis.metric} DESC, {order_expression} ASC"
            + " LIMIT ?"
        )
        grouped_rows = execute(group_sql, (*parameters, analysis.limit))
        window_totals = grouped_rows[0] if grouped_rows else {}
        groups = [
            {
                "valor": row["valor"],
                **{
                    metric: _number(row.get(metric))
                    for metric in D1_METRICS
                },
            }
            for row in grouped_rows
        ]
        return {
            "filtros": {
                **response_filters,
                "agrupar_por": analysis.group_by,
                "metrica": analysis.metric,
            },
            "modo": "agrupamento",
            "total_registros": _number(window_totals.get("total_registros", 0)),
            "total_categorias": _number(window_totals.get("total_categorias", 0)),
            "resultado": groups,
        }

    aggregate = _one_row(
        execute(f"SELECT {metrics_sql} FROM records WHERE {where_sql}", parameters)
    )
    sample_columns = ", ".join(
        _sample_expression(field, date_sql) + f" AS {field}"
        for field in analysis.fields
    )
    sample_sql = (
        f"SELECT {sample_columns} FROM records WHERE {where_sql}"
        " ORDER BY rowid LIMIT ?"
    )
    sample_rows = execute(sample_sql, (*parameters, analysis.limit))
    samples = [
        {field: row.get(field) for field in analysis.fields}
        for row in sample_rows
    ]
    return {
        "filtros": {**response_filters, "campos": list(analysis.fields)},
        "modo": "amostra",
        "total_registros": _number(aggregate.get("acidentes")),
        "resultado": {
            "totais": {
                metric: _number(aggregate.get(metric))
                for metric in D1_METRICS
            },
            "registros": samples,
        },
    }


def _build_where(
    analysis: ValidatedRecordAnalysis,
    swapped_dates: bool = False,
) -> tuple[str, tuple[object, ...]]:
    date_sql = _SWAPPED_DATE_SQL if swapped_dates else _STORED_DATE_SQL
    clauses = []
    parameters = []
    if analysis.year is not None:
        clauses.append("ano = ?")
        parameters.append(analysis.year)
    if analysis.state is not None:
        clauses.append("uf_norm = ?")
        parameters.append(_normalize_text(analysis.state))

    for field, expected in analysis.filters.items():
        if expected is None:
            if field in {"mes", "hora"}:
                clauses.append("1 = 0")
            else:
                clauses.append(f"{field} IS NULL")
            continue
        if field in RECORD_INTEGER_FIELDS:
            clauses.append(f"{field} = ?")
            parameters.append(expected)
        elif field in RECORD_FLOAT_FIELDS:
            clauses.append(f"ABS({field} - ?) <= 0.000001")
            parameters.append(expected)
        elif field == "data_inversa":
            value = cast(datetime, _parse_query_date(expected))
            # Swapping the parameter instead of the column keeps the index in use.
            stored_format = "%Y-%d-%m" if swapped_dates and value.day <= 12 else "%Y-%m-%d"
            clauses.append("data_iso = ?")
            parameters.append(value.strftime(stored_format))
        elif field == "mes":
            clauses.append(f"{date_sql['mes']} = ?")
            parameters.append(_normalize_filter(field, cast(str, expected)))
        else:
            clauses.append(f"{_FILTER_COLUMNS[field]} = ?")
            parameters.append(_normalize_filter(field, cast(str, expected)))

    if swapped_dates and analysis.start_date and analysis.end_date and analysis.year is None:
        # The year is stored correctly and spares a scan of the whole table.
        clauses.append("ano BETWEEN ? AND ?")
        parameters.extend((analysis.start_date.year, analysis.end_date.year))
    if analysis.start_date is not None:
        clauses.append(f"{date_sql['data_iso']} >= ?")
        parameters.append(analysis.start_date.strftime("%Y-%m-%d"))
    if analysis.end_date is not None:
        clauses.append(f"{date_sql['data_iso']} <= ?")
        parameters.append(analysis.end_date.strftime("%Y-%m-%d"))
    if analysis.km_min is not None:
        clauses.append("km >= ?")
        parameters.append(analysis.km_min)
    if analysis.km_max is not None:
        clauses.append("km <= ?")
        parameters.append(analysis.km_max)

    if not clauses:
        raise RecordDataError("A consulta D1 não contém um escopo válido.")
    return " AND ".join(clauses), tuple(parameters)


def _group_expressions(field: str, date_sql: Mapping[str, str]) -> tuple[str, str, str]:
    if field == "ano":
        expression = "COALESCE(CAST(ano AS TEXT), 'Não informado')"
        return expression, expression, expression
    if field in {"mes", "hora"}:
        expression = f"COALESCE({date_sql.get(field, field)}, 'Não informado')"
        return expression, expression, expression
    if field == "data_inversa":
        expression = f"COALESCE({date_sql[field]}, 'Não informado')"
        order_expression = f"COALESCE({date_sql['data_iso']}, 'nao informado')"
        return expression, expression, order_expression
    if field in _FILTER_NORMALIZED_FIELDS:
        expression = f"COALESCE({field}, 'Não informado')"
        order_expression = f"MIN(COALESCE({field}_norm, 'nao informado'))"
        return expression, expression, order_expression
    expression = f"COALESCE({field}, 'Não informado')"
    return expression, expression, expression


def _sample_expression(field: str, date_sql: Mapping[str, str]) -> str:
    if field == "ano":
        return "COALESCE(CAST(ano AS TEXT), 'Não informado')"
    if field in {"mes", "hora"}:
        return f"COALESCE({date_sql.get(field, field)}, 'Não informado')"
    if field == "data_inversa":
        return date_sql[field]
    return field


def _one_row(rows: list[Mapping[str, object]]) -> Mapping[str, object]:
    if len(rows) != 1:
        raise RecordDataError("A consulta D1 retornou um resultado inesperado.")
    return rows[0]


def _number(value: object) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RecordDataError("A consulta D1 retornou uma métrica inválida.")
    if not math.isfinite(value):
        raise RecordDataError("A consulta D1 retornou uma métrica não finita.")
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value
