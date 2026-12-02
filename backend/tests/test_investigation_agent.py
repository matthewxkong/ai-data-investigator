import asyncio
import os
from typing import cast
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.errors import ApiError
from app.main import create_app
from app.model_tools.contracts import (
    Action,
    Clarification,
    ModelAnswer,
    ModelInput,
    ModelTurn,
    Refusal,
    ToolCall,
)
from app.model_tools.events import Finished, Stopped, ToolSucceeded
from app.model_tools.providers import Limits, ModelSession, ScriptedProvider
from app.models import InvestigationStatus
from app.query_worker import SelectResult
from app.repositories.events import EventRepository
from app.services import Services
from app.sessions import SESSION_COOKIE

SCHEMA = ToolCall(name="inspect_schema", arguments="{}")
SQL = ToolCall(name="run_sql", arguments='{"sql":"SELECT name FROM data ORDER BY name LIMIT 1"}')
DOCKER_ENABLED = os.environ.get("ADI_TEST_QUERY_WORKER") == "1"


def upload(client: TestClient, services: Services) -> tuple[UUID, str]:
    response = client.post(
        "/api/datasets", content=b"name\nPrivateLabel\n", headers={"Content-Type": "text/csv"}
    )
    assert response.status_code == 201
    session = services.sessions.resolve(client.cookies.get(SESSION_COOKIE))
    assert session is not None
    return UUID(response.json()["id"]), session.owner_id


class RecordingProvider(ScriptedProvider):
    def __init__(self, *actions: Action) -> None:
        super().__init__(ModelTurn(action=action, output_tokens=10) for action in actions)
        self.inputs: list[ModelInput] = []

    async def next_turn(self, request: ModelInput, *, max_output_tokens: int) -> ModelTurn:
        self.inputs.append(request)
        return await super().next_turn(request, max_output_tokens=max_output_tokens)


def test_agent_persists_owned_evidence_without_sending_cells(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings)
    services = cast(Services, app.state.services)
    with TestClient(app) as client:
        dataset, owner = upload(client, services)
        run = services.investigations.create(
            session_id=owner, dataset_id=dataset, question="Show the first label."
        )
        if not DOCKER_ENABLED:

            def query(selected: UUID, *, session_id: str, sql: str) -> SelectResult:
                assert selected == dataset and session_id == owner
                assert sql == "SELECT name FROM data ORDER BY name LIMIT 1"
                return SelectResult(
                    schema_version=1, columns=["name"], rows=[["PrivateLabel"]], truncated=False
                )

            monkeypatch.setattr(services.query_worker, "select", query)
        provider = RecordingProvider(SCHEMA, SQL, ModelAnswer(text="See the local evidence."))
        terminal = asyncio.run(
            services.investigation_agent().run(
                run.id, session_id=owner, model=ModelSession(provider, Limits())
            )
        )
        assert isinstance(terminal, Finished)
        assert provider.inputs[0].allowed_tools == ("inspect_schema",)
        assert provider.inputs[1].allowed_tools == ("profile_data", "run_sql")
        assert '"result_id"' in provider.inputs[2].observations[-1]
        assert all("PrivateLabel" not in request.model_dump_json() for request in provider.inputs)
        store = EventRepository(Database(settings.database_path))
        events = store.list(run.id, session_id=owner)
        assert [entry.event.kind for entry in events] == [
            "started",
            "tool_started",
            "tool_succeeded",
            "tool_started",
            "tool_succeeded",
            "finished",
        ]
        assert [entry.sequence for entry in events] == list(range(1, 7))
        sql_result = events[4].event
        assert isinstance(sql_result, ToolSucceeded) and sql_result.local_result is not None
        assert sql_result.local_result.result.rows == [["PrivateLabel"]]
        assert store.list(run.id, session_id="another-owner") == []
        updated = services.investigations.get(run.id, session_id=owner)
        assert updated is not None and updated.status == InvestigationStatus.COMPLETED
        with pytest.raises(ApiError) as repeat:
            asyncio.run(
                services.investigation_agent().run(
                    run.id, session_id=owner, model=ModelSession(provider, Limits())
                )
            )
        assert repeat.value.status_code == 409
        assert len(provider.inputs) == 3
        assert client.delete(f"/api/datasets/{dataset}").status_code == 204
        assert store.list(run.id, session_id=owner) == []


@pytest.mark.parametrize(
    ("action", "code"),
    [
        (SQL, "tool_not_allowed"),
        (ToolCall(name="inspect_schema", arguments='{"dataset_id":"other"}'), "tool_arguments"),
        (SCHEMA, "model_budget"),
    ],
)
def test_failed_runs_record_sanitized_terminal_state(
    settings: Settings, action: ToolCall, code: str
) -> None:
    app = create_app(settings)
    services = cast(Services, app.state.services)
    with TestClient(app) as client:
        dataset, owner = upload(client, services)
        run = services.investigations.create(
            session_id=owner, dataset_id=dataset, question="Count rows."
        )
        provider = RecordingProvider(action)
        agent = services.investigation_agent()
        with pytest.raises(ApiError) as denied:
            asyncio.run(
                agent.run(run.id, session_id="other", model=ModelSession(provider, Limits()))
            )
        assert denied.value.status_code == 404 and not provider.inputs
        failure = asyncio.run(
            agent.run(run.id, session_id=owner, model=ModelSession(provider, Limits(steps=1)))
        )
        assert failure == Stopped(status=InvestigationStatus.FAILED, code=code)
        events = services.events.list(run.id, session_id=owner)
        assert events[-1].event == failure
        assert all("dataset_id" not in item.event.model_dump_json() for item in events)
        meta = services.investigations.get(run.id, session_id=owner)
        assert meta is not None and meta.status == InvestigationStatus.FAILED


@pytest.mark.parametrize(
    "action",
    [Clarification(question="Do you mean gross or net sales?"), Refusal(reason="outside_scope")],
)
def test_clarification_and_refusal_are_structured_terminal_outcomes(
    settings: Settings, action: Clarification | Refusal
) -> None:
    app = create_app(settings)
    services = cast(Services, app.state.services)
    with TestClient(app) as client:
        dataset, owner = upload(client, services)
        run = services.investigations.create(
            session_id=owner, dataset_id=dataset, question="Tell me about sales."
        )
        result = asyncio.run(
            services.investigation_agent().run(
                run.id, session_id=owner, model=ModelSession(RecordingProvider(action), Limits())
            )
        )
        assert result == Finished(outcome=action)
        assert [item.event.kind for item in services.events.list(run.id, session_id=owner)] == [
            "started",
            "finished",
        ]


def test_cancelled_run_releases_the_model_and_records_cancellation(settings: Settings) -> None:
    app = create_app(settings)
    services = cast(Services, app.state.services)
    with TestClient(app) as client:
        dataset, owner = upload(client, services)
        run = services.investigations.create(
            session_id=owner, dataset_id=dataset, question="Count rows."
        )

        async def scenario() -> None:
            entered = asyncio.Event()

            class WaitingProvider:
                async def next_turn(
                    self, request: ModelInput, *, max_output_tokens: int
                ) -> ModelTurn:
                    entered.set()
                    await asyncio.Future()
                    raise AssertionError("The cancelled provider should not continue.")

            task = asyncio.create_task(
                services.investigation_agent().run(
                    run.id, session_id=owner, model=ModelSession(WaitingProvider(), Limits())
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(scenario())
        records = services.events.list(run.id, session_id=owner)
        assert records[-1].event == Stopped(status=InvestigationStatus.CANCELLED, code="cancelled")
        meta = services.investigations.get(run.id, session_id=owner)
        assert meta is not None and meta.status == InvestigationStatus.CANCELLED
