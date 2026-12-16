"""Per-application services; repositories open their own short-lived connections."""

import asyncio
from dataclasses import dataclass, field
from threading import BoundedSemaphore
from uuid import UUID

from app.config import Settings
from app.database import Database
from app.ingestion.deletion import DatasetDeletion
from app.ingestion.service import IngestionService
from app.model_tools.agent import InvestigationAgent
from app.model_tools.openai import configured_provider
from app.model_tools.providers import Limits, ModelSession
from app.model_tools.tools import AnalyticalTools
from app.query_worker import QueryWorker
from app.repositories.datasets import DatasetRepository
from app.repositories.events import EventRepository
from app.repositories.investigations import InvestigationRepository
from app.schema.repository import SchemaRepository
from app.schema.service import SchemaService
from app.sessions import SessionStore


@dataclass(frozen=True)
class Services:
    settings: Settings
    database: Database
    datasets: DatasetRepository
    investigations: InvestigationRepository
    events: EventRepository
    sessions: SessionStore
    ingestion: IngestionService
    deletion: DatasetDeletion
    schema: SchemaService
    query_worker: QueryWorker
    live_investigations: BoundedSemaphore = field(default_factory=lambda: BoundedSemaphore(2))
    active_runs: dict[UUID, asyncio.Task[None]] = field(default_factory=dict)

    def model_session(self, limits: Limits | None = None) -> ModelSession:
        return ModelSession(configured_provider(self.settings), limits or Limits())

    def analytical_tools(self, dataset_id: UUID, *, session_id: str) -> AnalyticalTools:
        return AnalyticalTools(
            self.datasets,
            self.schema,
            self.query_worker,
            dataset_id=dataset_id,
            session_id=session_id,
        )

    def investigation_agent(self) -> InvestigationAgent:
        def tools(dataset_id: UUID, session_id: str) -> AnalyticalTools:
            return self.analytical_tools(dataset_id, session_id=session_id)

        return InvestigationAgent(self.events, tools)


def create_services(settings: Settings) -> Services:
    database = Database(settings.database_path, timeout_seconds=settings.sqlite_timeout_seconds)
    datasets = DatasetRepository(database)
    sessions = SessionStore(database)
    ingestion = IngestionService(settings, datasets, sessions)
    return Services(
        settings=settings,
        database=database,
        datasets=datasets,
        investigations=InvestigationRepository(database),
        events=EventRepository(database),
        sessions=sessions,
        ingestion=ingestion,
        deletion=DatasetDeletion(settings.data_dir, datasets),
        schema=SchemaService(ingestion, SchemaRepository(database)),
        query_worker=QueryWorker(settings.data_dir, datasets),
    )
