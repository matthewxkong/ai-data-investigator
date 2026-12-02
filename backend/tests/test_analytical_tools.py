from typing import cast
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.errors import ApiError
from app.main import create_app
from app.model_tools.contracts import ToolCall
from app.model_tools.tools import ProfileSummary, QueryHandle, SchemaSummary
from app.query_worker import SelectResult
from app.services import Services
from app.sessions import SESSION_COOKIE


def test_tools_use_owned_import_and_keep_cell_values_local(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings)
    services = cast(Services, app.state.services)
    with TestClient(app) as client:
        response = client.post(
            "/api/datasets",
            content=b"Region,Quantity\nPrivateLabel,5\nPrivateLabel,5\nOther,7\n",
            headers={"Content-Type": "text/csv"},
        )
        assert response.status_code == 201
        dataset_id = UUID(response.json()["id"])
        version = UUID(response.json()["version"])
        grant = services.sessions.resolve(client.cookies.get(SESSION_COOKIE))
        assert grant is not None
        tools = services.analytical_tools(dataset_id, session_id=grant.owner_id)
        schema_call = ToolCall(name="inspect_schema", arguments="{}")
        schema = tools.dispatch(schema_call)
        assert isinstance(schema, SchemaSummary)
        assert schema.dataset_version == version
        assert [column.name for column in schema.columns] == ["region", "quantity"]
        profile = tools.dispatch(ToolCall(name="profile_data", arguments="{}"))
        assert isinstance(profile, ProfileSummary)
        assert (profile.row_count, profile.duplicate_row_count) == (3, 1)
        assert [(column.name, column.distinct) for column in profile.columns] == [
            ("region", 2),
            ("quantity", 2),
        ]
        assert "PrivateLabel" not in schema.model_dump_json() + profile.model_dump_json()

        def select(selected: UUID, *, session_id: str, sql: str) -> SelectResult:
            assert (selected, session_id, sql) == (
                dataset_id,
                grant.owner_id,
                "SELECT region FROM data LIMIT 1",
            )
            return SelectResult(
                schema_version=1, columns=["region"], rows=[["PrivateLabel"]], truncated=False
            )

        monkeypatch.setattr(services.query_worker, "select", select)
        handle = tools.dispatch(
            ToolCall(name="run_sql", arguments='{"sql":"SELECT region FROM data LIMIT 1"}')
        )
        assert isinstance(handle, QueryHandle)
        assert handle.returned_rows == 1 and "PrivateLabel" not in handle.model_dump_json()
        assert tools.local_result(handle.result_id).result.rows == [["PrivateLabel"]]

        foreign = services.analytical_tools(dataset_id, session_id="other-session")
        with pytest.raises(ApiError) as foreign_call:
            foreign.dispatch(schema_call)
        assert foreign_call.value.status_code == 404
        with pytest.raises(ApiError) as foreign_result:
            foreign.local_result(handle.result_id)
        assert foreign_result.value.status_code == 404

        assert client.delete(f"/api/datasets/{dataset_id}").status_code == 204
        with pytest.raises(ApiError) as deleted:
            tools.local_result(handle.result_id)
        assert deleted.value.status_code == 404


@pytest.mark.parametrize("arguments", ['{"sql":123}', '{"sql":" "}', '{"sql":"SELECT 1","id":1}'])
def test_sql_arguments_require_one_text_field(arguments: str) -> None:
    with pytest.raises(ValueError):
        ToolCall(name="run_sql", arguments=arguments).validated_arguments()
