import { useEffect, useState } from "react";
import {
  ApiError,
  type Dataset,
  PREVIEW_PAGE_SIZE,
  type PreviewPage,
  previewDataset,
} from "./api";

const number = new Intl.NumberFormat();

type PreviewResult =
  | { dataset: Dataset; offset: number; page: PreviewPage }
  | { dataset: Dataset; offset: number; error: string };

export function DatasetPreview({
  dataset,
  waiting,
}: {
  dataset: Dataset;
  waiting: boolean;
}) {
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<PreviewResult>();
  const current =
    result?.dataset === dataset && result.offset === offset
      ? result
      : undefined;
  const page = current && "page" in current ? current.page : undefined;
  const error = current && "error" in current ? current.error : undefined;

  useEffect(() => {
    if (waiting) return;
    const controller = new AbortController();
    const { signal } = controller;
    previewDataset(dataset, offset, signal).then(
      (page) => {
        if (!signal.aborted) setResult({ dataset, offset, page });
      },
      (error) => {
        if (!signal.aborted)
          setResult({
            dataset,
            offset,
            error:
              error instanceof ApiError
                ? error.message
                : "The preview could not load.",
          });
      },
    );
    return () => controller.abort();
  }, [dataset, offset, attempt, waiting]);

  return (
    <section
      id="preview"
      className="panel preview-panel"
      aria-labelledby="preview-title"
    >
      <div className="panel-heading">
        <h2 id="preview-title">Data preview</h2>
        {page && page.rows.length > 0 ? (
          <p role="status">
            Rows {number.format(page.offset + 1)}–
            {number.format(page.offset + page.rows.length)} of{" "}
            {number.format(dataset.row_count)}
          </p>
        ) : page ? (
          <p>No rows to preview.</p>
        ) : error ? (
          <p role="alert" className="action-error">
            {error}
          </p>
        ) : (
          <p role="status">Loading preview…</p>
        )}
      </div>
      {page && page.rows.length > 0 && (
        <div
          className="table-scroll"
          role="region"
          aria-label="Source rows"
          tabIndex={0}
        >
          <table>
            <thead>
              <tr>
                <th scope="col">Row</th>
                {page.columns.map((column) => (
                  <th key={column.safe_name} scope="col">
                    {column.original_name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {page.rows.map((row, index) => {
                const position = page.offset + index + 1;
                return (
                  <tr key={position}>
                    <th scope="row">{number.format(position)}</th>
                    {row.map((cell, field) => (
                      <td key={page.columns[field].safe_name}>
                        {cell.value === null ? (
                          <span className="missing-cell">Missing</span>
                        ) : (
                          cell.value
                        )}
                        {cell.truncated && (
                          <span className="truncated-cell"> (truncated)</span>
                        )}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="preview-actions">
        <button
          type="button"
          className="secondary"
          disabled={offset === 0}
          onClick={() => setOffset(Math.max(0, offset - PREVIEW_PAGE_SIZE))}
        >
          Previous rows
        </button>
        <button
          type="button"
          className="secondary"
          disabled={page?.next_offset == null}
          onClick={() => {
            if (page?.next_offset != null) setOffset(page.next_offset);
          }}
        >
          Next rows
        </button>
        {error && (
          <button
            type="button"
            className="secondary"
            onClick={() => {
              setResult(undefined);
              setAttempt((value) => value + 1);
            }}
          >
            Retry preview
          </button>
        )}
      </div>
    </section>
  );
}
