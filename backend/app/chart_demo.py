"""Run three chart examples with the Docker worker and public synthetic sales."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.charts import ChartOutput, select_chart
from app.config import Settings
from app.fixtures.references import PROJECT_ROOT
from app.main import create_app
from app.model_tools.grounding import Unit
from app.model_tools.tools import QueryHandle, SavedResult
from app.query_worker import SelectResult
from app.services import Services
from app.sessions import SESSION_COOKIE

SALES = PROJECT_ROOT / "fixtures" / "generated" / "sales.csv"
QUERIES: dict[str, tuple[str, dict[int, Unit]]] = {
    "bar": (
        "SELECT region, SUM(TRY_CAST(quantity AS BIGINT) * TRY_CAST(unit_price AS DECIMAL(18,2))) "
        "AS revenue_usd FROM data GROUP BY region ORDER BY region",
        {1: "USD"},
    ),
    "line": (
        "SELECT TRY_CAST(order_date AS DATE) AS day, COUNT(*) AS orders FROM data "
        "GROUP BY order_date ORDER BY order_date DESC LIMIT 10",
        {1: "rows"},
    ),
    "scatter": (
        "SELECT TRY_CAST(quantity AS BIGINT) AS quantity, TRY_CAST(unit_price AS DECIMAL(18,2)) "
        "AS price FROM data ORDER BY order_id LIMIT 10",
        {1: "USD"},
    ),
}


def saved_result(sql: str, version: UUID, rows: SelectResult) -> SavedResult:
    return SavedResult(
        sql=sql,
        handle=QueryHandle(
            result_id=uuid4(),
            dataset_version=version,
            column_count=len(rows.columns),
            returned_rows=len(rows.rows),
            truncated=rows.truncated,
        ),
        result=rows,
    )


def demo() -> dict[str, ChartOutput]:
    with TemporaryDirectory(prefix="adi-chart-demo-") as workspace:
        app = create_app(Settings.model_construct(environment="test", data_dir=Path(workspace)))
        services = cast(Services, app.state.services)
        with TestClient(app) as client:
            uploaded = client.post(
                "/api/datasets",
                content=SALES.read_bytes(),
                headers={"Content-Type": "text/csv", "X-Filename": "sales.csv"},
            )
            uploaded.raise_for_status()
            dataset = UUID(uploaded.json()["id"])
            version = UUID(uploaded.json()["version"])
            grant = services.sessions.resolve(client.cookies.get(SESSION_COOKIE))
            assert grant is not None
            charts: dict[str, ChartOutput] = {}
            for expected, (sql, units) in QUERIES.items():
                rows = services.query_worker.select(dataset, session_id=grant.owner_id, sql=sql)
                output = select_chart(saved_result(sql, version, rows), units)
                if output.kind != expected:
                    raise RuntimeError(f"Expected {expected} chart, got {output.kind}.")
                charts[expected] = output
            return charts


if __name__ == "__main__":
    print(
        json.dumps(
            {name: chart.model_dump(mode="json") for name, chart in demo().items()}, indent=2
        )
    )
