import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import cast
from uuid import UUID, uuid4

import duckdb
import pytest
from fastapi.testclient import TestClient

from app.chart_demo import QUERIES, SALES, saved_result
from app.charts import Bar, Line, Scatter, Table, select_chart
from app.config import Settings
from app.main import create_app
from app.model_tools.contracts import ModelAnswer
from app.model_tools.events import Finished, ToolSucceeded
from app.model_tools.grounding import Finding, GroundedReport
from app.query_worker import SelectResult
from app.services import Services
from app.sessions import SESSION_COOKIE
from worker import query
from worker.result_types import ColumnKind

DOCKER_ENABLED = os.environ.get("ADI_TEST_QUERY_WORKER") == "1"


def test_fixture_results_drive_all_chart_types_and_owner_only_api(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings)
    services = cast(Services, app.state.services)
    if not DOCKER_ENABLED:

        @contextmanager
        def fixture_connection() -> Iterator[duckdb.DuckDBPyConnection]:
            with duckdb.connect() as database:
                database.execute(
                    "CREATE TABLE data AS SELECT * FROM read_csv(?, all_varchar = true)",
                    [str(SALES)],
                )
                yield database

        monkeypatch.setattr(query, "connect", fixture_connection)
    with TestClient(app) as owner, TestClient(app) as visitor:
        upload = owner.post(
            "/api/datasets", content=SALES.read_bytes(), headers={"Content-Type": "text/csv"}
        )
        assert upload.status_code == 201
        dataset = UUID(upload.json()["id"])
        version = UUID(upload.json()["version"])
        assert (
            visitor.post(
                "/api/datasets", content=b"name\nother\n", headers={"Content-Type": "text/csv"}
            ).status_code
            == 201
        )
        grant = services.sessions.resolve(owner.cookies.get(SESSION_COOKIE))
        assert grant is not None
        run = services.investigations.create(
            session_id=grant.owner_id, dataset_id=dataset, question="Chart the sales evidence."
        )
        services.events.start(run.id, session_id=grant.owner_id)
        saved = {}
        for kind, (sql, units) in QUERIES.items():
            if DOCKER_ENABLED:
                result = services.query_worker.select(dataset, session_id=grant.owner_id, sql=sql)
            else:
                result = SelectResult.model_validate_json(query.select_rows(sql))
            evidence = saved_result(sql, version, result)
            services.events.append(
                run.id,
                ToolSucceeded(output=evidence.handle, local_result=evidence),
                session_id=grant.owner_id,
            )
            saved[kind] = evidence
            output = select_chart(evidence, units)
            assert output.kind == kind
            if isinstance(output, Bar):
                assert output.zero_baseline and output.y.unit == "USD"
                assert [point.x for point in output.points] == [row[0] for row in result.rows]
            elif isinstance(output, Line):
                assert [point.x for point in output.points] == sorted(row[0] for row in result.rows)
                assert output.points[0].source_row == len(result.rows) - 1
                assert output.source.requested_limit == 10
            elif isinstance(output, Scatter):
                assert [point.x for point in output.points] == [row[0] for row in result.rows]
                assert output.points[0].y == 229.0
        bar = saved["bar"]
        services.events.append(
            run.id,
            Finished(
                outcome=ModelAnswer(text="See the chart."),
                evidence=(bar.handle.result_id,),
                report=GroundedReport(
                    findings=(
                        Finding(
                            result_id=bar.handle.result_id,
                            dataset_version=version,
                            row=0,
                            column=1,
                            measure="revenue_usd",
                            value=str(bar.result.rows[0][1]),
                            unit="USD",
                            filtered=False,
                            limitations=(),
                        ),
                    ),
                    limitations=("non_causal",),
                ),
            ),
            session_id=grant.owner_id,
        )
        path = f"/api/investigations/{run.id}/evidence/{bar.handle.result_id}/chart"
        response = owner.get(path)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["source"]["dataset_version"] == str(version)
        assert response.json()["kind"] == "bar" and response.json()["y"]["unit"] == "USD"
        assert response.json()["points"][0]["y"] == float(str(bar.result.rows[0][1]))
        assert visitor.get(path).status_code == 404
        assert (
            owner.get(f"/api/investigations/{run.id}/evidence/{uuid4()}/chart").status_code == 404
        )
        assert owner.delete(f"/api/datasets/{dataset}").status_code == 204
        assert owner.get(path).status_code == 404


@pytest.mark.parametrize(
    ("types", "rows", "clipped", "reason"),
    [
        (["text", "number"], [], False, "empty_result"),
        (["text", "number"], [["West", 3]], True, "truncated_result"),
        (["text", "number"], [[str(index), index] for index in range(41)], False, "point_limit"),
        (["text", "text"], [["001", "20"], ["002", "40"]], False, "unsuitable_axes"),
        (["text", "number"], [["West", 3], ["west", 2]], False, "duplicate_x"),
        (["text", "number"], [["West", None]], False, "invalid_values"),
        (["text", "number"], [["<b>West</b>", 3]], False, "invalid_values"),
        (["text", "number"], [["West", 2**53]], False, "invalid_values"),
        (["text", "decimal"], [["West", "0.10000000000000001"]], False, "invalid_values"),
        (["date", "number"], [["2026-02-30", 3], ["2026-03-01", 4]], False, "invalid_values"),
        (["date", "number"], [["2026-03-01", 3], ["2026-03-01", 4]], False, "duplicate_x"),
        (["number", "number"], [[1, 2]], False, "insufficient_points"),
    ],
)
def test_unsuitable_results_keep_a_plain_table(
    types: list[ColumnKind],
    rows: list[list[str | int | None]],
    clipped: bool,
    reason: str,
) -> None:
    result = SelectResult(
        schema_version=1,
        columns=["field", "value"],
        column_types=types,
        rows=rows,
        truncated=clipped,
    )
    output = select_chart(saved_result("SELECT field, value FROM data", uuid4(), result), {})
    assert isinstance(output, Table) and output.reason == reason
    assert output.rows == rows[:10] and output.returned_rows == len(rows)
    assert output.preview_truncated == (len(rows) > 10)


def test_legacy_numeric_looking_category_stays_text_and_reverse_axes_bind() -> None:
    result = SelectResult(
        schema_version=1,
        columns=["value", "code"],
        rows=[[10, "001"], [20, "002"]],
        truncated=False,
    )
    output = select_chart(saved_result("SELECT value, code FROM data", uuid4(), result), {})
    assert isinstance(output, Bar)
    assert (output.x.column, output.y.column) == (1, 0)
    assert [point.x for point in output.points] == ["001", "002"]
