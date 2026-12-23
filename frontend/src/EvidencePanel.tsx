import { Fragment, useCallback, useId, useState } from "react";
import type { Citation, Result } from "./evidence";
import { ResultChart } from "./ResultChart";

const limitations = new Map([
  [
    "non_causal",
    "These results describe the data and cannot establish causation.",
  ],
  ["results_omitted", "The answer excludes incomplete query results."],
  ["query_limit", "The query limits the number of rows returned."],
  ["null_value", "The cited measure has no numeric value."],
  [
    "unit_unspecified",
    "The source does not establish a unit for this measure.",
  ],
]);

function Query({ result }: { result: Result }) {
  const [message, setMessage] = useState("");
  const receipt = result.execution;
  const sql = receipt?.statement ?? result.proposal;
  async function copy() {
    try {
      await navigator.clipboard.writeText(sql);
      setMessage("SQL copied.");
    } catch {
      setMessage("Copy unavailable. Select the SQL above to copy it manually.");
    }
  }
  return (
    <details className="query">
      <summary>{receipt ? "Executed SQL" : "Proposed SQL"}</summary>
      {!receipt && <p>Execution details were not recorded for this result.</p>}
      <pre tabIndex={0}>
        <code>{sql}</code>
      </pre>
      <button type="button" className="secondary" onClick={() => void copy()}>
        Copy SQL
      </button>
      <span role="status">{message}</span>
      {receipt && (
        <>
          <p>Bound parameters in order</p>
          <pre tabIndex={0}>{JSON.stringify(receipt.parameters)}</pre>
          {receipt.statement !== result.proposal && (
            <>
              <p>Original proposal</p>
              <pre tabIndex={0}>
                <code>{result.proposal}</code>
              </pre>
            </>
          )}
        </>
      )}
    </details>
  );
}

export function downloadResult(result: Result) {
  const blob = new Blob(
    [
      JSON.stringify(
        {
          result_id: result.id,
          dataset_version: result.version,
          columns: result.columns,
          rows: result.rows,
          truncated: result.truncated,
        },
        null,
        2,
      ),
    ],
    { type: "application/json" },
  );
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "result-" + result.id + ".json";
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function ResultView({
  result,
  runId,
  citation,
}: {
  result: Result;
  runId: string;
  citation?: Citation;
}) {
  const target = useId() + "-" + result.id;
  const row = citation?.row;
  const column = citation?.column;
  const [chart, setChart] = useState(false);
  const [reason, setReason] = useState<string>();
  const showTable = useCallback((message?: string) => {
    setChart(false);
    setReason(message);
  }, []);
  return (
    <>
      <div className="result-switch" role="group" aria-label="Result view">
        <button
          className="secondary"
          type="button"
          aria-pressed={!chart}
          onClick={() => showTable()}
        >
          Table
        </button>
        <button
          className="secondary"
          type="button"
          aria-pressed={chart}
          onClick={() => {
            setReason(undefined);
            setChart(true);
          }}
        >
          Chart
        </button>
      </div>
      {reason && <p role="status">{reason}</p>}
      {chart ? (
        <ResultChart runId={runId} result={result} onTable={showTable} />
      ) : (
        <>
          {citation && (
            <a href={"#" + target}>
              {row != null && column != null
                ? `View row ${row + 1}, column ${column + 1} (${result.columns[column]})`
                : "View empty result"}
            </a>
          )}
          {result.truncated && (
            <p className="action-error">
              Truncated result. Only the saved rows are shown and downloaded.
            </p>
          )}
          {result.rows.length === 0 ? (
            <p id={target} tabIndex={-1}>
              No matching rows.
            </p>
          ) : (
            <div
              className="table-scroll"
              role="region"
              aria-label="Saved SQL result"
              tabIndex={0}
            >
              <table>
                <caption>
                  {result.rows.length} saved{" "}
                  {result.rows.length === 1 ? "row" : "rows"}
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Row</th>
                    {result.columns.map((name, i) => (
                      <th scope="col" key={i}>
                        {name}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.rows.map((cells, i) => (
                    <tr key={i}>
                      <th scope="row">{i + 1}</th>
                      {cells.map((value, j) => {
                        const cited = row === i && column === j;
                        const content =
                          value === null ? <em>NULL</em> : String(value);
                        return (
                          <td
                            key={j}
                            id={cited ? target : undefined}
                            tabIndex={cited ? -1 : undefined}
                          >
                            {cited ? <mark>{content}</mark> : content}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
      <button
        type="button"
        className="secondary"
        onClick={() => downloadResult(result)}
      >
        Download result (JSON)
      </button>
    </>
  );
}

function Finding({
  citation,
  number,
  runId,
}: {
  citation: Citation;
  number: number;
  runId: string;
}) {
  const { result, row, measure, unit, value, groups, filtered } = citation;
  const receipt = result.execution;
  return (
    <details className="finding">
      <summary>
        Finding {number} ·{" "}
        {row === null
          ? "No matching rows"
          : [measure, value ?? "NULL", unit].filter(Boolean).join(" · ")}
      </summary>
      <div className="finding-content">
        <dl>
          <dt>Dataset version</dt>
          <dd>
            <code>{result.version}</code>
          </dd>
          <dt>Result ID</dt>
          <dd>
            <code>{result.id}</code>
          </dd>
          <dt>Metric definition</dt>
          <dd>
            {citation.metricContext ||
              "No separate definition recorded. See the SQL expression for this measure."}
          </dd>
          {groups.map(({ column, label }, i) => (
            <Fragment key={i}>
              <dt>{column}</dt>
              <dd>{label ?? "NULL"}</dd>
            </Fragment>
          ))}
          <dt>Filter</dt>
          <dd>
            {receipt?.where ? (
              <code>{receipt.where}</code>
            ) : filtered ? (
              "Applied. See SQL for details."
            ) : (
              "None"
            )}
          </dd>
          {receipt && receipt.where_parameter_count > 0 && (
            <>
              <dt>Filter parameters</dt>
              <dd>
                <code>
                  {JSON.stringify(
                    receipt.parameters.slice(-receipt.where_parameter_count),
                  )}
                </code>
              </dd>
            </>
          )}
          {receipt?.requested_limit != null && (
            <>
              <dt>Requested row limit</dt>
              <dd>{receipt.requested_limit}</dd>
            </>
          )}
        </dl>
        <Query result={result} />
        {citation.limitations.length > 0 && (
          <ul aria-label="Answer limitations">
            {citation.limitations.map((code) => (
              <li key={code}>
                {limitations.get(code) ?? code.replaceAll("_", " ")}
              </li>
            ))}
          </ul>
        )}
        <ResultView runId={runId} result={result} citation={citation} />
      </div>
    </details>
  );
}

export function EvidencePanel({
  runId,
  additionalResults,
  findings,
  version,
}: {
  runId: string;
  additionalResults: Result[];
  findings: (Citation | null)[];
  version: string;
}) {
  return (
    <section className="evidence" aria-label="Answer evidence">
      <h3>Answer evidence</h3>
      {!findings.length && <p>This answer has no saved evidence references.</p>}
      {findings.map((citation, index) =>
        citation && citation.result.version === version ? (
          <Finding
            key={index}
            runId={runId}
            citation={citation}
            number={index + 1}
          />
        ) : (
          <p className="action-error" key={index}>
            Finding {index + 1} could not be matched to a saved result for this
            dataset version.
          </p>
        ),
      )}
      {additionalResults.some((result) => result.version === version) && (
        <>
          <h3>Additional query results</h3>
          <p>
            These queries ran during this turn. The answer cites the findings
            above.
          </p>
          {additionalResults
            .filter((result) => result.version === version)
            .map((result) => (
              <details className="finding" key={result.id}>
                <summary>
                  {result.columns.join(" · ")} ({result.rows.length} rows)
                </summary>
                <div className="finding-content">
                  <p>
                    Dataset version <code>{result.version}</code>
                  </p>
                  <p>
                    Result ID <code>{result.id}</code>
                  </p>
                  <Query result={result} />
                  <ResultView runId={runId} result={result} />
                </div>
              </details>
            ))}
        </>
      )}
    </section>
  );
}
