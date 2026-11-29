"""Export prepared PRF record assets as resumable SQL batches for Cloudflare D1."""

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from d1_schema import D1_RECORD_COLUMNS, NORMALIZED_FIELDS
from data_schema import RECORD_COLUMNS, RECORD_FLOAT_FIELDS, RECORD_INTEGER_FIELDS
from record_queries import _normalize_filter, _parse_date

MAX_STATEMENT_BYTES = 90_000
MAX_ROWS_PER_STATEMENT = 100
DEFAULT_ROWS_PER_FILE = 50_000


def _literal(value):
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        raise ValueError("Booleanos não são valores válidos nos registros.")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("Valores numéricos não finitos não podem ser exportados.")
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    raise ValueError(f"Tipo de valor não suportado na exportação: {type(value).__name__}.")


def _derived_values(record):
    date_text = record.get("data_inversa")
    parsed_date = _parse_date(date_text) if isinstance(date_text, str) else None
    if parsed_date is not None and parsed_date.year not in range(2017, 2025):
        parsed_date = None
    if parsed_date is not None:
        record["data_inversa"] = parsed_date.strftime("%d/%m/%Y")

    hour_text = record.get("horario")
    hour = None
    if isinstance(hour_text, str) and len(hour_text) >= 2 and hour_text[:2].isdigit():
        candidate = int(hour_text[:2])
        if 0 <= candidate <= 23:
            hour = f"{candidate:02d}:00"

    values = [
        parsed_date.year if parsed_date is not None else None,
        f"{parsed_date.month:02d}" if parsed_date is not None else None,
        hour,
        parsed_date.strftime("%Y-%m-%d") if parsed_date is not None else None,
    ]
    for field in NORMALIZED_FIELDS:
        value = record.get(field)
        values.append(
            _normalize_filter(field, value)
            if isinstance(value, str)
            else None
        )
    return values


def _row_values(row, row_number):
    if not isinstance(row, list) or len(row) != len(RECORD_COLUMNS):
        raise ValueError(f"Linha {row_number} tem uma quantidade inválida de campos.")
    record = dict(zip(RECORD_COLUMNS, row, strict=True))
    if not isinstance(record["id"], str) or not record["id"].strip():
        raise ValueError(f"Linha {row_number} não tem um identificador válido.")
    for field in RECORD_COLUMNS:
        value = record[field]
        if value is None:
            continue
        if field in RECORD_INTEGER_FIELDS:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"Valor inválido em '{field}' na linha {row_number}.")
        elif field in RECORD_FLOAT_FIELDS:
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError(f"Valor inválido em '{field}' na linha {row_number}.")
        elif not isinstance(value, str):
            raise ValueError(f"Valor inválido em '{field}' na linha {row_number}.")
    derived_values = _derived_values(record)
    return [record[field] for field in RECORD_COLUMNS] + derived_values


class SeedWriter:
    def __init__(self, output_dir, rows_per_file):
        self.output_dir = output_dir
        self.rows_per_file = rows_per_file
        self.file_number = 0
        self.file_rows = 0
        self.file_handle = None
        self.statement_rows = []
        self.statement_bytes = 0
        self.total_rows = 0
        self.files = []
        self.ids = set()

    def add(self, values, row_number):
        record_id = values[0]
        if record_id in self.ids:
            raise ValueError(f"Identificador duplicado na linha {row_number}: {record_id}.")
        self.ids.add(record_id)
        value_sql = "(" + ", ".join(_literal(value) for value in values) + ")"
        row_bytes = len(value_sql.encode("utf-8"))
        prefix_bytes = self._statement_prefix_bytes()

        if self.file_rows >= self.rows_per_file:
            self._flush_statement()
            self._close_file()
        if self.statement_rows and (
            len(self.statement_rows) >= MAX_ROWS_PER_STATEMENT
            or self.statement_bytes + row_bytes + 2 > MAX_STATEMENT_BYTES
        ):
            self._flush_statement()
        if prefix_bytes + row_bytes + 2 > MAX_STATEMENT_BYTES:
            raise ValueError(
                f"A linha {row_number} excede o limite seguro de tamanho por comando SQL."
            )

        self.statement_rows.append(value_sql)
        self.statement_bytes += row_bytes + 2
        self.file_rows += 1
        self.total_rows += 1

    def finish(self):
        self._flush_statement()
        self._close_file()
        return self.files

    def _statement_prefix_bytes(self):
        return len(
            (
                "INSERT OR IGNORE INTO records ("
                + ", ".join(D1_RECORD_COLUMNS)
                + ") VALUES\n"
            ).encode("utf-8")
        )

    def _flush_statement(self):
        if not self.statement_rows:
            return
        if self.file_handle is None:
            self._open_file()
        prefix = (
            "INSERT OR IGNORE INTO records ("
            + ", ".join(D1_RECORD_COLUMNS)
            + ") VALUES\n"
        )
        statement = prefix + ",\n".join(self.statement_rows) + ";\n"
        if len(statement.encode("utf-8")) > MAX_STATEMENT_BYTES:
            raise ValueError("Comando SQL acima do limite seguro configurado.")
        self.file_handle.write(statement)
        self.statement_rows = []
        self.statement_bytes = 0

    def _open_file(self):
        self.file_number += 1
        path = self.output_dir / f"records-{self.file_number:04d}.sql"
        self.file_handle = path.open("w", encoding="utf-8", newline="\n")
        self.files.append({"path": path.name, "records": 0, "bytes": 0})

    def _close_file(self):
        if self.file_handle is None:
            return
        self.file_handle.close()
        entry = self.files[-1]
        path = self.output_dir / entry["path"]
        entry["records"] = self.file_rows
        entry["bytes"] = path.stat().st_size
        self.file_handle = None
        self.file_rows = 0


def export_seed(
    records_dir,
    output_dir,
    rows_per_file=DEFAULT_ROWS_PER_FILE,
    replace_existing=False,
):
    if isinstance(rows_per_file, bool) or not isinstance(rows_per_file, int) or rows_per_file < 1:
        raise ValueError("'rows-per-file' deve ser um inteiro positivo.")
    manifest_path = records_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("Manifesto de registros inválido.")
    if manifest.get("colunas") != list(RECORD_COLUMNS):
        raise ValueError("O manifesto não corresponde ao esquema atual de registros.")
    partitions = manifest.get("particoes")
    expected_total = manifest.get("total_registros")
    if (
        not isinstance(partitions, list)
        or isinstance(expected_total, bool)
        or not isinstance(expected_total, int)
        or expected_total < 0
    ):
        raise ValueError("Manifesto de registros inválido.")
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise FileExistsError(
            f"A pasta de saída não está vazia: {output_dir}. Use outra pasta de saída."
        )

    writer = SeedWriter(output_dir, rows_per_file)
    row_number = 0
    for partition in partitions:
        if not isinstance(partition, dict):
            raise ValueError("Metadados de partição inválidos no manifesto.")
        relative = partition.get("caminho")
        chunks = partition.get("blocos")
        expected_partition_rows = partition.get("quantidade")
        if (
            not isinstance(relative, str)
            or isinstance(chunks, bool)
            or not isinstance(chunks, int)
            or chunks < 1
            or isinstance(expected_partition_rows, bool)
            or not isinstance(expected_partition_rows, int)
            or expected_partition_rows < 1
        ):
            raise ValueError("Metadados de partição inválidos no manifesto.")
        if Path(relative).is_absolute() or ".." in Path(relative).parts:
            raise ValueError("Caminho de partição inválido no manifesto.")
        partition_start = row_number
        for chunk_number in range(chunks):
            chunk_path = (
                records_dir / relative / f"part_{chunk_number:04d}.json"
            )
            chunk = json.loads(chunk_path.read_text(encoding="utf-8"))
            rows = chunk.get("rows") if isinstance(chunk, dict) else None
            if not isinstance(rows, list):
                raise ValueError(f"Bloco de registros inválido: {chunk_path}.")
            for row in rows:
                row_number += 1
                writer.add(_row_values(row, row_number), row_number)
        if row_number - partition_start != expected_partition_rows:
            raise ValueError(f"A quantidade da partição está inconsistente: {relative}.")

    files = writer.finish()
    if row_number != expected_total:
        raise ValueError(
            f"O manifesto declara {expected_total} linhas, mas foram lidas {row_number}."
        )
    if replace_existing:
        (output_dir / "reset.sql").write_text(
            "DELETE FROM records;\n",
            encoding="utf-8",
        )
    metadata = {
        "total_registros": row_number,
        "arquivos": files,
        "observacao": "INSERT OR IGNORE permite retomar a carga sem duplicar IDs.",
    }
    if replace_existing:
        metadata["reset_sql"] = "reset.sql"
        metadata["ordem_de_carga"] = ["reset.sql"] + [
            item["path"] for item in files
        ]
    (output_dir / "manifest.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--records-dir",
        type=Path,
        default=ROOT / "public" / "data" / "records",
        help="Pasta com manifest.json e partições JSON preparadas.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "build" / "d1-seed",
        help="Pasta vazia para os arquivos SQL gerados.",
    )
    parser.add_argument(
        "--rows-per-file",
        type=int,
        default=DEFAULT_ROWS_PER_FILE,
        help="Quantidade máxima de linhas por arquivo SQL.",
    )
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help=(
            "Gera reset.sql para limpar registros antigos antes de importar "
            "a nova versão do conjunto."
        ),
    )
    args = parser.parse_args()
    result = export_seed(
        args.records_dir.resolve(),
        args.output_dir.resolve(),
        args.rows_per_file,
        replace_existing=args.replace_existing,
    )
    print(
        f"Exportados {result['total_registros']:,} registros em "
        f"{len(result['arquivos'])} arquivos SQL em {args.output_dir}."
    )


if __name__ == "__main__":
    main()
