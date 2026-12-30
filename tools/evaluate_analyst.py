"""Evaluate the deployed analyst against the versioned reference questions."""

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
FIXTURE_PATH = ROOT / "tests" / "fixtures" / "analyst_questions.json"
from analyst_ai import _find_swapped_numbers, _find_unsupported_numbers
from analyst_queries import SOURCE, source_for_backend

FILTER_DEFAULTS = {
    "consultar_resumo": {"ano": None, "uf": None},
    "comparar_estados": {"ano": None},
    "listar_causas": {"ano": None, "uf": None},
    "consultar_serie": {
        "uf": None,
        "ano_inicio": 2017,
        "ano_fim": 2024,
    },
    "consultar_distribuicao": {
        "ano": None,
        "uf": None,
        "pagina": 1,
    },
    "analisar_registros": {
        "ano": None,
        "uf": None,
        "filtros": {},
        "data_inicio": None,
        "data_fim": None,
        "km_min": None,
        "km_max": None,
    },
}
# Questions rarely say how many rows they want, so list sizes are not exact filters.
LIST_SIZE_PARAMETERS = frozenset({"limite", "por_pagina"})
SOURCES = frozenset({
    SOURCE,
    source_for_backend("Cloudflare D1"),
    source_for_backend("JSON Static Assets"),
})


def _request(base_url, question, timeout):
    request = Request(
        base_url.rstrip("/") + "/api/analista/perguntar",
        data=json.dumps({"pergunta": question}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            # Cloudflare refuses the default name of urllib with error 1010.
            "User-Agent": "dashboard-acidentes-evaluator/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return response.status, payload
    except HTTPError as error:
        try:
            payload = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = {"erro": f"HTTP {error.code}"}
        return error.code, payload
    except (TimeoutError, URLError) as error:
        return None, {"erro": str(error)}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, {"erro": "O endpoint não retornou JSON."}


def _covers_expected_result(actual, expected):
    """Accept extra rows after the expected ones when the query returns a ranked list."""
    result = expected["result"]
    if LIST_SIZE_PARAMETERS & set(expected.get("parameters", {})) and isinstance(actual, list):
        return actual[:len(result)] == result
    return actual == result


def _has_correct_numbers(payload, question):
    """Read the text too: right data can still be described with wrong or swapped numbers."""
    answer, consultations = payload.get("resposta"), payload.get("consultas")
    if not isinstance(answer, str) or not isinstance(consultations, list):
        return True
    return not (
        _find_unsupported_numbers(answer, question, consultations)
        or _find_swapped_numbers(answer, consultations)
    )


def _score_case(payload, expected, question=""):
    if expected["supported"]:
        query = payload.get("consulta")
        if isinstance(query, dict):
            operations = [query.get("operacao")]
        elif isinstance(query, list):
            operations = [item.get("operacao") for item in query if isinstance(item, dict)]
        else:
            operations = []
        actual_operation = query.get("operacao") if isinstance(query, dict) else None
        consultations = payload.get("consultas")
        detailed_query = (
            consultations[0]
            if isinstance(consultations, list) and len(consultations) == 1
            and isinstance(consultations[0], dict)
            else query if isinstance(query, dict) else {}
        )
        actual_filters = detailed_query.get("filtros")
        if not isinstance(actual_filters, dict):
            actual_filters = {}
        actual_parameters = {
            **actual_filters,
            **{
                key: detailed_query[key]
                for key in ("pagina", "por_pagina")
                if key in detailed_query
            },
        }
        expected_parameters = {
            **FILTER_DEFAULTS.get(expected["operation"], {}),
            **expected.get("parameters", {}),
        }
        expected_filter_parameters = {
            key: value
            for key, value in expected_parameters.items()
            if key not in LIST_SIZE_PARAMETERS
            and not (actual_operation == "consultar_resumo" and key == "metrica")
        }
        parameters_match = all(
            actual_parameters.get(key) == value
            for key, value in expected_filter_parameters.items()
        )
        correct_tool = operations == [expected["operation"]]
        correct_result = _covers_expected_result(payload.get("resultado"), expected)
        answer_present = bool(payload.get("resposta"))
        correct_numbers = _has_correct_numbers(payload, question)
        source_correct = payload.get("fonte") in SOURCES
        passed = (
            payload.get("status") == "respondida"
            and correct_tool
            and parameters_match
            and correct_result
            and answer_present
            and correct_numbers
            and source_correct
        )
        return {
            "passed": passed,
            "correct_tool": correct_tool,
            "correct_filters": parameters_match,
            "correct_result": correct_result,
            "answer_present": answer_present,
            "correct_numbers": correct_numbers,
            "source_correct": source_correct,
            "correct_refusal": None,
            "correct_clarification": None,
            "actual_operations": operations,
            "actual_filters": actual_parameters,
            "expected_filters": expected_filter_parameters,
        }

    status = expected.get("status", "recusada")
    abstained = (
        payload.get("status") == status
        and payload.get("motivo") == expected.get("reason")
        and payload.get("resultado") is None
        and payload.get("consulta") is None
    )
    return {
        "passed": abstained and payload.get("fonte") == SOURCE,
        "correct_tool": None,
        "correct_filters": None,
        "correct_result": None,
        "correct_numbers": None,
        "answer_present": bool(payload.get("resposta")),
        "source_correct": payload.get("fonte") == SOURCE,
        "correct_refusal": abstained if status == "recusada" else None,
        "correct_clarification": abstained if status == "esclarecimento" else None,
        "actual_operations": [],
        "actual_filters": None,
        "expected_filters": None,
    }


def _matches(payload, expected):
    return _score_case(payload, expected)["passed"]


def evaluate(base_url, delay_seconds=13, timeout=45, cases=None):
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    selected_cases = fixture["cases"] if cases is None else cases
    results = []

    for index, case in enumerate(selected_cases):
        started_at = time.perf_counter()
        status, payload = _request(base_url, case["question"], timeout)
        if not isinstance(payload, dict):
            payload = {}
        duration_ms = round((time.perf_counter() - started_at) * 1000)
        expected = case["expected"]
        score = _score_case(payload, expected, case["question"])
        matched = status == 200 and score["passed"]
        results.append({
            "id": case["id"],
            "http_status": status,
            "passed": matched,
            "latency_ms": duration_ms,
            "expected_supported": expected["supported"],
            "actual_status": payload.get("status"),
            "actual_operations": score["actual_operations"],
            "actual_filters": score["actual_filters"],
            "expected_filters": score["expected_filters"],
            "actual_refusal": payload.get("motivo"),
            "error": payload.get("erro"),
            "metrics": {key: score[key] for key in (
                "correct_tool", "correct_filters", "correct_result",
                "answer_present", "correct_numbers", "source_correct", "correct_refusal",
                "correct_clarification",
            )},
        })
        if index + 1 < len(selected_cases) and delay_seconds > 0:
            time.sleep(delay_seconds)

    passed = sum(item["passed"] for item in results)
    latency_values = [item["latency_ms"] for item in results]
    def accuracy(metric, eligible):
        values = [item["metrics"][metric] for item in eligible]
        values = [value for value in values if value is not None]
        return round(sum(values) / len(values), 4) if values else None

    supported_results = [item for item in results if item["expected_supported"]]
    unsupported_results = [item for item in results if not item["expected_supported"]]
    return {
        "passed": passed,
        "total": len(results),
        "accuracy": round(passed / len(results), 4) if results else None,
        "mean_latency_ms": (
            round(sum(latency_values) / len(latency_values))
            if latency_values else None
        ),
        "tool_selection_accuracy": accuracy("correct_tool", supported_results),
        "filter_accuracy": accuracy("correct_filters", supported_results),
        "structured_result_accuracy": accuracy("correct_result", supported_results),
        "answer_presence_rate": accuracy("answer_present", results),
        "answer_numbers_accuracy": accuracy("correct_numbers", supported_results),
        "source_accuracy": accuracy("source_correct", results),
        "refusal_accuracy": accuracy("correct_refusal", unsupported_results),
        "clarification_accuracy": accuracy("correct_clarification", unsupported_results),
        "cases": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        required=True,
        help="URL base do Worker com o analista habilitado.",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=13,
        help="Pausa entre perguntas para respeitar o limite por IP (padrão: 13).",
    )
    parser.add_argument("--timeout", type=float, default=45)
    args = parser.parse_args()
    if args.delay_seconds < 0 or args.timeout <= 0:
        parser.error("--delay-seconds deve ser >= 0 e --timeout deve ser > 0.")

    report = evaluate(args.base_url, args.delay_seconds, args.timeout)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
