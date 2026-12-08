from uuid import uuid4

import pytest

from app.model_tools.disclosure import FIXTURE_METRICS, AggregateDisclosure
from app.model_tools.tools import QueryHandle, SavedResult
from app.query_worker import SelectResult


def saved(
    sql: str, columns: list[str], rows: list[list[str | int]], *, truncated: bool = False
) -> SavedResult:
    return SavedResult(
        sql=sql,
        result=SelectResult(schema_version=1, columns=columns, rows=rows, truncated=truncated),
        handle=QueryHandle(
            result_id=uuid4(),
            dataset_version=uuid4(),
            column_count=len(columns),
            returned_rows=len(rows),
            truncated=truncated,
        ),
    )


def test_only_public_fixture_groups_reveal_labels() -> None:
    columns = frozenset({"region"})
    result = saved(
        "SELECT region, COUNT(*) AS orders FROM data GROUP BY region",
        ["region", "orders"],
        [["Private region", 2]],
    )
    assert AggregateDisclosure(columns, "private").summarize(result) is None
    public = AggregateDisclosure(columns, next(iter(FIXTURE_METRICS))).summarize(result)
    assert public is not None and public.rows == [["Private region", 2]]


@pytest.mark.parametrize("sql", ["SELECT region FROM data", "SELECT MIN(region) FROM data"])
def test_row_values_and_private_extrema_are_never_sent(sql: str) -> None:
    result = saved(sql, ["region"], [["Private region"]])
    assert AggregateDisclosure(frozenset({"region"}), "private").summarize(result) is None


def test_truncated_aggregate_is_not_used_as_evidence() -> None:
    result = saved("SELECT COUNT(*) FROM data", ["count"], [[1]], truncated=True)
    assert AggregateDisclosure(frozenset({"region"}), "private").summarize(result) is None
