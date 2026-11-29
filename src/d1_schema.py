"""SQLite/D1 schema shared by the seed builder and query layer."""

from data_schema import RECORD_COLUMNS, RECORD_FLOAT_FIELDS, RECORD_INTEGER_FIELDS

DERIVED_COLUMNS = ("ano", "mes", "hora", "data_iso")
NORMALIZED_FIELDS = tuple(
    field for field in RECORD_COLUMNS
    if field not in RECORD_INTEGER_FIELDS | RECORD_FLOAT_FIELDS
)
NORMALIZED_COLUMNS = tuple(f"{field}_norm" for field in NORMALIZED_FIELDS)
D1_RECORD_COLUMNS = RECORD_COLUMNS + DERIVED_COLUMNS + NORMALIZED_COLUMNS
