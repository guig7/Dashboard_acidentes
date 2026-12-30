import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from evaluate_analyst import _score_case, SOURCE, _matches, evaluate, source_for_backend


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

    def test_ranked_list_may_have_more_rows_than_the_reference(self):
        expected = {
            "supported": True,
            "operation": "listar_causas",
            "parameters": {"uf": "PR", "limite": 1},
            "result": [{"causa": "A", "acidentes": 9}],
        }
        response = {
            "status": "respondida",
            "resposta": "A causa mais registrada foi A.",
            "fonte": SOURCE,
            "resultado": [{"causa": "A", "acidentes": 9}, {"causa": "B", "acidentes": 4}],
            "consulta": {
                "operacao": "listar_causas",
                "filtros": {"ano": None, "uf": "PR", "limite": 5},
            },
        }
        self.assertTrue(_matches(response, expected))
        reversed_rows = {**response, "resultado": response["resultado"][::-1]}
        self.assertFalse(_matches(reversed_rows, expected))
        other_state = {**response, "consulta": {
            "operacao": "listar_causas",
            "filtros": {"ano": None, "uf": "SC", "limite": 5},
        }}
        self.assertFalse(_matches(other_state, expected))

    def test_detailed_query_requires_every_filter_and_a_known_source(self):
        expected = {
            "supported": True,
            "operation": "analisar_registros",
            "parameters": {
                "ano": 2023,
                "filtros": {"fase_dia": "Plena Noite"},
                "agrupar_por": "uf",
                "limite": 1,
            },
            "result": [{"valor": "MG", "acidentes": 7}],
        }
        filters = {
            "ano": 2023,
            "uf": None,
            "filtros": {"fase_dia": "Plena Noite"},
            "data_inicio": None,
            "data_fim": None,
            "km_min": None,
            "km_max": None,
            "agrupar_por": "uf",
            "metrica": "acidentes",
            "limite": 10,
        }
        response = {
            "status": "respondida",
            "resposta": "MG teve 7 acidentes.",
            "fonte": source_for_backend("Cloudflare D1"),
            "resultado": [{"valor": "MG", "acidentes": 7}],
            "consulta": {"operacao": "analisar_registros", "filtros": filters},
        }
        self.assertTrue(_matches(response, expected))
        self.assertFalse(_matches({**response, "fonte": "Outra fonte"}, expected))
        for changed in ({"km_min": 10}, {"filtros": {}}, {"uf": "MG"}):
            with self.subTest(changed=changed):
                query = {"operacao": "analisar_registros", "filtros": {**filters, **changed}}
                self.assertFalse(_matches({**response, "consulta": query}, expected))

    def test_clarification_case_is_not_a_refusal(self):
        expected = {"supported": False, "status": "esclarecimento"}
        response = {
            "status": "esclarecimento",
            "resposta": "Qual critério você quer usar?",
            "consulta": None,
            "resultado": None,
            "fonte": SOURCE,
        }
        self.assertTrue(_matches(response, expected))
        self.assertFalse(_matches({**response, "status": "recusada"}, expected))

        with patch("evaluate_analyst._request", return_value=(200, response)):
            report = evaluate("https://example.test", delay_seconds=0, cases=[
                {"id": "vaga", "question": "Qual a pior BR?", "expected": expected},
            ])
        self.assertEqual(report["clarification_accuracy"], 1.0)
        self.assertIsNone(report["refusal_accuracy"])

    def test_answer_that_is_not_json_counts_as_a_failure(self):
        with patch("evaluate_analyst.urlopen") as opened:
            opened.return_value.__enter__.return_value = SimpleNamespace(
                status=200, read=lambda: b"<!doctype html>"
            )
            report = evaluate("https://example.test", delay_seconds=0, cases=[{
                "id": "html",
                "question": "Quantos acidentes?",
                "expected": {"supported": False, "reason": "previsao_futura"},
            }])
        self.assertEqual(report["passed"], 0)
        self.assertEqual(report["cases"][0]["error"], "O endpoint não retornou JSON.")
        # Cloudflare blocks the default name of urllib before the question gets to the Worker.
        self.assertNotIn("urllib", opened.call_args[0][0].get_header("User-agent").lower())

    def test_right_data_with_swapped_numbers_in_the_text_is_a_failure(self):
        rows = [{"valor": "116", "mortes": 741}, {"valor": "101", "mortes": 663}]
        filters = {"ano": 2023, "dimensao": "br", "metrica": "mortes"}
        query = {"operacao": "consultar_distribuicao", "filtros": filters}
        expected = {
            "supported": True, "operation": query["operacao"], "parameters": filters,
            "result": rows,
        }
        for answer, passed in (
            ("A BR-116 teve mais mortes, com 741.", True),
            ("A BR-101 teve mais mortes, com 741.", False),
            ("A BR-116 teve mais mortes, com 747.", False),
        ):
            with self.subTest(answer=answer):
                score = _score_case({
                    "status": "respondida",
                    "resposta": answer,
                    "fonte": "Dados PRF pré-processados do painel (2017–2024).",
                    "consulta": query,
                    "resultado": rows,
                    "consultas": [{**query, "resultado": rows, "pagina": 1}],
                }, expected, "Qual BR teve mais mortes em 2023?")
                self.assertEqual(score["passed"], passed)
                self.assertEqual(score["correct_numbers"], passed)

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
