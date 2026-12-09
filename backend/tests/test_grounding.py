from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.errors import ApiError
from app.model_tools.contracts import FindingDraft, FindingReference
from app.model_tools.disclosure import SALES_FIXTURE, AggregateDisclosure
from app.model_tools.grounding import eligible, ground
from app.model_tools.tools import QueryHandle, SavedResult
from app.query_worker import SelectResult

SALES = AggregateDisclosure(frozenset({"region", "quantity", "unit_price"}), SALES_FIXTURE)


def result(
    sql: str, columns: list[str], rows: list[list[str | int | None]], *, truncated: bool = False
) -> SavedResult:
    return SavedResult(
        sql=sql,
        handle=QueryHandle(
            result_id=uuid4(),
            dataset_version=uuid4(),
            column_count=len(columns),
            returned_rows=len(rows),
            truncated=truncated,
        ),
        result=SelectResult(schema_version=1, columns=columns, rows=rows, truncated=truncated),
    )


def test_findings_preserve_money_precision_and_group_provenance() -> None:
    saved = result(
        "SELECT region, SUM(TRY_CAST(quantity AS BIGINT) * "
        "TRY_CAST(unit_price AS DECIMAL(18,2))) AS revenue FROM data "
        "WHERE region = 'East' GROUP BY region LIMIT 1",
        ["region", "revenue"],
        [["East", "12000000000000001.90"]],
    )
    evidence = eligible(saved, SALES)
    assert evidence is not None
    ref = FindingReference(result_id=saved.handle.result_id, row=0, column=1)
    report = ground(
        FindingDraft(references=(ref,)),
        {ref.result_id: evidence},
        source_sha256=SALES_FIXTURE,
        truncated_results=True,
    )
    finding = report.findings[0]
    assert finding.value == "12000000000000001.90"
    assert finding.unit == "USD" and finding.filtered
    assert finding.dataset_version == saved.handle.dataset_version
    assert [label.label for label in finding.groups] == ["East"]
    assert finding.limitations == ("query_limit",)
    assert report.limitations == ("non_causal", "results_omitted")
    assert "12000000000000001.90 USD" in report.render()


@pytest.mark.parametrize("row,column", [(1, 1), (0, 2), (0, 0), (None, None), (None, 1)])
def test_only_existing_aggregate_cells_can_be_reported(row: int | None, column: int | None) -> None:
    saved = result(
        "SELECT region, COUNT(*) FROM data GROUP BY region", ["region", "count"], [["East", 2]]
    )
    evidence = eligible(saved, SALES)
    assert evidence is not None
    ref = FindingReference(result_id=saved.handle.result_id, row=row, column=column)
    with pytest.raises(ApiError) as denied:
        ground(
            FindingDraft(references=(ref,)),
            {ref.result_id: evidence},
            source_sha256=SALES_FIXTURE,
            truncated_results=False,
        )
    assert denied.value.code == "invalid_evidence"


def test_truncated_and_private_label_rows_are_not_eligible() -> None:
    assert (
        eligible(result("SELECT COUNT(*) FROM data", ["count"], [[2]], truncated=True), SALES)
        is None
    )
    private = AggregateDisclosure(SALES.columns, "private")
    assert (
        eligible(
            result(
                "SELECT region, COUNT(*) FROM data GROUP BY region",
                ["region", "count"],
                [["private region", 2]],
            ),
            private,
        )
        is None
    )


def test_null_aggregate_is_not_rendered_as_zero() -> None:
    saved = result("SELECT SUM(TRY_CAST(quantity AS BIGINT)) FROM data", ["sum"], [[None]])
    evidence = eligible(saved, SALES)
    assert evidence is not None
    ref = FindingReference(result_id=saved.handle.result_id, row=0, column=0)
    report = ground(
        FindingDraft(references=(ref,)),
        {ref.result_id: evidence},
        source_sha256=SALES_FIXTURE,
        truncated_results=False,
    )
    assert report.findings[0].value is None and "null_value" in report.findings[0].limitations
    assert "did not return a numeric value" in report.render()


def test_finding_arguments_cannot_supply_an_invented_value() -> None:
    with pytest.raises(ValidationError):
        FindingDraft.model_validate_json(
            f'{{"references":[{{"result_id":"{uuid4()}","row":0,"column":0,"value":99}}]}}'
        )
