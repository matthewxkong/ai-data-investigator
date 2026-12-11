from typing import Literal

ColumnKind = Literal["number", "decimal", "date", "text", "other"]

NUMERIC_TYPES = frozenset(
    (
        "TINYINT",
        "SMALLINT",
        "INTEGER",
        "BIGINT",
        "HUGEINT",
        "UTINYINT",
        "USMALLINT",
        "UINTEGER",
        "UBIGINT",
        "UHUGEINT",
        "FLOAT",
        "DOUBLE",
    )
)


def column_kind(sql_type: str) -> ColumnKind:
    if sql_type in NUMERIC_TYPES:
        return "number"
    if sql_type.startswith("DECIMAL("):
        return "decimal"
    if sql_type == "DATE":
        return "date"
    if sql_type == "VARCHAR":
        return "text"
    return "other"
