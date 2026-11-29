"""Validated detailed-record queries against the Cloudflare D1 binding."""

from collections.abc import Callable, Mapping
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
    _parse_date,
    validate_record_analysis,
)

D1_METRICS = tuple(_ANALYSIS_METRIC_FIELDS)
_FILTER_NORMALIZED_FIELDS = frozenset(NORMALIZED_FIELDS)
_FILTER_COLUMNS = {
    field: f"{field}_norm" for field in _FILTER_NORMALIZED_FIELDS
}
_FILTER_COLUMNS.update({"mes": "mes", "hora": "hora"})
_METRIC_SQL = {
    metric: (
        "COUNT(*)" if field is None else f"COALESCE(SUM({field}), 0)"
    )
    for metric, field in _ANALYSIS_METRIC_FIELDS.items()
}


def analyze_d1_records(
    payload: object,
    execute: Callable[[str, tuple[object, ...]], list[Mapping[str, object]]],
) -> dict[str, object]:
    analysis = validate_record_analysis(payload)
    where_sql, parameters = _build_where(analysis)
    aggregate_sql = (
        "SELECT "
        + ", ".join(
            f"{expression} AS {metric}"
            for metric, expression in _METRIC_SQL.items()
        )
        + f" FROM records WHERE {where_sql}"
    )
    aggregate = _one_row(execute(aggregate_sql, parameters))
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
            analysis.group_by
        )
        total_categories_sql = (
            "SELECT COUNT(DISTINCT "
            + group_expression
            + f") AS total_categorias FROM records WHERE {where_sql}"
        )
        total_categories = _one_row(
            execute(total_categories_sql, parameters)
        ).get("total_categorias", 0)
        group_sql = (
            f"SELECT {display_expression} AS valor, "
            + ", ".join(
                f"{expression} AS {metric}"
                for metric, expression in _METRIC_SQL.items()
            )
            + f" FROM records WHERE {where_sql}"
            + f" GROUP BY {group_expression}"
            + f" ORDER BY {analysis.metric} DESC, {order_expression} ASC"
            + " LIMIT ?"
        )
        grouped_rows = execute(group_sql, (*parameters, analysis.limit))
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
            "total_registros": _number(aggregate.get("acidentes")),
            "total_categorias": _number(total_categories),
            "resultado": groups,
        }

    sample_columns = ", ".join(
        _sample_expression(field) + f" AS {field}"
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
) -> tuple[str, tuple[object, ...]]:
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
            parsed_date = _parse_date(cast(str, expected))
            if parsed_date is None:
                clauses.append("data_inversa_norm = ?")
                parameters.append(_normalize_filter(field, cast(str, expected)))
            else:
                clauses.append("data_iso = ?")
                parameters.append(parsed_date.strftime("%Y-%m-%d"))
        else:
            clauses.append(f"{_FILTER_COLUMNS[field]} = ?")
            parameters.append(_normalize_filter(field, cast(str, expected)))

    if analysis.start_date is not None:
        clauses.append("data_iso >= ?")
        parameters.append(analysis.start_date.strftime("%Y-%m-%d"))
    if analysis.end_date is not None:
        clauses.append("data_iso <= ?")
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


def _group_expressions(field: str) -> tuple[str, str, str]:
    if field == "ano":
        expression = "COALESCE(CAST(ano AS TEXT), 'Não informado')"
        return expression, expression, expression
    if field in {"mes", "hora"}:
        expression = f"COALESCE({field}, 'Não informado')"
        return expression, expression, expression
    if field == "data_inversa":
        expression = "COALESCE(data_inversa, 'Não informado')"
        order_expression = "COALESCE(data_inversa_norm, 'nao informado')"
        return expression, expression, order_expression
    if field in _FILTER_NORMALIZED_FIELDS:
        expression = f"COALESCE({field}, 'Não informado')"
        order_expression = f"MIN(COALESCE({field}_norm, 'nao informado'))"
        return expression, expression, order_expression
    expression = f"COALESCE({field}, 'Não informado')"
    return expression, expression, expression


def _sample_expression(field: str) -> str:
    if field == "ano":
        return "COALESCE(CAST(ano AS TEXT), 'Não informado')"
    if field in {"mes", "hora"}:
        return f"COALESCE({field}, 'Não informado')"
    if field == "data_inversa":
        return "data_inversa"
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
