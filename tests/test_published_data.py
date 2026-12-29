import json
import unittest
from collections import Counter, defaultdict
from pathlib import Path

from src.data_schema import parse_source_date

DATA = Path(__file__).resolve().parents[1] / "public" / "data"


def load(path):
    return json.loads((DATA / path).read_text(encoding="utf-8"))


def place(row):
    return row["municipio"], row["horario"], row["causa_acidente"], int(row["mortos"])


class PublishedDataTests(unittest.TestCase):
    """Acre is small enough to compare the prepared files with every one of its records."""

    @classmethod
    def setUpClass(cls):
        manifest = load("records/manifest.json")
        cls.records = []
        for partition in manifest["particoes"]:
            if partition["uf"] == "AC":
                for block in range(partition["blocos"]):
                    rows = load(f"records/{partition['caminho']}/part_{block:04d}.json")["rows"]
                    cls.records += [dict(zip(manifest["colunas"], row)) for row in rows]
        for record in cls.records:
            record["date"] = parse_source_date(record["data_inversa"])

    def test_monthly_totals_follow_the_dates_of_the_records(self):
        accidents, deaths = Counter(), Counter()
        for record in self.records:
            month = f"{record['date'].month:02d}"
            accidents[month] += 1
            deaths[month] += int(record["mortos"])
        published = load("analytics/uf_AC.json")["dimensoes"]["mes"]
        self.assertEqual({row["valor"]: row["acidentes"] for row in published}, accidents)
        self.assertEqual({row["valor"]: row["mortos"] for row in published}, deaths)

    def test_map_and_table_dates_are_the_dates_of_the_records(self):
        dates = defaultdict(set)
        for record in self.records:
            dates[place(record)].add(record["date"])
        for path, field, date_format in (
            ("maps/uf_AC.json", "data", "%Y-%m-%d"),
            ("tables/uf_AC.json", "data_inversa", "%d/%m/%Y"),
        ):
            with self.subTest(file=path):
                wrong = [
                    row for row in load(path)
                    if row[field] not in {
                        date.strftime(date_format) for date in dates[place(row)]
                    }
                ]
                self.assertEqual(wrong, [])

    def test_road_points_keep_the_date_and_the_kilometer_of_the_records(self):
        expected = Counter(
            (record["date"].strftime("%Y-%m-%d"), record["horario"], record["km"])
            for record in self.records
            if record["br"] == "317"
        )
        published = Counter(
            (row[4], row[5], row[10])
            for row in load("roads/accidents/br_317.json")
            if row[2] == "AC"
        )
        self.assertEqual(published, expected)


if __name__ == "__main__":
    unittest.main()
