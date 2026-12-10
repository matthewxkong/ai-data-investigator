from app.errors import ApiError
from app.ingestion.models import ImportedDataset
from app.model_tools.events import Finished, RecordedEvent, Started, ToolSucceeded
from app.model_tools.followups import MAX_FOLLOWUP_TURN, FollowUp, summarize
from app.model_tools.tools import SchemaSummary
from app.models import InvestigationMetadata, InvestigationStatus


def continue_from(
    parent: InvestigationMetadata, records: list[RecordedEvent], imported: ImportedDataset
) -> FollowUp:
    first = records[0].event if records else None
    final = records[-1].event if records else None
    if (
        parent.status != InvestigationStatus.COMPLETED
        or not isinstance(first, Started)
        or not first.aggregate_sharing
        or not isinstance(final, Finished)
        or final.report is None
    ):
        raise ApiError(409, "followup_context", "Follow-ups need a completed, grounded answer.")
    turn = first.follow_up.turn + 1 if first.follow_up else 2
    if turn > MAX_FOLLOWUP_TURN:
        raise ApiError(409, "followup_limit", "This thread has reached its turn limit.")
    if (
        parent.dataset_id != imported.metadata.id
        or parent.session_id != imported.metadata.session_id
        or (first.follow_up and first.follow_up.dataset_version != imported.metadata.version)
    ):
        raise ApiError(409, "dataset_version_changed", "Start a new investigation on this version.")
    events = [record.event for record in records if isinstance(record.event, ToolSucceeded)]
    results = {
        event.local_result.handle.result_id: event.local_result
        for event in events
        if event.local_result is not None
    }
    date_columns = frozenset(
        column.name
        for event in events
        if isinstance(event.output, SchemaSummary)
        and event.output.dataset_version == imported.metadata.version
        for column in event.output.columns
        if column.type == "date"
    )
    analysis = summarize(
        final.report,
        results,
        dataset_version=imported.metadata.version,
        columns=frozenset(column.safe_name for column in imported.columns),
        date_columns=date_columns,
    )
    return FollowUp(
        parent_id=parent.id,
        root_id=first.follow_up.root_id if first.follow_up else parent.id,
        turn=turn,
        dataset_version=imported.metadata.version,
        analysis=analysis,
    )
