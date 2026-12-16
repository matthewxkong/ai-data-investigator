import asyncio
import json
import os
from typing import cast
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from pytest import MonkeyPatch, mark

from app.config import Settings
from app.main import create_app
from app.model_tools.contracts import (
    Clarification,
    FindingDraft,
    FindingReference,
    ModelAnswer,
    ModelInput,
    ModelTurn,
    ToolCall,
)
from app.model_tools.providers import Limits, ModelSession, ScriptedProvider
from app.query_worker import SelectResult
from app.services import Services

DOCKER_ENABLED = os.environ.get("ADI_TEST_QUERY_WORKER") == "1"


def select_finding(request: ModelInput, *, empty: bool = False) -> ModelTurn:
    assert request.allow_findings
    observation = request.observations[-1]
    body = json.loads(observation[observation.index("{") :])
    handle = body if empty else body["handle"]
    return ModelTurn(
        action=FindingDraft(
            references=(
                FindingReference(
                    result_id=UUID(handle["result_id"]),
                    row=None if empty else 0,
                    column=None if empty else 0,
                ),
            )
        ),
        output_tokens=10,
    )


def upload(client: TestClient) -> str:
    result = client.post(
        "/api/datasets",
        content=b"name\nprivate_label\nother_label\n",
        headers={"Content-Type": "text/csv"},
    )
    assert result.status_code == 201
    return str(result.json()["id"])


def test_async_investigations_support_owned_cancel_and_resume(
    settings: Settings, monkeypatch: MonkeyPatch
) -> None:
    class WaitingProvider:
        async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
            await asyncio.Future()
            raise AssertionError("Cancelled provider resumed.")

    monkeypatch.setattr(
        Services, "model_session", lambda self: ModelSession(WaitingProvider(), Limits())
    )
    headers = {"Prefer": "respond-async"}
    app = create_app(settings)
    with TestClient(app) as owner:
        body = {"dataset_id": upload(owner), "question": "How many?", "share_with_model": True}
        run = owner.post("/api/investigations", headers=headers, json=body)
        assert run.status_code == 202
        path = run.headers["location"]
        assert owner.get(path).json()["status"] == "running"
        with TestClient(create_app(settings)) as other:
            upload(other)
            assert other.post(path + "/cancel").status_code == 404
        assert owner.post(path + "/cancel").json()["status"] == "cancelled"
        assert owner.post(path + "/cancel").json()["events"][-1]["event"]["code"] == "cancelled"

        body["question"] = "How many orders on 03/04/2026?"
        for resume in (False, True):
            paused = owner.post("/api/investigations", headers=headers, json=body)
            assert paused.json()["status"] == "awaiting_clarification"
            path = paused.headers["location"]
            if resume:
                reply = owner.post(
                    path + "/clarification", headers=headers, json={"answer": "March 4"}
                )
                assert reply.status_code == 202
                assert reply.json()["status"] == "running"
            assert owner.post(path + "/cancel").json()["status"] == "cancelled"
            assert (
                owner.post(path + "/clarification", json={"answer": "March 4"}).status_code == 409
            )
        assert not app.state.services.active_runs


def test_live_route_requires_consent_and_config_and_checks_ownership(settings: Settings) -> None:
    application = create_app(settings)
    with TestClient(application) as owner, TestClient(application) as other:
        dataset_id = upload(owner)
        upload(other)
        request = {"dataset_id": dataset_id, "question": "How many?", "share_with_model": True}
        assert other.post("/api/investigations", json=request).status_code == 404
        assert (
            owner.post(
                "/api/investigations", json={**request, "share_with_model": False}
            ).status_code
            == 422
        )
        assert owner.post("/api/investigations", json=request).status_code == 503
        response = owner.post(
            "/api/investigations",
            content=b"x" * 25000,
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code == 413


@mark.parametrize("mode", ["valid", "invented_text", "invented_reference"])
def test_live_route_returns_a_cited_answer_with_owned_local_evidence(
    settings: Settings,
    monkeypatch: MonkeyPatch,
    mode: str,
) -> None:
    class Provider:
        async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
            assert "private_label" not in request.model_dump_json()
            if not request.observations:
                action = ToolCall(name="inspect_schema", arguments="{}")
                return ModelTurn(action=action, output_tokens=10)
            if len(request.observations) == 1:
                action = ToolCall(
                    name="run_sql", arguments='{"sql":"SELECT COUNT(*) AS total FROM data"}'
                )
                return ModelTurn(action=action, output_tokens=10)
            assert '"rows":[[2]]' in request.observations[-1]
            if mode == "invented_text":
                return ModelTurn(action=ModelAnswer(text="There are 98765 rows."), output_tokens=10)
            if mode == "invented_reference":
                return ModelTurn(
                    action=FindingDraft(
                        references=(FindingReference(result_id=uuid4(), row=0, column=0),)
                    ),
                    output_tokens=10,
                )
            return select_finding(request)

    monkeypatch.setattr(Services, "model_session", lambda self: ModelSession(Provider(), Limits()))
    app = create_app(settings.model_copy(update={"model_name": "fixture-model"}))
    services = cast(Services, app.state.services)
    if not DOCKER_ENABLED:

        def query(dataset_id: UUID, *, session_id: str, sql: str) -> SelectResult:
            assert sql == "SELECT COUNT(*) AS total FROM data"
            return SelectResult(schema_version=1, columns=["total"], rows=[[2]], truncated=False)

        monkeypatch.setattr(services.query_worker, "select", query)
    with TestClient(app) as owner, TestClient(app) as other:
        dataset = upload(owner)
        upload(other)
        response = owner.post(
            "/api/investigations",
            json={
                "dataset_id": dataset,
                "share_with_model": True,
                "question": "How many rows?",
            },
        )
        assert response.status_code == 201, response.text
        payload = response.json()
        if mode != "valid":
            assert payload["status"] == "failed"
            expected = "invalid_evidence" if mode == "invented_reference" else "evidence_required"
            assert payload["events"][-1]["event"]["code"] == expected
            assert "98765" not in response.text
            return
        assert payload["status"] == "completed"
        assert payload["events"][0]["event"]["model_name"] == "fixture-model"
        saved = payload["events"][-2]["event"]["local_result"]
        assert saved["result"]["rows"] == [[2]]
        assert payload["events"][-1]["event"]["evidence"] == [saved["handle"]["result_id"]]
        terminal = payload["events"][-1]["event"]
        assert "Verified value: 2 rows." in terminal["outcome"]["text"]
        assert terminal["report"]["findings"][0]["value"] == "2"
        assert (
            terminal["report"]["findings"][0]["dataset_version"]
            == saved["handle"]["dataset_version"]
        )
        location = response.headers["location"]
        assert response.headers["cache-control"] == "no-store"
        assert owner.get(location).json() == payload
        assert other.get(location).status_code == 404
        evidence_path = f"{location}/evidence/{saved['handle']['result_id']}"
        preview = owner.get(evidence_path)
        assert preview.status_code == 200
        assert preview.json()["rows"] == [[2]] and not preview.json()["preview_truncated"]
        assert preview.headers["cache-control"] == "no-store"
        if DOCKER_ENABLED:
            assert (
                preview.json()["execution"]["statement"]
                == 'SELECT COUNT(*) AS "total" FROM "data" LIMIT 51'
            )
        assert other.get(evidence_path).status_code == 404
        assert owner.get(f"{location}/evidence/{uuid4()}").status_code == 404
        assert owner.delete(f"/api/datasets/{dataset}").status_code == 204
        assert owner.get(location).status_code == 404
        assert owner.get(evidence_path).status_code == 404


def sql_turn(sql: str) -> ModelTurn:
    return ModelTurn(
        action=ToolCall(name="run_sql", arguments=json.dumps({"sql": sql})), output_tokens=10
    )


def test_ambiguous_date_pauses_before_model_call_and_resumes_once(
    settings: Settings, monkeypatch: MonkeyPatch
) -> None:
    inputs: list[ModelInput] = []

    class Provider(ScriptedProvider):
        async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
            inputs.append(request)
            if request.allow_findings:
                return select_finding(request)
            return await super().next_turn(request, max_output_tokens=max_output_tokens)

    def model_session(self: Services) -> ModelSession:
        return ModelSession(
            Provider(
                [
                    ModelTurn(
                        action=ToolCall(name="inspect_schema", arguments="{}"), output_tokens=10
                    ),
                    sql_turn("SELECT COUNT(*) FROM data"),
                ]
            ),
            Limits(),
        )

    monkeypatch.setattr(Services, "model_session", model_session)
    app = create_app(settings)
    services = cast(Services, app.state.services)
    if not DOCKER_ENABLED:
        monkeypatch.setattr(
            services.query_worker,
            "select",
            lambda *args, **kwargs: SelectResult(
                schema_version=1, columns=["count"], rows=[[2]], truncated=False
            ),
        )
    with TestClient(app) as owner, TestClient(app) as other:
        owned_id = upload(owner)
        upload(other)
        started = owner.post(
            "/api/investigations",
            json={
                "dataset_id": owned_id,
                "question": "Count rows on 03/04/2026.",
                "share_with_model": True,
            },
        )
        assert started.status_code == 201 and not inputs
        pending = started.json()
        assert pending["status"] == "awaiting_clarification"
        assert "03/04/2026" in pending["events"][-1]["event"]["prompt"]["question"]
        route = started.headers["location"] + "/clarification"
        assert other.post(route, json={"answer": "2026-04-03"}).status_code == 404
        assert owner.post(route, json={"answer": " "}).status_code == 422
        resumed = owner.post(route, json={"answer": "2026-04-03"})
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["id"] == pending["id"]
        assert resumed.json()["status"] == "completed"
        assert "2026-04-03" in inputs[0].clarification
        assert resumed.json()["events"][2]["event"]["kind"] == "clarified"
        assert owner.post(route, json={"answer": "Try another date."}).status_code == 409


@mark.parametrize("mode", ["recover", "limit", "repeated", "denied"])
def test_query_repairs_are_bounded_and_explain_failures(
    settings: Settings, monkeypatch: MonkeyPatch, mode: str
) -> None:
    schema = ModelTurn(action=ToolCall(name="inspect_schema", arguments="{}"), output_tokens=10)
    first = sql_turn("SELECT COUNT(missing) FROM data")
    second = sql_turn("SELECT COUNT(also_missing) FROM data")
    third = sql_turn("SELECT COUNT(third_missing) FROM data")
    scripts = {
        "recover": [schema, first, sql_turn("SELECT name FROM data WHERE name = 'absent'")],
        "limit": [schema, first, second, third],
        "repeated": [schema, first, sql_turn("select  count(MISSING) from data;")],
        "denied": [schema, sql_turn("DELETE FROM data")],
    }

    class Provider(ScriptedProvider):
        async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
            if request.allow_findings:
                return select_finding(request, empty=True)
            return await super().next_turn(request, max_output_tokens=max_output_tokens)

    monkeypatch.setattr(
        Services,
        "model_session",
        lambda self: ModelSession(Provider(scripts[mode]), Limits()),
    )
    app = create_app(settings)
    services = cast(Services, app.state.services)
    real_query = services.query_worker.select
    if not DOCKER_ENABLED:

        def query(dataset_id: UUID, *, session_id: str, sql: str) -> SelectResult:
            if "absent" not in sql:
                return real_query(dataset_id, session_id=session_id, sql=sql)
            return SelectResult(schema_version=1, columns=["name"], rows=[], truncated=False)

        monkeypatch.setattr(services.query_worker, "select", query)
    with TestClient(app) as client:
        response = client.post(
            "/api/investigations",
            json={
                "dataset_id": upload(client),
                "question": "Are any rows missing?",
                "share_with_model": True,
            },
        )
        assert response.status_code == 201, response.text
        events = [record["event"] for record in response.json()["events"]]
        failures = [event for event in events if event["kind"] == "tool_failed"]
        if mode == "recover":
            assert [event["code"] for event in failures] == ["sql_unknown_column"]
            assert events[-1]["kind"] == "finished" and len(events[-1]["evidence"]) == 1
        else:
            expected = {
                "limit": "sql_repair_limit",
                "repeated": "sql_repeated",
                "denied": "sql_policy_denied",
            }
            assert events[-1]["code"] == expected[mode]
            assert len(failures) == {"limit": 3, "repeated": 1, "denied": 0}[mode]


def test_model_clarification_keeps_consumed_step_budget(
    settings: Settings, monkeypatch: MonkeyPatch
) -> None:
    sessions: list[ModelSession] = []
    started = [ModelTurn(action=Clarification(question="Gross or net sales?"), output_tokens=30)]
    resumed = [
        ModelTurn(action=ToolCall(name="inspect_schema", arguments="{}"), output_tokens=10),
        sql_turn("SELECT COUNT(*) FROM data"),
    ]

    def model_session(self: Services) -> ModelSession:
        model = ModelSession(ScriptedProvider(resumed if sessions else started), Limits(steps=2))
        sessions.append(model)
        return model

    monkeypatch.setattr(Services, "model_session", model_session)
    with TestClient(create_app(settings)) as client:
        started = client.post(
            "/api/investigations",
            json={
                "dataset_id": upload(client),
                "question": "How were sales?",
                "share_with_model": True,
            },
        )
        assert started.status_code == 201
        last = started.json()["events"][-1]["event"]
        assert last["remaining_steps"] == 1 and last["remaining_tokens"] == 2018
        response = client.post(
            started.headers["location"] + "/clarification",
            json={
                "answer": "Gross sales.",
            },
        )
        assert response.status_code == 200
        assert response.json()["events"][-1]["event"]["code"] == "model_budget"
        assert sessions[-1].remaining_steps == 0 and sessions[-1].remaining_tokens == 2008
