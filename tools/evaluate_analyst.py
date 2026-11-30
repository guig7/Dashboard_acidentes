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
from analyst_queries import SOURCE

FILTER_DEFAULTS = {
    "consultar_resumo": {"ano": None, "uf": None},
    "comparar_estados": {"ano": None},
    "listar_causas": {"ano": None, "uf": None, "limite": 5},
    "consultar_serie": {
        "uf": None,
        "ano_inicio": 2017,
        "ano_fim": 2024,
    },
    "consultar_distribuicao": {
        "ano": None,
        "uf": None,
        "pagina": 1,
        "por_pagina": 10,
    },
}


def _request(base_url, question, timeout):
    request = Request(
        base_url.rstrip("/") + "/api/analista/perguntar",
        data=json.dumps({"pergunta": question}, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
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


def _score_case(payload, expected):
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
            if not (actual_operation == "consultar_resumo" and key == "metrica")
        }
        parameters_match = all(
            actual_parameters.get(key) == value
            for key, value in expected_filter_parameters.items()
        )
        correct_tool = operations == [expected["operation"]]
        correct_result = payload.get("resultado") == expected["result"]
        answer_present = bool(payload.get("resposta"))
        source_correct = payload.get("fonte") == SOURCE
        passed = (
            payload.get("status") == "respondida"
            and correct_tool
            and parameters_match
            and correct_result
            and answer_present
            and source_correct
        )
        return {
            "passed": passed,
            "correct_tool": correct_tool,
            "correct_filters": parameters_match,
            "correct_result": correct_result,
            "answer_present": answer_present,
            "source_correct": source_correct,
            "correct_refusal": None,
            "actual_operations": operations,
            "actual_filters": actual_parameters,
            "expected_filters": expected_filter_parameters,
        }

    correct_refusal = (
        payload.get("status") == "recusada"
        and payload.get("motivo") == expected["reason"]
        and payload.get("resultado") is None
        and payload.get("consulta") is None
    )
    return {
        "passed": correct_refusal and payload.get("fonte") == SOURCE,
        "correct_tool": None,
        "correct_filters": None,
        "correct_result": None,
        "answer_present": bool(payload.get("resposta")),
        "source_correct": payload.get("fonte") == SOURCE,
        "correct_refusal": correct_refusal,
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
        score = _score_case(payload, expected)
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
                "answer_present", "source_correct", "correct_refusal",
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
    refusal_results = [item for item in results if not item["expected_supported"]]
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
        "source_accuracy": accuracy("source_correct", results),
        "refusal_accuracy": accuracy("correct_refusal", refusal_results),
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
