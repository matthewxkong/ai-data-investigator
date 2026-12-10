"""Run five published development questions through the live investigation API."""

import argparse
import hashlib
import json
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from app.baseline.execution import FIXTURE_ROOT
from app.config import Settings
from app.errors import ApiError
from app.fixtures.references import ReferenceCase, load_development_suite
from app.investigation_routes import InvestigationResponse
from app.main import create_app
from app.model_tools.contracts import ModelAnswer
from app.model_tools.disclosure import FIXTURE_METRICS
from app.model_tools.events import Finished, Stopped, ToolSucceeded
from app.model_tools.openai import configured_provider

CASE_IDS = {
    "dev_sales_count",
    "dev_sales_revenue",
    "dev_sales_regions",
    "dev_ticket_priorities",
    "dev_ticket_unresolved",
}


def normalized(value: object) -> str | Decimal:
    if isinstance(value, (int, float, str)) and not isinstance(value, bool):
        try:
            number = Decimal(str(value))
            if number.is_finite():
                return number
        except InvalidOperation:
            pass
    return str(value)


def assess(case: ReferenceCase, investigation: InvestigationResponse) -> dict[str, object]:
    events = [record.event for record in investigation.events]
    if not events:
        return {"case": case.id, "evidence_matches": False, "status": "no_events"}
    terminal = events[-1]
    if not isinstance(terminal, Finished) or not isinstance(terminal.outcome, ModelAnswer):
        code = terminal.code if isinstance(terminal, Stopped) else terminal.kind
        return {"case": case.id, "evidence_matches": False, "status": code}
    results = []
    matched = False
    expected = Counter(tuple(normalized(value) for value in row) for row in case.expected_rows)
    for event in events:
        if not isinstance(event, ToolSucceeded) or event.local_result is None:
            continue
        saved = event.local_result
        if saved.handle.result_id not in terminal.evidence:
            continue
        actual = Counter(tuple(normalized(value) for value in row) for row in saved.result.rows)
        reported = (
            {
                (finding.row, finding.column)
                for finding in terminal.report.findings
                if finding.result_id == saved.handle.result_id
            }
            if terminal.report
            else set()
        )
        numeric_cells = {
            (row_index, column_index)
            for row_index, row in enumerate(saved.result.rows)
            for column_index, value in enumerate(row)
            if isinstance(normalized(value), Decimal)
        }
        matched = matched or (
            not saved.result.truncated and actual == expected and numeric_cells <= reported
        )
        results.append(saved.model_dump(mode="json"))
    return {
        "case": case.id,
        "evidence_matches": matched,
        "status": "answered",
        "answer_for_manual_review": terminal.outcome.text,
        "findings": terminal.report.model_dump(mode="json") if terminal.report else None,
        "expected_rows": case.expected_rows,
        "evidence": results,
    }


def run(settings: Settings, cases: list[ReferenceCase]) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    with TemporaryDirectory(prefix="adi-live-") as workspace:
        app = create_app(settings.model_copy(update={"data_dir": Path(workspace)}))
        with TestClient(app) as client:
            imports: dict[str, str] = {}
            for case in cases:
                if case.dataset not in imports:
                    fixture = (FIXTURE_ROOT / f"{case.dataset}.csv").read_bytes()
                    if hashlib.sha256(fixture).hexdigest() not in FIXTURE_METRICS:
                        raise ValueError("Only verified public development fixtures are supported.")
                    uploaded = client.post(
                        "/api/datasets",
                        content=fixture,
                        headers={"content-type": "text/csv", "x-filename": f"{case.dataset}.csv"},
                    )
                    uploaded.raise_for_status()
                    imports[case.dataset] = str(uploaded.json()["id"])
                response = client.post(
                    "/api/investigations",
                    json={
                        "dataset_id": imports[case.dataset],
                        "question": case.question,
                        "share_with_model": True,
                    },
                )
                if response.status_code != 201:
                    results.append(
                        {
                            "case": case.id,
                            "evidence_matches": False,
                            "status": f"http_{response.status_code}",
                        }
                    )
                    continue
                investigation = InvestigationResponse.model_validate_json(response.content)
                results.append(assess(case, investigation))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-live", action="store_true", help="permit paid model requests")
    options = parser.parse_args()
    cases = [case for case in load_development_suite().cases if case.id in CASE_IDS]
    if {case.id for case in cases} != CASE_IDS:
        parser.error("The expected benchmark cases could not be loaded.")
    if not options.run_live:
        for case in cases:
            print(f"{case.id}: {case.question}")
        return 0
    settings = Settings()
    try:
        configured_provider(settings)
    except ApiError as error:
        parser.error(error.message)
    results = run(settings, cases)
    print(json.dumps({"model": settings.model_name, "cases": results}, indent=2))
    return 0 if all(result["evidence_matches"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
