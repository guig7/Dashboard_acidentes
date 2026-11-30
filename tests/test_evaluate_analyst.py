import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from evaluate_analyst import _matches, evaluate


class EvaluateAnalystTests(unittest.TestCase):
    def test_supported_case_requires_expected_result_and_tool(self):
        expected = {
            "supported": True,
            "operation": "consultar_resumo",
            "result": {"acidentes": 20},
        }
        response = {
            "status": "respondida",
            "resposta": "Foram registrados 20 acidentes.",
            "fonte": "Dados PRF pré-processados do painel (2017–2024).",
            "resultado": {"acidentes": 20},
            "consulta": {
                "operacao": "consultar_resumo",
                "filtros": {"ano": None, "uf": None},
            },
        }
        self.assertTrue(_matches(response, expected))
        wrong_result = {**response, "resultado": {"acidentes": 21}}
        wrong_operation = {
            **response,
            "consulta": {"operacao": "listar_causas"},
        }
        self.assertFalse(_matches(wrong_result, expected))
        self.assertFalse(_matches(wrong_operation, expected))

    def test_refusal_case_requires_the_expected_reason(self):
        expected = {"supported": False, "reason": "previsao_futura"}
        self.assertTrue(_matches({
            "status": "recusada",
            "motivo": "previsao_futura",
            "resultado": None,
            "resposta": "A base é histórica.",
            "consulta": None,
            "fonte": "Dados PRF pré-processados do painel (2017–2024).",
        }, expected))
        self.assertFalse(_matches({
            "status": "recusada",
            "motivo": "fora_do_escopo",
            "resultado": None,
            "resposta": "Não suportado.",
            "consulta": None,
            "fonte": "Dados PRF pré-processados do painel (2017–2024).",
        }, expected))

    def test_evaluation_reports_accuracy_and_tool_choice(self):
        cases = [{
            "id": "case-1",
            "question": "Quantos acidentes?",
            "expected": {
                "supported": True,
                "operation": "consultar_resumo",
                "result": {"acidentes": 20},
            },
        }]
        payload = {
            "status": "respondida",
            "resposta": "20 acidentes.",
            "fonte": "Dados PRF pré-processados do painel (2017–2024).",
            "resultado": {"acidentes": 20},
            "consulta": {
                "operacao": "consultar_resumo",
                "filtros": {"ano": None, "uf": None},
            },
        }
        with (
            patch("evaluate_analyst._request", return_value=(200, payload)),
            patch("evaluate_analyst.time.perf_counter", side_effect=[1.0, 1.012]),
        ):
            report = evaluate("https://example.test", delay_seconds=0, cases=cases)

        self.assertEqual(report["accuracy"], 1.0)
        self.assertEqual(report["mean_latency_ms"], 12)
        self.assertEqual(report["tool_selection_accuracy"], 1.0)
        self.assertEqual(report["filter_accuracy"], 1.0)
        self.assertEqual(report["structured_result_accuracy"], 1.0)
        self.assertEqual(report["source_accuracy"], 1.0)
        self.assertEqual(report["cases"][0]["actual_operations"], ["consultar_resumo"])
        self.assertEqual(report["cases"][0]["expected_filters"], {"ano": None, "uf": None})


if __name__ == "__main__":
    unittest.main()
