import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.database import Database
from app.errors import ApiError
from app.model_tools.events import (
    EVENT_ADAPTER,
    MAX_EVENTS,
    AwaitingClarification,
    Clarified,
    Event,
    Finished,
    RecordedEvent,
    Started,
    Stopped,
    ToolFailed,
    ToolStarted,
    ToolSucceeded,
)
from app.models import InvestigationMetadata, InvestigationStatus


@dataclass(frozen=True)
class ListedInvestigation:
    metadata: InvestigationMetadata
    latest_event: str | None
    parent_id: UUID | None
    root_id: UUID
    turn: int


class EventRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    @staticmethod
    def owned(connection: sqlite3.Connection, run_id: UUID, owner: str) -> InvestigationMetadata:
        row = connection.execute(
            "SELECT * FROM investigations WHERE id = ? AND session_id = ?", (str(run_id), owner)
        ).fetchone()
        if row is None:
            raise ApiError(404, "not_found", "Investigation not found.")
        return InvestigationMetadata.model_validate(dict(row))

    @staticmethod
    def insert(connection: sqlite3.Connection, run_id: UUID, event: Event, stamp: str) -> None:
        sequence: int = connection.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM investigation_events "
            "WHERE investigation_id = ?",
            (str(run_id),),
        ).fetchone()[0]
        if sequence > MAX_EVENTS:
            raise ApiError(409, "event_limit", "The investigation event budget is exhausted.")
        connection.execute(
            "INSERT INTO investigation_events VALUES (?, ?, ?, ?)",
            (str(run_id), sequence, stamp, event.model_dump_json()),
        )

    def start(
        self, run_id: UUID, *, session_id: str, start_event: Started | None = None
    ) -> InvestigationMetadata:
        stamp = datetime.now(UTC)
        with self.database.connection(write=True) as connection:
            run = self.owned(connection, run_id, session_id)
            if run.status != InvestigationStatus.QUEUED:
                raise ApiError(409, "investigation_state", "Only a queued investigation can run.")
            self.check_version(connection, run, start_event)
            connection.execute(
                "UPDATE investigations SET status = 'running', updated_at = ? WHERE id = ?",
                (stamp.isoformat(), str(run_id)),
            )
            self.insert(connection, run_id, start_event or Started(), stamp.isoformat())
        return run.model_copy(update={"status": InvestigationStatus.RUNNING, "updated_at": stamp})

    def append(
        self,
        run_id: UUID,
        event: ToolStarted
        | ToolSucceeded
        | Finished
        | Stopped
        | ToolFailed
        | AwaitingClarification,
        *,
        session_id: str,
    ) -> None:
        stamp = datetime.now(UTC).isoformat()
        with self.database.connection(write=True) as connection:
            run = self.owned(connection, run_id, session_id)
            if run.status != InvestigationStatus.RUNNING:
                raise ApiError(409, "investigation_state", "The investigation is not running.")
            self.insert(connection, run_id, event, stamp)
            status = InvestigationStatus.RUNNING
            if isinstance(event, (Finished, AwaitingClarification)):
                status = InvestigationStatus.COMPLETED
            elif isinstance(event, Stopped):
                status = event.status
            connection.execute(
                "UPDATE investigations SET status = ?, updated_at = ? WHERE id = ?",
                (status.value, stamp, str(run_id)),
            )

    def resume(
        self, run_id: UUID, *, session_id: str, answer: str, model_name: str | None
    ) -> tuple[InvestigationMetadata, list[RecordedEvent], AwaitingClarification]:
        stamp = datetime.now(UTC).isoformat()
        with self.database.connection(write=True) as connection:
            run = self.owned(connection, run_id, session_id)
            records = self.read(connection, run_id, session_id)
            first = records[0].event if records else None
            pending = records[-1].event if records else None
            if (
                run.status != InvestigationStatus.COMPLETED
                or not isinstance(pending, AwaitingClarification)
                or not isinstance(first, Started)
                or not first.aggregate_sharing
            ):
                raise ApiError(409, "investigation_state", "No clarification is pending.")
            if first.model_name != model_name:
                raise ApiError(409, "investigation_model_changed", "Restore the original model.")
            self.check_version(connection, run, first)
            self.insert(connection, run_id, Clarified(answer=answer), stamp)
            connection.execute(
                "UPDATE investigations SET status = 'running', updated_at = ? WHERE id = ?",
                (stamp, str(run_id)),
            )
        return run, records, pending

    def cancel_pending(self, run_id: UUID, *, session_id: str) -> None:
        stamp = datetime.now(UTC).isoformat()
        with self.database.connection(write=True) as connection:
            run = self.owned(connection, run_id, session_id)
            records = self.read(connection, run_id, session_id)
            if (
                run.status != InvestigationStatus.COMPLETED
                or not records
                or not isinstance(records[-1].event, AwaitingClarification)
            ):
                raise ApiError(409, "investigation_state", "No clarification is pending.")
            self.insert(
                connection,
                run_id,
                Stopped(status=InvestigationStatus.CANCELLED, code="cancelled"),
                stamp,
            )
            connection.execute(
                "UPDATE investigations SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (stamp, str(run_id)),
            )

    @staticmethod
    def check_version(
        connection: sqlite3.Connection, run: InvestigationMetadata, event: Started | None
    ) -> None:
        if event is None or event.follow_up is None:
            return
        row = connection.execute(
            "SELECT version FROM datasets WHERE id = ? AND session_id = ?",
            (str(run.dataset_id), run.session_id),
        ).fetchone()
        if row is None or row[0] != str(event.follow_up.dataset_version):
            raise ApiError(
                409, "dataset_version_changed", "Start a new investigation on this version."
            )

    @staticmethod
    def read(connection: sqlite3.Connection, run_id: UUID, session_id: str) -> list[RecordedEvent]:
        rows = connection.execute(
            "SELECT e.sequence, e.created_at, e.payload FROM investigation_events e "
            "JOIN investigations i ON i.id = e.investigation_id "
            "WHERE i.id = ? AND i.session_id = ? ORDER BY e.sequence",
            (str(run_id), session_id),
        ).fetchall()
        return [
            RecordedEvent(
                sequence=row[0],
                created_at=datetime.fromisoformat(row[1]),
                event=EVENT_ADAPTER.validate_json(row[2]),
            )
            for row in rows
        ]

    def snapshot(
        self, run_id: UUID, *, session_id: str
    ) -> tuple[InvestigationMetadata, list[RecordedEvent]]:
        with self.database.connection() as connection:
            connection.execute("BEGIN")
            return self.owned(connection, run_id, session_id), self.read(
                connection, run_id, session_id
            )

    def recent(
        self, *, session_id: str, dataset_id: UUID | None, limit: int, offset: int
    ) -> list[ListedInvestigation]:
        scope = " AND i.dataset_id = ?" if dataset_id is not None else ""
        params = [session_id] if dataset_id is None else [session_id, str(dataset_id)]
        with self.database.connection() as connection:
            rows = connection.execute(
                f"""SELECT i.*,
                    json_extract(first.payload, '$.follow_up.parent_id') AS parent_id,
                    json_extract(first.payload, '$.follow_up.root_id') AS root_id,
                    json_extract(first.payload, '$.follow_up.turn') AS turn,
                    (SELECT json_extract(latest.payload, '$.kind') FROM investigation_events latest
                     WHERE latest.investigation_id = i.id
                     ORDER BY latest.sequence DESC LIMIT 1) AS latest_event
                    FROM investigations i
                    JOIN dataset_imports imports ON imports.dataset_id = i.dataset_id
                    LEFT JOIN investigation_events first
                      ON first.investigation_id = i.id AND first.sequence = 1
                    WHERE i.session_id = ? {scope}
                    ORDER BY i.created_at DESC, i.id DESC LIMIT ? OFFSET ?""",
                (*params, limit, offset),
            ).fetchall()
        result = []
        for row in rows:
            data = dict(row)
            parent = data.pop("parent_id")
            root = data.pop("root_id")
            turn = data.pop("turn")
            latest = data.pop("latest_event")
            metadata = InvestigationMetadata.model_validate(data)
            result.append(
                ListedInvestigation(
                    metadata=metadata,
                    latest_event=latest,
                    parent_id=UUID(parent) if parent else None,
                    root_id=UUID(root) if root else metadata.id,
                    turn=turn or 1,
                )
            )
        return result

    def list(self, run_id: UUID, *, session_id: str) -> list[RecordedEvent]:
        with self.database.connection() as connection:
            return self.read(connection, run_id, session_id)
