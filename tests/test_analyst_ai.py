import json
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

from analyst_ai import (
    AnalystAIError,
    MODEL_ID,
    MAX_ANSWER_COMPLETION_TOKENS,
    MAX_PLAN_COMPLETION_TOKENS,
    MAX_RECORD_TOOL_CALLS,
    MAX_TOOL_CALLS,
    TOOLS,
    _find_swapped_numbers,
    _find_unsupported_numbers,
    _resolve_common_question,
    analyze_question,
    build_answer_options,
    build_inference_options,
    is_ai_enabled,
    validate_question,
)
from analyst_queries import SOURCE
from data_schema import RECORD_FILTER_FIELDS
from evaluate_analyst import _covers_expected_result
from record_queries import RecordScopeError, analyze_records


FIXTURE_PATH = ROOT / "tests" / "fixtures" / "analyst_questions.json"
SUMMARY_PATH = ROOT / "public" / "data" / "summary.json"
ANALYTICS_DIR = ROOT / "public" / "data" / "analytics"
RECORDS_DIR = ROOT / "public" / "data" / "records"
SCRIPT_PATH = ROOT / "static" / "script.js"


class AnalystAITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        cls.summaries = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))

    def test_inference_request_uses_fixed_model_and_bounded_output(self):
        options = build_inference_options("Quantos acidentes houve em 2022?")

        self.assertEqual(MODEL_ID, "@cf/zai-org/glm-4.7-flash")
        self.assertEqual(options["max_completion_tokens"], MAX_PLAN_COMPLETION_TOKENS)
        self.assertEqual(options["temperature"], 0)
        self.assertFalse(options["store"])
        self.assertEqual(options["tool_choice"], "auto")
        self.assertTrue(options["parallel_tool_calls"])
        self.assertFalse(options["chat_template_kwargs"]["enable_thinking"])
        self.assertIn("causou mais mortes", options["messages"][0]["content"])
        self.assertIn("não recuse por falta de dados", options["messages"][0]["content"])
        self.assertIn("'cilma' para 'clima'", options["messages"][0]["content"])
        self.assertTrue(all(tool["type"] == "function" for tool in TOOLS))
        self.assertTrue(all("name" in tool["function"] for tool in TOOLS))
        record_tool = next(
            tool["function"] for tool in TOOLS
            if tool["function"]["name"] == "analisar_registros"
        )
        self.assertEqual(
            set(record_tool["parameters"]["properties"]["filtros"]["properties"]),
            RECORD_FILTER_FIELDS,
        )

    def test_answer_request_contains_only_question_and_structured_results(self):
        consultations = [{
            "operacao": "consultar_resumo",
            "filtros": {"ano": 2022, "uf": None},
            "resultado": {"acidentes": 25532},
        }]

        options = build_answer_options("Quantos acidentes houve em 2022?", consultations)
        context = json.loads(options["messages"][1]["content"])

        self.assertEqual(options["max_completion_tokens"], MAX_ANSWER_COMPLETION_TOKENS)
        self.assertEqual(options["temperature"], 0.2)
        self.assertNotIn("tools", options)
        self.assertEqual(context["pergunta"], "Quantos acidentes houve em 2022?")
        self.assertEqual(context["consultas"], consultations)
        self.assertIn("não invente valores", options["messages"][0]["content"])
        self.assertNotIn("fonte", context)
        self.assertIn("não cite a fonte", options["messages"][0]["content"])

    def test_reference_cases_flow_through_mocked_tool_calls(self):
        for case in self.fixture["cases"]:
            if case.get("route") == "deterministica":
                continue
            with self.subTest(case=case["id"]):
                expected = case["expected"]
                model_response = {
                    "choices": [{
                        "message": {
                            "tool_calls": [{
                                "type": "function",
                                "function": {
                                    "name": expected["operation"],
                                    "arguments": json.dumps(expected["parameters"]),
                                },
                            }],
                        },
                    }],
                }

                def infer(options):
                    if "tools" in options:
                        return model_response
                    return {
                        "choices": [{
                            "message": {"content": "Resposta baseada nos dados consultados."},
                        }],
                    }

                result = analyze_question(
                    case["question"],
                    self.summaries,
                    infer,
                    distribution_loader=self._load_distribution,
                    record_analyzer=self._analyze_records,
                )

                if expected["supported"]:
                    self.assertEqual(result["status"], "respondida")
                    # Rankings may bring more rows than the reference, as in the evaluator.
                    self.assertTrue(
                        _covers_expected_result(result["resultado"], expected), result["resultado"]
                    )
                    self.assertEqual(result["fonte"], SOURCE)
                    self.assertTrue(result["resposta"])
                    self.assertEqual(result["resposta"], "Resposta baseada nos dados consultados.")
                    self.assertNotIn(SOURCE, result["resposta"])
                else:
                    self.assertEqual(result["status"], "recusada")
                    self.assertEqual(result["motivo"], expected["reason"])
                    self.assertIsNone(result["resultado"])

    def test_multi_part_question_runs_each_query_and_synthesizes_all_results(self):
        question = (
            "Qual estado teve mais acidentes em 2023 e qual a maior causa nesse período?"
        )
        plan = {
            "choices": [{
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "consultar_distribuicao",
                                "arguments": json.dumps({
                                    "ano": 2023,
                                    "dimensao": "uf",
                                    "metrica": "acidentes",
                                    "por_pagina": 1,
                                }),
                            },
                        },
                        {
                            "function": {
                                "name": "listar_causas",
                                "arguments": json.dumps({"ano": 2023, "limite": 1}),
                            },
                        },
                    ],
                },
            }],
        }
        final_answer = (
            "Em 2023, MG teve 9.007 acidentes. A causa registrada mais frequente foi "
            "Reação tardia ou ineficiente do condutor, com 9.855 acidentes."
        )
        inference_calls = []

        def infer(options):
            inference_calls.append(options)
            if "tools" in options:
                return plan
            context = json.loads(options["messages"][1]["content"])
            self.assertEqual(context["pergunta"], question)
            self.assertEqual(len(context["consultas"]), 2)
            self.assertEqual(context["consultas"][0]["resultado"][0]["valor"], "MG")
            self.assertEqual(context["consultas"][0]["resultado"][0]["acidentes"], 9007)
            self.assertEqual(
                context["consultas"][1]["resultado"][0]["causa"],
                "Reação tardia ou ineficiente do condutor",
            )
            self.assertEqual(context["consultas"][1]["resultado"][0]["acidentes"], 9855)
            return {"choices": [{"message": {"content": final_answer}}]}

        result = analyze_question(
            question,
            self.summaries,
            infer,
            distribution_loader=self._load_distribution,
        )

        self.assertEqual(len(inference_calls), 2)
        self.assertEqual(result["status"], "respondida")
        self.assertEqual(result["resposta"], final_answer)
        self.assertNotIn(SOURCE, result["resposta"])
        self.assertEqual(result["fonte"], SOURCE)
        self.assertEqual(len(result["consultas"]), 2)
        self.assertEqual(result["consulta"][0]["operacao"], "consultar_distribuicao")
        self.assertEqual(result["consulta"][1]["operacao"], "listar_causas")

    def test_record_analysis_tool_uses_filtered_structured_results(self):
        question = "Qual causa teve mais acidentes com chuva na BR-116 em MG em 2023?"
        arguments = {
            "ano": 2023,
            "uf": "MG",
            "filtros": {
                "br": "116",
                "condicao_metereologica": "Chuva",
            },
            "agrupar_por": "causa_acidente",
            "metrica": "acidentes",
            "limite": 1,
        }
        record_result = {
            "filtros": {
                "ano": 2023,
                "uf": "MG",
                "filtros": {
                    "br": "116",
                    "condicao_metereologica": "Chuva",
                },
                "agrupar_por": "causa_acidente",
                "metrica": "acidentes",
            },
            "modo": "agrupamento",
            "total_registros": 20,
            "total_categorias": 4,
            "resultado": [{
                "valor": "Acúmulo de água",
                "acidentes": 8,
                "mortes": 1,
                "feridos": 4,
            }],
        }
        plan = {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "analisar_registros",
                            "arguments": json.dumps(arguments),
                        },
                    }],
                },
            }],
        }

        def infer(options):
            if "tools" in options:
                return plan
            context = json.loads(options["messages"][1]["content"])
            self.assertEqual(context["consultas"][0]["total_registros"], 20)
            self.assertEqual(
                context["consultas"][0]["resultado"][0]["valor"],
                "Acúmulo de água",
            )
            return {
                "choices": [{
                    "message": {
                        "content": "A causa registrada mais frequente foi Acúmulo de água.",
                    },
                }],
            }

        def record_analyzer(query):
            self.assertEqual(query, {"operacao": "analisar_registros", **arguments})
            return record_result

        result = analyze_question(
            question,
            self.summaries,
            infer,
            record_analyzer=record_analyzer,
        )

        self.assertEqual(result["status"], "respondida")
        self.assertEqual(result["consultas"][0]["total_registros"], 20)
        self.assertIn("Acúmulo de água", result["resposta"])

    def test_record_analysis_requests_narrower_scope_when_scan_is_too_large(self):
        plan = {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "analisar_registros",
                            "arguments": '{"uf":"MG","agrupar_por":"br"}',
                        },
                    }],
                },
            }],
        }

        def too_broad(_query):
            raise RecordScopeError("amplo")

        result = analyze_question(
            "Quais BRs tiveram mais acidentes em Minas Gerais?",
            self.summaries,
            lambda _options: plan,
            record_analyzer=too_broad,
        )

        self.assertEqual(result["status"], "recusada")
        self.assertEqual(result["motivo"], "recorte_amplo")
        self.assertIn("informe um ano ou uma UF", result["resposta"])

    def test_record_tool_call_count_is_bounded(self):
        tool_call = {
            "function": {
                "name": "analisar_registros",
                "arguments": '{"ano":2023}',
            },
        }
        plan = {
            "choices": [{
                "message": {"tool_calls": [tool_call] * (MAX_RECORD_TOOL_CALLS + 1)},
            }],
        }

        with self.assertRaises(AnalystAIError):
            analyze_question(
                "Pergunta",
                self.summaries,
                lambda _options: plan,
            )

    def test_rejects_empty_and_overlong_questions(self):
        with self.assertRaises(ValueError):
            validate_question("   ")
        with self.assertRaises(ValueError):
            validate_question("x" * 501)

    def test_analyst_is_available_only_with_flag_and_required_bindings(self):
        self.assertFalse(is_ai_enabled(SimpleNamespace()))
        self.assertFalse(
            is_ai_enabled(
                SimpleNamespace(
                    ANALYST_AI_ENABLED="true",
                    AI=object(),
                    ANALYST_RATE_LIMITER=None,
                )
            )
        )
        self.assertTrue(
            is_ai_enabled(
                SimpleNamespace(
                    ANALYST_AI_ENABLED="true",
                    AI=object(),
                    ANALYST_RATE_LIMITER=object(),
                )
            )
        )

    def test_rejects_oversized_or_malformed_tool_plans(self):
        with self.assertRaises(AnalystAIError):
            analyze_question(
                "Pergunta",
                self.summaries,
                lambda _options: {
                    "choices": [{
                        "message": {
                            "tool_calls": [{
                                "function": {
                                    "name": "consultar_resumo",
                                    "arguments": '{"ano":2022,"metrica":"acidentes"}',
                                },
                            }] * (MAX_TOOL_CALLS + 1),
                        },
                    }],
                },
            )
        with self.assertRaises(AnalystAIError):
            analyze_question(
                "Pergunta",
                self.summaries,
                lambda _options: {
                    "choices": [{
                        "message": {
                            "tool_calls": [{
                                "function": {
                                    "name": "consultar_resumo",
                                    "arguments": "{invalido",
                                },
                            }],
                        },
                    }],
                },
            )

    def test_unambiguous_reference_cases_never_reach_the_model(self):
        cases = [
            case for case in self.fixture["cases"] if case.get("route") == "deterministica"
        ]
        self.assertGreaterEqual(len(cases), 10)
        for case in cases:
            with self.subTest(case=case["id"]):
                expected = case["expected"]
                result = analyze_question(
                    case["question"],
                    self.summaries,
                    lambda _options: self.fail("A pergunta não deveria chegar ao modelo."),
                    distribution_loader=self._load_distribution,
                    record_analyzer=self._analyze_records,
                )
                self.assertTrue(result["resposta"])
                self.assertEqual(result.get("motivo"), expected.get("reason"))
                if expected["supported"]:
                    self.assertEqual(result["status"], "respondida")
                    self.assertEqual(result["resultado"], expected["result"])
                    if expected["parameters"].get("dimensao") == "mes":
                        continue
                    self.assertIn(expected["result"][0]["valor"], result["resposta"])
                    self.assertIn("causalidade", result["resposta"])
                else:
                    self.assertEqual(result["status"], expected.get("status", "recusada"))
                    self.assertEqual(result["consultas"], [])

    def test_fixed_queries_never_ignore_part_of_the_question(self):
        for question in (
            "Quais as principais causas de mortes na BR-101 em 2022?",
            "Quais as principais causas de mortes à noite?",
            "Quais as principais causas de mortes no Nordeste?",
            "Quais as principais causas de mortes em Curitiba em 2023?",
            "Quais causas tiveram mais mortes em 2017 e 2024?",
            "Quais as 3 principais causas de mortes em 2023?",
            "Qual a causa com mais mortes e qual o estado com mais acidentes?",
            "Qual causa teve mais acidentes sem chuva na BR-116 em MG em 2023?",
            "Qual causa teve mais acidentes com chuva na BR-116 em MG em janeiro de 2023?",
            "Qual causa teve mais acidentes com chuva na BR-116 em MG e em SP em 2023?",
            "Qual causa teve mais feridos com chuva na BR-116 em MG em 2023?",
        ):
            with self.subTest(question=question):
                self.assertIsNone(_resolve_common_question(question))

    def test_month_totals_come_from_the_prepared_distribution(self):
        for question, year, state, month in (
            ("Acidentes em Novembro", None, None, "11"),
            ("Quantos acidentes e mortes houve em março de 2023?", 2023, None, "03"),
            ("total de feridos em janeiro de 2022 no Rio de Janeiro", 2022, "RJ", "01"),
            ("Quantos acidentes em novembro de 2017 a 2024 em MG?", None, "MG", "11"),
            ("Mortes em dezembro no Mato Grosso do Sul", None, "MS", "12"),
        ):
            with self.subTest(question=question):
                result = analyze_question(
                    question,
                    self.summaries,
                    lambda _options: self.fail("A pergunta não deveria chegar ao modelo."),
                    distribution_loader=self._load_distribution,
                )
                row = next(
                    item for item in self._load_distribution(year, state, "mes")
                    if item["valor"] == month
                )
                self.assertEqual(result["consulta"]["filtros"]["ano"], year)
                self.assertEqual(result["consulta"]["filtros"]["uf"], state)
                for field in ("acidentes", "mortos", "feridos"):
                    self.assertIn(f"{row[field]:,}".replace(",", "."), result["resposta"])

    def test_month_questions_with_other_conditions_reach_the_model(self):
        for question in (
            "Acidentes em novembro na BR-101",
            "Acidentes em 15 de novembro de 2023",
            "Acidentes em novembro e dezembro",
            "Acidentes entre março e junho de 2023",
            "Acidentes em novembro de 2022 e 2023",
            "Acidentes em novembro em Curitiba",
            "Feridos graves em novembro",
            "Quais as principais causas em novembro?",
            "Quantos acidentes no Rio de Janeiro em 2023?",
        ):
            with self.subTest(question=question):
                self.assertIsNone(_resolve_common_question(question))

    def test_answer_is_withheld_when_the_model_drops_the_month(self):
        def ask(question, name, arguments):
            return analyze_question(
                question,
                self.summaries,
                lambda options: (
                    {"tool_calls": [{"name": name, "arguments": arguments}]}
                    if "tools" in options else {"response": "Resposta do modelo."}
                ),
                distribution_loader=self._load_distribution,
                record_analyzer=self._analyze_records,
            )

        series = ("consultar_serie", {"metrica": "acidentes"})
        for question in (
            "Acidentes em novembro na BR-101",
            "Como foram os acidentes por mês?",
            "Evolução mensal das mortes",
        ):
            with self.subTest(question=question):
                result = ask(question, *series)
                self.assertEqual(result["status"], "esclarecimento")
                self.assertIn("Não consegui aplicar", result["resposta"])
                self.assertEqual(result["consultas"], [])

        for question, name, arguments in (
            ("Como variaram os acidentes no Rio de Janeiro?", "consultar_serie", {
                "metrica": "acidentes", "uf": "RJ",
            }),
            ("Acidentes na BR-364 em novembro de 2023 no Acre", "analisar_registros", {
                "ano": 2023, "uf": "AC", "filtros": {"br": "364", "mes": "11"},
                "agrupar_por": "municipio",
            }),
            ("Compare novembro e dezembro de 2023", "consultar_distribuicao", {
                "ano": 2023, "dimensao": "mes", "metrica": "acidentes", "por_pagina": 2,
            }),
        ):
            with self.subTest(question=question):
                result = ask(question, name, arguments)
                self.assertEqual(result["status"], "respondida")
        self.assertEqual(len(result["resultado"]), 12)

    def _ask(self, question, plans, answers=("Resposta do modelo.",)):
        """Run a question with scripted plans and answers; return the result and the prompts."""
        plans, answers, prompts = list(plans), list(answers), []

        def infer(options):
            prompts.append(options["messages"])
            if "tools" in options:
                return {"tool_calls": [{"name": name, "arguments": arguments}
                                       for name, arguments in plans.pop(0)]}
            return {"response": answers.pop(0)}

        result = analyze_question(
            question,
            self.summaries,
            infer,
            distribution_loader=self._load_distribution,
            record_analyzer=self._analyze_records,
        )
        self.assertEqual((plans, answers), ([], []))
        return result, prompts

    def test_model_corrects_a_plan_that_ignored_a_filter(self):
        # The published analyst answered this one with the total of Brazil.
        weather = {"ano": 2023, "dimensao": "condicao_metereologica", "metrica": "acidentes"}
        result, prompts = self._ask(
            "Quais condicoes meteorologicas registraram mais acidentes no PR em 2023?",
            [
                [("consultar_distribuicao", weather)],
                [("consultar_distribuicao", {**weather, "uf": "PR"})],
            ],
        )
        self.assertEqual(result["status"], "respondida")
        self.assertEqual(result["consulta"]["filtros"]["uf"], "PR")
        self.assertIn("ignoraram parte da pergunta: PR", prompts[1][1]["content"])

    def test_answer_is_withheld_when_a_filter_is_ignored_twice(self):
        for question, name, arguments, ignored in (
            ("Acidentes em 2023", "consultar_resumo", {}, "2023"),
            ("Quantas mortes no Pará?", "consultar_resumo", {}, "PA"),
            ("Mortes na BR 101 em 2022", "consultar_resumo", {"ano": 2022}, "BR-101"),
            ("Mortes em SP e MG", "consultar_resumo", {"uf": "SP"}, "MG"),
            ("Causas entre 2020 e 2022", "listar_causas", {}, "2020, 2022"),
            # A ranking that does not return the state says nothing about it.
            ("Em que posição está o Acre em mortes?", "consultar_distribuicao", {
                "dimensao": "uf", "metrica": "mortes", "por_pagina": 5,
            }, "AC"),
        ):
            with self.subTest(question=question):
                result, _ = self._ask(question, [[(name, arguments)]] * 2, ())
                self.assertEqual(result["status"], "esclarecimento")
                self.assertIn(f"aplicar à consulta: {ignored}.", result["resposta"])

    def test_filters_covered_by_the_query_are_not_reported_as_ignored(self):
        for question, name, arguments in (
            ("Acidentes de 2017 a 2024", "consultar_resumo", {}),
            ("Acidentes entre 2019 e 2021", "consultar_serie", {
                "metrica": "acidentes", "ano_inicio": 2019, "ano_fim": 2021,
            }),
            ("Como comparar dados para um trabalho sobre acidentes?", "consultar_resumo", {}),
            # A city whose name contains the name of another state.
            ("Acidentes em Paraíba do Sul em 2023", "analisar_registros", {
                "ano": 2023, "uf": "RJ", "filtros": {"municipio": "Paraíba do Sul"},
                "agrupar_por": "br",
            }),
            ("Acidentes de 01/01/2023 a 05/01/2023 no Acre", "analisar_registros", {
                "uf": "AC", "data_inicio": "01/01/2023", "data_fim": "05/01/2023",
                "agrupar_por": "municipio",
            }),
        ):
            with self.subTest(question=question):
                result, _ = self._ask(question, [[(name, arguments)]])
                self.assertEqual(result["status"], "respondida")

    def test_named_states_are_compared_instead_of_ranked(self):
        # The model insisted on the ranking of Brazil, even after the feedback.
        ranking = {"ano": 2024, "dimensao": "uf", "metrica": "acidentes", "por_pagina": 1}
        for question, states in (
            ("MG, SP ou PR: quem registrou mais acidentes em 2024?", ["MG", "SP", "PR"]),
            ("São Paulo teve mais acidentes que o Pará e o AC em 2024?", ["SP", "PA", "AC"]),
            ("Acidentes no Mato Grosso do Sul, Goiás e DF em 2024", ["MS", "GO", "DF"]),
        ):
            with self.subTest(question=question):
                result, _ = self._ask(question, [[("consultar_distribuicao", ranking)]])
                self.assertEqual(result["consulta"], {
                    "operacao": "comparar_estados",
                    "filtros": {"ano": 2024, "ufs": states, "metrica": "acidentes"},
                })

    def test_slips_of_the_model_are_repaired(self):
        road = "Na BR-101 em Santa Catarina, qual tipo de acidente foi mais registrado em 2022?"
        right = {"ano": 2022, "uf": "SC", "filtros": {"br": "101"}, "agrupar_por": "tipo_acidente"}
        expected, _ = self._ask(road, [[("analisar_registros", right)]])
        for changes in (
            {"uf": "Santa Catarina"},
            {"uf": None, "filtros": {"br": "101", "uf": "SC", "municipio": None}},
            {"filtros": {}, "br": "101"},
            {"campos": ["tipo_acidente"]},
            {"filtros": {"br": "101", "mes": "12"}},
        ):
            with self.subTest(changes=changes):
                result, _ = self._ask(road, [[("analisar_registros", {**right, **changes})]])
                self.assertEqual(result["consulta"], expected["consulta"])
                self.assertEqual(result["resultado"], expected["resultado"])

        result, _ = self._ask("Quantas mortes na Bahia?", [
            [("consultar_resumo", {"ano": 2024, "uf": "BA", "metrica": "mortes"})],
        ])
        self.assertEqual(result["consulta"]["filtros"], {"ano": None, "uf": "BA"})

    def test_dates_asked_in_other_words_are_kept(self):
        for question, arguments in (
            ("Causas no natal de 2023 no AC", {"filtros": {"mes": "12"}}),
            ("Causas no AC em 12/2023", {"filtros": {"mes": "12"}}),
            ("Causas no último ano da base no AC", {}),
        ):
            with self.subTest(question=question):
                result, _ = self._ask(question, [[("analisar_registros", {
                    "ano": 2023, "uf": "AC", "agrupar_por": "causa_acidente", **arguments,
                })]])
                self.assertEqual(result["consulta"]["filtros"]["ano"], 2023)
                self.assertEqual(
                    result["consulta"]["filtros"]["filtros"], arguments.get("filtros", {})
                )

    def test_model_that_gives_up_too_early_is_asked_again(self):
        refusal = [("recusar_pergunta", {"motivo": "dados_insuficientes"})]
        plan = [("consultar_resumo", {"ano": 2022})]
        result, prompts = self._ask("Quantos acidentes em 2022?", [refusal, plan])
        self.assertEqual(result["status"], "respondida")
        self.assertIn("Só recuse se", prompts[1][1]["content"])
        result, _ = self._ask("Acidentes com unicórnios", [refusal, refusal], ())
        self.assertEqual(result["motivo"], "dados_insuficientes")
        result, _ = self._ask("Quem ganhou o jogo de ontem?", [refusal], ())
        self.assertEqual(result["motivo"], "dados_insuficientes")

    def test_ranking_returns_more_than_the_leader(self):
        result, _ = self._ask("Mais acidentes de dia ou de noite em 2024?", [[
            ("consultar_distribuicao", {
                "ano": 2024, "dimensao": "fase_dia", "metrica": "acidentes", "por_pagina": 1,
            }),
        ]])
        self.assertEqual(
            [row["valor"] for row in result["resultado"][:2]], ["Pleno dia", "Plena Noite"]
        )

    def test_invalid_arguments_are_returned_to_the_model_once(self):
        wrong, right = {"ano": 2023, "uf": "XX"}, {"ano": 2023, "uf": "BA"}
        question = "Quantos acidentes na Bahia em 2023?"
        result, prompts = self._ask(
            question, [[("consultar_resumo", wrong)], [("consultar_resumo", right)]]
        )
        self.assertEqual(result["status"], "respondida")
        self.assertIn("não serve", prompts[1][1]["content"])
        result, _ = self._ask(question, [[("consultar_resumo", wrong)]] * 2, ())
        self.assertEqual(result["motivo"], "dados_insuficientes")

    def test_invented_numbers_never_reach_the_reader(self):
        question, plan = "Quantos acidentes em 2022?", [[("consultar_resumo", {"ano": 2022})]]
        total = self.summaries["year_2022"]["stats_gerais"]["total_acidentes"]
        text = f"{total:,}".replace(",", ".")
        result, prompts = self._ask(
            question, plan, ("Foram 71.234 acidentes.", f"Foram {text} acidentes.")
        )
        self.assertEqual(result["resposta"], f"Foram {text} acidentes.")
        self.assertIn("71.234", prompts[2][0]["content"])

        result, _ = self._ask(question, plan, ("Foram 71.234.", "Foram 71.235."))
        self.assertEqual(result["status"], "respondida")
        self.assertIn(text, result["resposta"])
        self.assertNotIn("71.23", result["resposta"])

    def test_arithmetic_is_done_before_the_model_writes(self):
        # The published analyst said that deaths in Bahia rose by 70 from 2017 to 2023.
        consultations = [{
            "operacao": "consultar_serie",
            "filtros": {"uf": "BA", "metrica": "mortes"},
            "resultado": [
                {"ano": 2017, "valor": 594}, {"ano": 2018, "valor": 456},
                {"ano": 2019, "valor": 494}, {"ano": 2023, "valor": 564},
            ],
        }]
        options = build_answer_options("Como variaram as mortes na Bahia?", consultations)
        facts = json.loads(options["messages"][1]["content"])["calculos"]
        self.assertIn("mortes em BA, de 2017 para 2023: queda de 30 (5,1%), de 594 para 564", facts)
        self.assertIn(
            "mortes em BA: aumento sobre o ano anterior em 2019 e 2023; queda em 2018", facts
        )
        self.assertEqual(
            _find_unsupported_numbers("Caiu 30 (5,1%), para 564.", "", consultations), []
        )
        self.assertEqual(
            _find_unsupported_numbers("Aumento de 71, ou 40%.", "", consultations), ["71", "40"]
        )

    def test_comparisons_and_shares_are_calculated(self):
        for consultation, fact in (
            ({"operacao": "comparar_estados", "filtros": {"metrica": "mortes"}, "resultado": [
                {"uf": "PE", "valor": 278}, {"uf": "BA", "valor": 564},
            ]}, "mortes: BA teve 286 a mais que PE"),
            ({"operacao": "consultar_distribuicao", "filtros": {"metrica": "acidentes"},
              "total_registros": 1000,
              "resultado": [{"valor": "Chuva", "acidentes": 125}]},
             "Chuva: 12,5% dos 1.000 acidentes do recorte"),
        ):
            with self.subTest(fact=fact):
                options = build_answer_options("?", [consultation])
                self.assertIn(fact, json.loads(options["messages"][1]["content"])["calculos"])

    def test_wrong_detail_is_removed_and_the_answer_kept(self):
        # The published analyst gave 7.804 accidents on BR-116, which had 10.804.
        text = "A BR-116 teve mais mortes, com 741. Ela também teve 7.804 acidentes."
        result, _ = self._ask(
            "Em qual BR morreram mais pessoas em 2023?",
            [[("consultar_distribuicao", {"ano": 2023, "dimensao": "br", "metrica": "mortes"})]],
            (text, text),
        )
        self.assertEqual(result["resposta"], "A BR-116 teve mais mortes, com 741.")

    def test_number_of_one_item_is_not_given_to_another(self):
        roads = [{
            "operacao": "consultar_distribuicao",
            "filtros": {"ano": 2023, "dimensao": "br", "metrica": "mortes"},
            "resultado": [
                {"valor": "116", "acidentes": 10804, "mortes": 741},
                {"valor": "101", "acidentes": 11634, "mortes": 663},
                {"valor": "163", "acidentes": 2700, "mortes": 248},
            ],
        }]
        states = [{
            "operacao": "comparar_estados",
            "filtros": {"ano": 2023, "ufs": ["MS", "MT"], "metrica": "mortes"},
            "resultado": [{"uf": "MS", "valor": 180}, {"uf": "MT", "valor": 290}],
        }]
        for consultations, answer, expected in (
            # The published analyst wrote this one.
            (roads, "Foi a BR-101, com 741 mortes. A BR-116 registrou 663 mortes.",
             ["BR-116 com 741", "BR-101 com 663"]),
            (roads, "Lideram a BR-101 (741) e a BR-116 (663).",
             ["BR-116 com 741", "BR-101 com 663"]),
            (roads, "Foi a BR-116, com 741 mortes e 10.804 acidentes; a BR 101 teve 663.", []),
            (roads, "A BR-116 e a BR-101 tiveram 741 e 663 mortes. Ela teve 10.804 acidentes.", []),
            (roads, "A BR-116 teve 78 mortes a mais que a BR-101.", []),
            (states, "Mato Grosso do Sul teve 290 mortes.", ["MT com 290"]),
            (states, "Foram 290 mortes em Mato Grosso e 180 em MS.", []),
        ):
            with self.subTest(answer=answer):
                self.assertEqual(_find_swapped_numbers(answer, consultations), expected)

    def test_weather_is_never_said_to_cause_deaths(self):
        plan = [[("consultar_distribuicao", {
            "dimensao": "condicao_metereologica", "metrica": "mortes", "por_pagina": 1,
        })]]
        question = "Qual clima causou mais mortes?"
        causal = "O clima que mais causou mortes foi Céu Claro, com 27.068."
        neutral = "Céu Claro teve mais mortes registradas, com 27.068."
        result, prompts = self._ask(question, plan, (causal, neutral))
        self.assertEqual(result["resposta"], neutral)
        self.assertIn("afirmou que o clima causou", prompts[2][0]["content"])
        result, _ = self._ask(question, plan, (causal, causal))
        self.assertEqual(
            result["resposta"],
            "De 2017 a 2024, o maior total de mortes é o de Céu Claro (27.068). Em seguida: "
            "Nublado (7.000), Chuva (4.483), Sol (2.238) e Garoa/Chuvisco (1.279).",
        )

    def test_plain_results_describe_every_kind_of_query(self):
        for name, arguments, expected in (
            ("consultar_resumo", {"ano": 2022}, "Em 2022, a base registra 64.606 acidentes, "),
            ("analisar_registros", {"ano": 2023, "uf": "AC"}, "Em AC em 2023, a base registra 225 "),
            ("consultar_serie", {"uf": "BA", "metrica": "mortes", "ano_inicio": 2023},
             "Em BA, os totais de mortes são: 2023 (564) e 2024 (524)."),
            ("listar_causas", {"uf": "PR", "limite": 1},
             "Em PR, os totais de acidentes são: Falta de Atenção à Condução (12.875)."),
            ("consultar_distribuicao", {"ano": 2023, "dimensao": "br", "metrica": "mortes"},
             "Em 2023, o maior total de mortes é o de BR-116 (741). Em seguida: BR-101 (663)"),
        ):
            with self.subTest(name=name):
                question = f"Mostre os totais {arguments.get('ano', '')}."
                result, _ = self._ask(question, [[(name, arguments)]], ("", ""))
                self.assertTrue(result["resposta"].startswith(expected), result["resposta"])

    def test_results_are_shown_when_the_model_cannot_write_the_answer(self):
        result, _ = self._ask(
            "Compare as mortes em BA e PE em 2023.",
            [[("comparar_estados", {"ano": 2023, "ufs": ["BA", "PE"], "metrica": "mortes"})]],
            ("", ""),
        )
        self.assertEqual(
            result["resposta"], "Em 2023, os totais de mortes são: BA (564) e PE (278)."
        )

    def test_long_answers_keep_their_whole_sentences(self):
        answer, _ = self._ask(
            "Quantos acidentes em 2022?",
            [[("consultar_resumo", {"ano": 2022})]],
            ("Uma frase completa. " * 150,),
        )
        self.assertLessEqual(len(answer["resposta"]), 2000)
        self.assertTrue(answer["resposta"].endswith("completa."))

    def test_questions_the_data_cannot_answer_are_refused_before_the_model(self):
        for question, reason in (
            ("Quantos acidentes haverá amanhã?", "previsao_futura"),
            ("Quantas mortes teremos no próximo ano?", "previsao_futura"),
            ("Quais as principais causas de mortes em 2010?", "fora_do_periodo"),
            ("Compare os acidentes de 2024 e 2025.", "fora_do_periodo"),
            ("Qual a probabilidade de morrer na BR-116?", "sem_denominador_de_exposicao"),
            ("Porque morre tanta gente em Minas Gerais?", "causalidade"),
            ("Os acidentes caíram em 2020 por quê?", "causalidade"),
        ):
            with self.subTest(question=question):
                result = analyze_question(
                    question,
                    self.summaries,
                    lambda _options: self.fail("A pergunta não deveria chegar ao modelo."),
                )
                self.assertEqual(result["status"], "recusada")
                self.assertEqual(result["motivo"], reason)

    def test_supported_questions_are_not_refused_before_the_model(self):
        suggestions = re.search(
            r"ANALYST_SUGGESTION_GROUPS = \[(.*?)\n\];",
            SCRIPT_PATH.read_text(encoding="utf-8"),
            re.DOTALL,
        )[1]
        questions = re.findall(r"'([^']+)'", suggestions)
        self.assertEqual(len(questions), 15)
        for question in (
            *questions,
            "Qual será a causa mais comum em 2023?",
            "Será que MG teve mais acidentes que SP em 2022?",
            "Quais municípios tiveram mais de 2000 acidentes?",
            "Quais municípios passaram de mais de 2000 para menos de 1000 acidentes?",
            "Quantos acidentes houve em 2023? Pergunto porque é para um trabalho.",
            "Quantos acidentes houve próximos ao km 2010 da BR-116 em 2023?",
            "Qual o pior estado em número de mortes em 2023?",
        ):
            with self.subTest(question=question):
                self.assertIsNone(_resolve_common_question(question))

    def test_empty_detailed_search_is_not_reported_as_a_real_zero(self):
        plan = {"tool_calls": [{"name": "analisar_registros", "arguments": {
            "ano": 2023,
            "uf": "AC",
            "filtros": {"causa_acidente": "Excesso de velocidade"},
            "agrupar_por": "municipio",
        }}]}

        def infer(options):
            self.assertIn("tools", options)
            return plan

        result = analyze_question(
            "Quais municípios do Acre tiveram acidentes por excesso de velocidade em 2023?",
            self.summaries,
            infer,
            record_analyzer=self._analyze_records,
        )
        self.assertEqual(result["consultas"][0]["total_registros"], 0)
        self.assertIn("registrado de outra forma", result["resposta"])

    def test_refusal_tool_never_returns_model_generated_text(self):
        result = analyze_question(
            "Quantos acidentes teremos daqui a dez anos?",
            self.summaries,
            lambda _options: {
                "choices": [{
                    "message": {
                        "tool_calls": [{
                            "function": {
                                "name": "recusar_pergunta",
                                "arguments": '{"motivo":"previsao_futura"}',
                            },
                        }],
                    },
                }],
            },
        )

        self.assertEqual(result["status"], "recusada")
        self.assertEqual(
            result["resposta"],
            "O painel contém registros históricos e não permite prever acidentes futuros.",
        )

    def test_weather_distribution_answer_is_historical_and_uses_prepared_values(self):
        response = {
            "choices": [{
                "message": {
                    "tool_calls": [{
                        "function": {
                            "name": "consultar_distribuicao",
                            "arguments": json.dumps({
                                "ano": 2023,
                                "dimensao": "condicao_metereologica",
                                "metrica": "acidentes",
                            }),
                        },
                    }],
                },
            }],
        }
        distributions = [
            {
                "valor": "Chuva",
                "acidentes": 12,
                "mortos": 2,
                "feridos": 5,
                "feridos_leves": 4,
                "feridos_graves": 1,
                "pessoas": 18,
                "ilesos": 3,
                "ignorados": 0,
                "veiculos": 14,
            },
        ]

        def infer(options):
            if "tools" in options:
                return response
            context = json.loads(options["messages"][1]["content"])
            weather_result = context["consultas"][0]["resultado"][0]
            self.assertEqual(weather_result["acidentes"], 12)
            self.assertEqual(weather_result["mortes"], 2)
            return {
                "choices": [{
                    "message": {
                        "content": (
                            "A condição mais frequente foi chuva, mas isso não demonstra "
                            "causalidade."
                        ),
                    },
                }],
            }

        result = analyze_question(
            "Quais condições meteorológicas aparecem mais em 2023?",
            self.summaries,
            infer,
            distribution_loader=lambda year, state, dimension: (
                distributions
                if (year, state, dimension) == (2023, None, "condicao_metereologica")
                else []
            ),
        )

        self.assertEqual(result["resultado"][0]["valor"], "Chuva")
        self.assertEqual(
            result["consultas"][0]["resultado"][0]["acidentes"],
            12,
        )
        self.assertIn("não demonstra causalidade", result["resposta"])

    @staticmethod
    def _analyze_records(query):
        def load(path):
            return json.loads((RECORDS_DIR / path).read_text(encoding="utf-8"))

        return analyze_records(load("manifest.json"), query, load)

    @staticmethod
    def _load_distribution(year, state, dimension):
        parts = []
        if year is not None:
            parts.append(f"year_{year}")
        if state is not None:
            parts.append(f"uf_{state}")
        key = "_".join(parts) or "all"
        analytics = json.loads((ANALYTICS_DIR / f"{key}.json").read_text(encoding="utf-8"))
        return analytics["dimensoes"][dimension]

    def test_refusal_tool_rejects_model_generated_fields(self):
        with self.assertRaises(AnalystAIError):
            analyze_question(
                "Quantos acidentes teremos daqui a dez anos?",
                self.summaries,
                lambda _options: {
                    "choices": [{
                        "message": {
                            "tool_calls": [{
                                "function": {
                                    "name": "recusar_pergunta",
                                    "arguments": (
                                        '{"motivo":"previsao_futura",'
                                        '"texto":"resposta inventada"}'
                                    ),
                                },
                            }],
                        },
                    }],
                },
            )


if __name__ == "__main__":
    unittest.main()
