"""Session-scoped dispatch with result rows retained locally."""

from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, StringConstraints

from app.errors import ApiError
from app.model_tools.contracts import Contract, QueryArguments, ToolCall
from app.profiling import Profiler
from app.query_worker import QueryWorker, SelectResult
from app.repositories.datasets import DatasetRepository
from app.schema.models import SafeName, SchemaType, WarningCode
from app.schema.service import SchemaService

MAX_VISIBLE_COLUMNS = 24
MAX_LOCAL_RESULTS = 8
Count = Annotated[int, Field(ge=0, le=100_000)]


class SchemaField(Contract):
    name: SafeName
    type: SchemaType
    warnings: tuple[WarningCode, ...]


class ProfileField(Contract):
    name: SafeName
    missing: Count
    distinct: Count


class SchemaSummary(Contract):
    tool: Literal["inspect_schema"] = "inspect_schema"
    dataset_version: UUID
    schema_revision: Annotated[int, Field(ge=0)]
    columns: tuple[SchemaField, ...]
    total_columns: Annotated[int, Field(ge=1, le=256)]


class ProfileSummary(Contract):
    tool: Literal["profile_data"] = "profile_data"
    dataset_version: UUID
    schema_revision: Annotated[int, Field(ge=0)]
    row_count: Count
    duplicate_row_count: Count
    columns: tuple[ProfileField, ...]
    total_columns: Annotated[int, Field(ge=1, le=256)]


class QueryHandle(Contract):
    tool: Literal["run_sql"] = "run_sql"
    dataset_version: UUID
    result_id: UUID
    column_count: Annotated[int, Field(ge=1, le=12)]
    returned_rows: Annotated[int, Field(ge=0, le=50)]
    truncated: bool


class SavedResult(Contract):
    sql: Annotated[str, StringConstraints(min_length=1, max_length=4096)]
    handle: QueryHandle
    result: SelectResult


ToolOutput = SchemaSummary | ProfileSummary | QueryHandle


class AnalyticalTools:
    def __init__(
        self,
        datasets: DatasetRepository,
        schema: SchemaService,
        queries: QueryWorker,
        *,
        dataset_id: UUID,
        session_id: str,
    ) -> None:
        self._datasets = datasets
        self._schema = schema
        self._queries = queries
        self._dataset_id = dataset_id
        self._session_id = session_id
        self._results: dict[UUID, SavedResult] = {}

    def dispatch(self, call: ToolCall) -> ToolOutput:
        try:
            arguments = call.validated_arguments()
        except ValueError:
            raise ApiError(422, "tool_arguments", "The tool arguments are invalid.") from None
        imported = self._datasets.get_import(self._dataset_id, session_id=self._session_id)
        if imported is None:
            self._results.clear()
            raise ApiError(404, "not_found", "Dataset not found.")
        if call.name == "inspect_schema":
            schema = self._schema.inspect(imported)
            return SchemaSummary(
                dataset_version=schema.dataset_version,
                schema_revision=schema.schema_revision,
                total_columns=len(schema.columns),
                columns=tuple(
                    SchemaField(
                        name=column.safe_name,
                        type=column.effective_type,
                        warnings=tuple(warning.code for warning in column.warnings),
                    )
                    for column in schema.columns[:MAX_VISIBLE_COLUMNS]
                ),
            )
        if call.name == "profile_data":
            profile = Profiler(self._schema).inspect(imported)
            return ProfileSummary(
                dataset_version=profile.dataset_version,
                schema_revision=profile.schema_revision,
                row_count=profile.row_count,
                duplicate_row_count=profile.duplicate_row_count,
                total_columns=len(profile.columns),
                columns=tuple(
                    ProfileField(
                        name=column.safe_name,
                        missing=column.null_count,
                        distinct=column.distinct_count,
                    )
                    for column in profile.columns[:MAX_VISIBLE_COLUMNS]
                ),
            )
        assert isinstance(arguments, QueryArguments)
        if len(self._results) >= MAX_LOCAL_RESULTS:
            raise ApiError(422, "tool_result_limit", "The local result budget is exhausted.")
        result = self._queries.select(
            self._dataset_id, session_id=self._session_id, sql=arguments.sql
        )
        handle = QueryHandle(
            dataset_version=imported.metadata.version,
            result_id=uuid4(),
            column_count=len(result.columns),
            returned_rows=len(result.rows),
            truncated=result.truncated,
        )
        self._results[handle.result_id] = SavedResult(
            sql=arguments.sql,
            handle=handle,
            result=result,
        )
        return handle

    def local_result(self, result_id: UUID) -> SavedResult:
        imported = self._datasets.get_import(self._dataset_id, session_id=self._session_id)
        if imported is None:
            self._results.clear()
            raise ApiError(404, "not_found", "Dataset not found.")
        saved = self._results.get(result_id)
        if saved is None or saved.handle.dataset_version != imported.metadata.version:
            raise ApiError(404, "not_found", "Query result not found.")
        return saved.model_copy(deep=True)
