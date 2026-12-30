import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from d1_record_queries import analyze_d1_records, has_swapped_dates, uses_dates
from data_schema import RECORD_COLUMNS
from record_queries import RecordValidationError
from build_d1_seed import SeedWriter, _row_values, export_seed


def _record(**overrides):
    values = {column: None for column in RECORD_COLUMNS}
    values.update({
        "id": "1",
        "data_inversa": "01/01/2023",
        "dia_semana": "domingo",
        "horario": "14:55:00",
        "uf": "MG",
        "br": "116",
        "km": 12.5,
        "municipio": "BELO HORIZONTE",
        "causa_acidente": "Acúmulo d'água",
        "tipo_acidente": "Colisão",
        "classificacao_acidente": "Com Vítimas Feridas",
        "fase_dia": "Pleno dia",
        "sentido_via": "Crescente",
        "condicao_metereologica": "Chuva",
        "tipo_pista": "Simples",
        "tracado_via": "Reta",
        "uso_solo": "Urbano",
        "pessoas": 3,
        "mortos": 1,
        "feridos_leves": 1,
        "feridos_graves": 0,
        "ilesos": 1,
        "ignorados": 0,
        "feridos": 1,
        "veiculos": 2,
        "regional": "SPRF-MG",
        "delegacia": "DEL01-MG",
        "uop": "UOP01-DEL01-MG",
    })
    values.update(overrides)
    return [values[column] for column in RECORD_COLUMNS]


class D1RecordQueryTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.records_dir = Path(self.temporary_directory.name) / "records"
        self.records_dir.mkdir()
        (self.records_dir / "year_2023" / "uf_MG").mkdir(parents=True)
        (self.records_dir / "year_2023" / "uf_SP").mkdir(parents=True)
        mg_records = [
            _record(),
            _record(
                id="2",
                data_inversa="1/2/23",
                horario="08:10:00",
                br="101",
                km=21.0,
                causa_acidente="Velocidade incompatível",
                condicao_metereologica="Céu claro",
                mortos=0,
                feridos=2,
            ),
        ]
        sp_records = [
            _record(
                id="3",
                data_inversa="03/01/2023",
                uf="SP",
                br="116",
                causa_acidente="Velocidade incompatível",
            ),
        ]
        (self.records_dir / "year_2023" / "uf_MG" / "part_0000.json").write_text(
            json.dumps({"rows": mg_records}, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.records_dir / "year_2023" / "uf_SP" / "part_0000.json").write_text(
            json.dumps({"rows": sp_records}, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.records_dir / "manifest.json").write_text(
            json.dumps({
                "colunas": list(RECORD_COLUMNS),
                "total_registros": 3,
                "particoes": [{
                    "ano": 2023,
                    "uf": "MG",
                    "quantidade": 2,
                    "blocos": 1,
                    "caminho": "year_2023/uf_MG",
                }, {
                    "ano": 2023,
                    "uf": "SP",
                    "quantidade": 1,
                    "blocos": 1,
                    "caminho": "year_2023/uf_SP",
                }],
            }),
            encoding="utf-8",
        )
        self.seed_dir = Path(self.temporary_directory.name) / "seed"
        self.seed_manifest = export_seed(
            self.records_dir,
            self.seed_dir,
            rows_per_file=2,
        )
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.addCleanup(self.connection.close)
        self.connection.executescript(
            (ROOT / "migrations" / "0001_create_records.sql").read_text(
                encoding="utf-8"
            )
        )
        self.connection.executescript(
            (ROOT / "migrations" / "0002_create_record_indexes.sql").read_text(
                encoding="utf-8"
            )
        )
        for seed_file in sorted(self.seed_dir.glob("records-*.sql")):
            self.connection.executescript(seed_file.read_text(encoding="utf-8"))
        self.assertEqual(len(self.seed_manifest["arquivos"]), 2)

    def _execute(self, sql, parameters):
        return [
            dict(row)
            for row in self.connection.execute(sql, parameters).fetchall()
        ]

    def test_dates_of_the_first_load_are_corrected_in_the_query(self):
        for identifier, weekday in (("2", "segunda-feira"), ("3", "quarta-feira")):
            self.connection.execute(
                "UPDATE records SET dia_semana = ? WHERE id = ?", (weekday, identifier)
            )
        base = {"operacao": "analisar_registros"}
        queries = [
            {**base, "ano": 2023, "filtros": {"mes": "3"}},
            {**base, "ano": 2023, "agrupar_por": "mes"},
            {**base, "ano": 2023, "agrupar_por": "data_inversa"},
            {**base, "uf": "SP", "filtros": {"data_inversa": "01/03/2023"}},
            {**base, "uf": "MG", "data_inicio": "02/01/2023", "data_fim": "31/01/2023"},
        ]
        expected = [analyze_d1_records(query, self._execute) for query in queries]
        self.assertEqual([item["total_registros"] for item in expected], [1, 3, 3, 1, 1])
        self.assertFalse(has_swapped_dates(self._execute))

        # The first load stored the month as the day whenever the day was 12 or less.
        self.connection.execute("""
            UPDATE records SET
                mes = substr(data_iso, 9, 2),
                data_inversa = substr(data_iso, 6, 2) || '/' || substr(data_iso, 9, 2)
                    || '/' || substr(data_iso, 1, 4),
                data_iso = substr(data_iso, 1, 5) || substr(data_iso, 9, 2)
                    || '-' || substr(data_iso, 6, 2)
        """)
        self.assertTrue(has_swapped_dates(self._execute))
        for query, result in zip(queries, expected):
            with self.subTest(query=query):
                self.assertTrue(uses_dates(query))
                self.assertNotEqual(analyze_d1_records(query, self._execute), result)
                self.assertEqual(analyze_d1_records(query, self._execute, True), result)
        self.assertFalse(uses_dates({**base, "ano": 2023, "agrupar_por": "uf"}))

    def test_group_query_preserves_scope_filters_and_metrics(self):
        result = analyze_d1_records(
            {
                "ano": 2023,
                "uf": "mg",
                "filtros": {
                    "br": "BR-116",
                    "condicao_metereologica": "chuva",
                },
                "agrupar_por": "causa_acidente",
                "metrica": "acidentes",
                "limite": 5,
            },
            self._execute,
        )

        self.assertEqual(result["total_registros"], 1)
        self.assertEqual(result["total_categorias"], 1)
        self.assertEqual(result["resultado"][0]["valor"], "Acúmulo d'água")
        self.assertEqual(result["resultado"][0]["mortes"], 1)
        self.assertEqual(result["resultado"][0]["pessoas"], 3)

    def test_seed_and_queries_read_source_dates_with_the_month_first(self):
        values = _row_values(_record(id="4", data_inversa="03/08/2023"), 4)
        placeholders = ", ".join("?" for _ in values)
        self.connection.execute(f"INSERT INTO records VALUES ({placeholders})", values)

        def dates(**query):
            result = analyze_d1_records(
                {"ano": 2023, "campos": ["id", "data_inversa", "mes"], **query},
                self._execute,
            )
            return [tuple(row.values()) for row in result["resultado"]["registros"]]

        expected = [("4", "08/03/2023", "03")]
        self.assertEqual(dates(filtros={"data_inversa": "08/03/2023"}), expected)
        self.assertEqual(dates(data_inicio="08/03/2023", data_fim="08/03/2023"), expected)
        self.assertEqual(dates(filtros={"data_inversa": "03/08/2023"}), [])

    def test_sample_query_uses_date_ranges_and_returns_derived_fields(self):
        stored_date = self.connection.execute(
            "SELECT data_inversa, data_iso FROM records WHERE id = '2'"
        ).fetchone()
        self.assertEqual(tuple(stored_date), ("02/01/2023", "2023-01-02"))

        result = analyze_d1_records(
            {
                "data_inicio": "01/01/2023",
                "data_fim": "01/01/2023",
                "km_min": 12,
                "km_max": 13,
                "filtros": {"mes": "01", "hora": "14:00"},
                "campos": ["id", "data_inversa", "ano", "mes", "hora", "km"],
            },
            self._execute,
        )

        self.assertEqual(result["total_registros"], 1)
        self.assertEqual(result["resultado"]["totais"]["mortes"], 1)
        self.assertEqual(result["resultado"]["registros"], [{
            "id": "1",
            "data_inversa": "01/01/2023",
            "ano": "2023",
            "mes": "01",
            "hora": "14:00",
            "km": 12.5,
        }])

    def test_rejects_unscoped_or_unsupported_queries_before_sql_execution(self):
        def unexpected_execution(_sql, _parameters):
            self.fail("A consulta inválida não deve chegar ao banco.")

        for payload in (
            {"filtros": {"br": "116"}},
            {"ano": 2023, "filtros": {"unsupported": "value"}},
        ):
            with self.subTest(payload=payload), self.assertRaises(RecordValidationError):
                analyze_d1_records(payload, unexpected_execution)

    def test_seed_export_rejects_a_single_row_above_the_sql_statement_limit(self):
        oversized_record = _record(
            id="oversized",
            causa_acidente="x" * 90_000,
        )
        oversized_dir = self.seed_dir / "oversized"
        oversized_dir.mkdir()
        writer = SeedWriter(oversized_dir, rows_per_file=50_000)

        with self.assertRaisesRegex(ValueError, "excede o limite seguro"):
            writer.add(
                _row_values(oversized_record, 1),
                1,
            )
        self.assertEqual(list(oversized_dir.iterdir()), [])

    def test_replace_seed_emits_an_explicit_reset_before_imports(self):
        replacement_dir = Path(self.temporary_directory.name) / "replacement"
        metadata = export_seed(
            self.records_dir,
            replacement_dir,
            rows_per_file=2,
            replace_existing=True,
        )
        self.connection.execute("INSERT INTO records (id) VALUES ('stale-record')")
        self.connection.executescript(
            (replacement_dir / metadata["reset_sql"]).read_text(encoding="utf-8")
        )
        self.assertEqual(
            self.connection.execute("SELECT COUNT(*) FROM records").fetchone()[0],
            0,
        )

        for filename in metadata["ordem_de_carga"][1:]:
            self.connection.executescript(
                (replacement_dir / filename).read_text(encoding="utf-8")
            )

        identifiers = {
            row[0] for row in self.connection.execute("SELECT id FROM records")
        }
        self.assertEqual(identifiers, {"1", "2", "3"})
        self.assertEqual(metadata["ordem_de_carga"][0], "reset.sql")
        self.assertEqual(metadata["total_registros"], len(identifiers))


if __name__ == "__main__":
    unittest.main()
