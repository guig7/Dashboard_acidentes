"""Evaluate the deployed analyst against the versioned reference questions."""

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = ROOT / "tests" / "fixtures" / "analyst_questions.json"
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


def _matches(payload, expected):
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
        parameters_match = all(
            actual_parameters.get(key) == value
            for key, value in expected_parameters.items()
            if not (actual_operation == "consultar_resumo" and key == "metrica")
        )
        return (
            payload.get("status") == "respondida"
            and operations == [expected["operation"]]
            and parameters_match
            and payload.get("resultado") == expected["result"]
            and bool(payload.get("resposta"))
            and bool(payload.get("fonte"))
        )
    return (
        payload.get("status") == "recusada"
        and payload.get("motivo") == expected["reason"]
        and payload.get("resultado") is None
        and payload.get("consulta") is None
    )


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
        query = payload.get("consulta")
        if isinstance(query, dict):
            actual_operations = [query.get("operacao")]
        elif isinstance(query, list):
            actual_operations = [item.get("operacao") for item in query if isinstance(item, dict)]
        else:
            actual_operations = []
        matched = status == 200 and _matches(payload, expected)
        results.append({
            "id": case["id"],
            "http_status": status,
            "passed": matched,
            "latency_ms": duration_ms,
            "expected_supported": expected["supported"],
            "actual_status": payload.get("status"),
            "actual_operations": actual_operations,
            "actual_refusal": payload.get("motivo"),
            "error": payload.get("erro"),
        })
        if index + 1 < len(selected_cases) and delay_seconds > 0:
            time.sleep(delay_seconds)

    passed = sum(item["passed"] for item in results)
    latency_values = [item["latency_ms"] for item in results]
    return {
        "passed": passed,
        "total": len(results),
        "accuracy": round(passed / len(results), 4) if results else None,
        "mean_latency_ms": (
            round(sum(latency_values) / len(latency_values))
            if latency_values else None
        ),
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
