import json
import os
from typing import cast
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app.config import Settings
from app.main import create_app
from app.model_tools.contracts import (
    FindingDraft,
    FindingReference,
    ModelInput,
    ModelTurn,
    ToolCall,
)
from app.model_tools.followups import MAX_SCOPE_BYTES, date_bounds, summarize
from app.model_tools.grounding import Finding, GroundedReport
from app.model_tools.providers import Limits, ModelSession
from app.model_tools.tools import QueryHandle, SavedResult
from app.query_worker import SelectResult
from app.services import Services
from worker.policy import parse_select

DOCKER_ENABLED = os.environ.get("ADI_TEST_QUERY_WORKER") == "1"
SOURCE = (
    b"region,order_date,units,comment\nWest,2026-03-05,7,PRIVATE_CELL\n"
    b"East,2026-03-05,2,SECOND_PRIVATE_CELL\nEast,2026-05-05,19,OUTSIDE_RANGE\n"
)
DATES = (
    "TRY_CAST(order_date AS DATE) >= '2026-03-01' AND TRY_CAST(order_date AS DATE) < '2026-04-01'"
)


def query(region: str) -> str:
    return (
        "SELECT SUM(TRY_CAST(units AS BIGINT)) AS units FROM data "
        f"WHERE region = '{region}' AND {DATES}"
    )


def upload(client: TestClient) -> str:
    response = client.post("/api/datasets", content=SOURCE, headers={"content-type": "text/csv"})
    assert response.status_code == 201
    return str(response.json()["id"])


class FollowUpProvider:
    def __init__(self, prior_inputs: list[ModelInput]) -> None:
        self.prior_inputs = prior_inputs

    async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
        assert "PRIVATE_CELL" not in request.model_dump_json()
        region = "West"
        if request.prior_analysis:
            self.prior_inputs.append(request)
            prior = json.loads(request.prior_analysis)
            assert prior["scopes"][0]["filter_parameters"] == ["West", "2026-03-01", "2026-04-01"]
            assert (
                prior["scopes"][0]["measures"][0]["expression"]
                == 'SUM(TRY_CAST("units" AS BIGINT))'
            )
            assert prior["scopes"][0]["date_bounds"] == [
                {"column": "order_date", "operator": ">=", "value": "2026-03-01"},
                {"column": "order_date", "operator": "<", "value": "2026-04-01"},
            ]
            assert prior["scalar_facts"][0]["value"] == "7"
            region = "East"
        if not request.observations:
            return ModelTurn(
                action=ToolCall(name="inspect_schema", arguments="{}"), output_tokens=10
            )
        if not request.allow_findings:
            return ModelTurn(
                action=ToolCall(name="run_sql", arguments=json.dumps({"sql": query(region)})),
                output_tokens=10,
            )
        handle = json.loads(request.observations[-1])["handle"]
        return ModelTurn(
            action=FindingDraft(
                references=(FindingReference(result_id=UUID(handle["result_id"]), row=0, column=0),)
            ),
            output_tokens=10,
        )


def test_followup_preserves_scope_runs_fresh_sql_and_lists_owned_history(
    settings: Settings,
    monkeypatch: MonkeyPatch,
) -> None:
    inputs: list[ModelInput] = []
    monkeypatch.setattr(
        Services, "model_session", lambda self: ModelSession(FollowUpProvider(inputs), Limits())
    )
    app = create_app(settings)
    services = cast(Services, app.state.services)
    if not DOCKER_ENABLED:

        def select(dataset_id: UUID, *, session_id: str, sql: str) -> SelectResult:
            assert sql in {query("West"), query("East")}
            return SelectResult(
                schema_version=1,
                columns=["units"],
                rows=[[7 if sql == query("West") else 2]],
                truncated=False,
            )

        monkeypatch.setattr(services.query_worker, "select", select)
    with TestClient(app) as owner, TestClient(app) as visitor:
        dataset_id = upload(owner)
        different_dataset = upload(owner)
        upload(visitor)
        start = owner.post(
            "/api/investigations",
            json={
                "dataset_id": dataset_id,
                "question": "Total units in West during March.",
                "share_with_model": True,
            },
        )
        assert start.status_code == 201, start.text
        root = start.json()
        assert root["status"] == "completed" and root["turn"] == 1
        route = start.headers["location"] + "/follow-ups"
        payload = {"question": "What about East?", "share_with_model": True}
        assert visitor.post(route, json=payload).status_code == 404
        assert (
            owner.post(route, json={**payload, "dataset_id": different_dataset}).status_code == 422
        )
        assert owner.post(route, json={**payload, "share_with_model": False}).status_code == 422
        followed = owner.post(route, json=payload)
        assert followed.status_code == 201, followed.text
        child = followed.json()
        assert child["parent_id"] == child["root_id"] == root["id"]
        assert child["dataset_id"] == dataset_id and child["turn"] == 2
        assert child["events"][-1]["event"]["report"]["findings"][0]["value"] == "2"
        assert child["events"][-1]["event"]["evidence"] != root["events"][-1]["event"]["evidence"]
        assert child["events"][0]["event"]["follow_up"]["analysis"] == json.loads(
            inputs[0].prior_analysis
        )
        assert owner.get(followed.headers["location"]).json() == child
        assert visitor.get(followed.headers["location"]).status_code == 404
        page = owner.get("/api/investigations", params={"dataset_id": dataset_id, "limit": 1})
        assert page.headers["cache-control"] == "no-store"
        assert [item["id"] for item in page.json()["investigations"]] == [child["id"]]
        assert page.json()["next_offset"] == 1
        older = owner.get("/api/investigations", params={"limit": 1, "offset": 1}).json()
        assert older["investigations"][0]["id"] == root["id"] and older["next_offset"] is None
        assert visitor.get("/api/investigations").json()["investigations"] == []
        assert (
            owner.get("/api/investigations", params={"dataset_id": different_dataset}).json()[
                "investigations"
            ]
            == []
        )

        with services.database.connection(write=True) as connection:
            connection.execute(
                "UPDATE datasets SET version = ? WHERE id = ?", (str(uuid4()), dataset_id)
            )
        assert owner.post(route, json=payload).json()["error"]["code"] == "dataset_version_changed"
        with services.database.connection(write=True) as connection:
            connection.execute(
                "UPDATE datasets SET version = ? WHERE id = ?",
                (child["events"][0]["event"]["follow_up"]["dataset_version"], dataset_id),
            )
        assert owner.delete(f"/api/datasets/{dataset_id}").status_code == 204
        assert owner.get("/api/investigations").json()["investigations"] == []


def test_date_context_does_not_flatten_or_or_invalid_dates() -> None:
    query = parse_select(
        "SELECT COUNT(*) FROM data WHERE (order_date = '2026-03-01' "
        "OR order_date = '2026-05-01') AND order_date > '2026-02-30' "
        "AND '2026-06-01' > order_date",
        {"order_date"},
    )
    assert query.predicate is not None
    bounds = date_bounds(query.predicate, frozenset({"order_date"}))
    assert [(bound.operator, bound.value) for bound in bounds] == [("<", "2026-06-01")]


def test_context_omits_whole_queries_instead_of_dropping_filters() -> None:
    version = uuid4()
    results: dict[UUID, SavedResult] = {}
    findings: list[Finding] = []
    for index in range(4):
        identifier = uuid4()
        saved = SavedResult(
            sql=f"SELECT COUNT(*) FROM data WHERE region = 'region_{index}'",
            handle=QueryHandle(
                result_id=identifier,
                dataset_version=version,
                column_count=1,
                returned_rows=1,
                truncated=False,
            ),
            result=SelectResult(
                schema_version=1, columns=["count"], rows=[[index]], truncated=False
            ),
        )
        results[identifier] = saved
        findings.append(
            Finding(
                result_id=identifier,
                dataset_version=version,
                row=0,
                column=0,
                measure="count",
                value=str(index),
                unit="rows",
                filtered=True,
                limitations=(),
            )
        )
    context = summarize(
        GroundedReport(findings=tuple(findings), limitations=("non_causal",)),
        results,
        dataset_version=version,
        columns=frozenset({"region"}),
        date_columns=frozenset(),
    )
    assert [scope.filter_parameters for scope in context.scopes] == [
        ("region_0",),
        ("region_1",),
        ("region_2",),
    ]
    assert [fact.scope_index for fact in context.scalar_facts] == [0, 1, 2]
    assert context.omitted_scopes and len(context.model_dump_json().encode()) <= MAX_SCOPE_BYTES
