import os
from typing import cast
from uuid import UUID

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from app.config import Settings
from app.main import create_app
from app.model_tools.contracts import ModelAnswer, ModelInput, ModelTurn, ToolCall
from app.model_tools.providers import Limits, ModelSession
from app.query_worker import SelectResult
from app.services import Services

DOCKER_ENABLED = os.environ.get("ADI_TEST_QUERY_WORKER") == "1"


def upload(client: TestClient) -> str:
    result = client.post(
        "/api/datasets",
        content=b"name\nprivate_label\nother_label\n",
        headers={"Content-Type": "text/csv"},
    )
    assert result.status_code == 201
    return str(result.json()["id"])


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


def test_live_route_returns_a_cited_answer_with_owned_local_evidence(
    settings: Settings,
    monkeypatch: MonkeyPatch,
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
            return ModelTurn(action=ModelAnswer(text="There are two rows."), output_tokens=10)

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
        assert payload["status"] == "completed"
        assert payload["events"][0]["event"]["model_name"] == "fixture-model"
        saved = payload["events"][-2]["event"]["local_result"]
        assert saved["result"]["rows"] == [[2]]
        assert payload["events"][-1]["event"]["evidence"] == [saved["handle"]["result_id"]]
        assert payload["events"][-1]["event"]["outcome"]["text"] == "There are two rows."
        location = response.headers["location"]
        assert response.headers["cache-control"] == "no-store"
        assert owner.get(location).json() == payload
        assert other.get(location).status_code == 404
        assert owner.delete(f"/api/datasets/{dataset}").status_code == 204
        assert owner.get(location).status_code == 404
