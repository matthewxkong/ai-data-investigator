import type { Overview } from "./api";

const number = new Intl.NumberFormat();
const percent = new Intl.NumberFormat(undefined, {
  style: "percent",
  maximumFractionDigits: 1,
});
const date = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const compact = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });
const profileWarningLabels = new Map([
  ["duplicate_rows", "Some source rows are identical."],
  ["missing_values", "Some rows have no value."],
  ["binary_float_summary", "Numeric summaries use floating-point arithmetic."],
  [
    "numeric_values_excluded",
    "Some values were excluded from the numeric summary.",
  ],
  [
    "numeric_aggregate_overflow",
    "Some numeric summary values exceeded the supported range.",
  ],
]);

function size(bytes: number) {
  if (bytes >= 1024 * 1024)
    return `${compact.format(bytes / (1024 * 1024))} MiB`;
  if (bytes >= 1024) return `${compact.format(bytes / 1024)} KiB`;
  return `${number.format(bytes)} B`;
}

export function DatasetOverview({ overview }: { overview: Overview }) {
  const { dataset, schema, profile, duplicates } = overview;
  const profileByField = new Map(
    profile.map((column) => [column.safe_name, column]),
  );
  const missing = profile.reduce(
    (total, column) => total + column.null_count,
    0,
  );
  const cells = dataset.row_count * schema.length;
  const warnings = new Set(
    overview.warnings.map((code) => profileWarningLabels.get(code) ?? code),
  );
  for (const column of schema) {
    for (const { message } of column.warnings) {
      warnings.add(`${column.original_name}: ${message}`);
    }
    for (const code of profileByField.get(column.safe_name)?.warnings ?? []) {
      if (column.warnings.some((warning) => warning.code === code)) continue;
      warnings.add(
        `${column.original_name}: ${profileWarningLabels.get(code) ?? code}`,
      );
    }
  }
  const warningList = [...warnings];

  return (
    <div className="dataset">
      <section className="dataset-card panel" aria-labelledby="dataset-name">
        <div className="dataset-identity">
          <div className="file-icon" aria-hidden="true">
            CSV
          </div>
          <div>
            <h2 id="dataset-name">{dataset.name}</h2>
            <p>
              Version <code>{dataset.version}</code>
            </p>
          </div>
        </div>
        <dl className="dataset-meta">
          <div>
            <dt>Source size</dt>
            <dd>{size(dataset.byte_count)}</dd>
          </div>
          <div>
            <dt>Added</dt>
            <dd>
              <time dateTime={dataset.created_at}>
                {date.format(new Date(dataset.created_at))}
              </time>
            </dd>
          </div>
        </dl>
      </section>

      <dl className="metrics" aria-label="Dataset totals">
        <div className="panel">
          <dt>Rows</dt>
          <dd>{number.format(dataset.row_count)}</dd>
        </div>
        <div className="panel">
          <dt>Columns</dt>
          <dd>{number.format(schema.length)}</dd>
        </div>
        <div className="panel">
          <dt>Missing cells</dt>
          <dd>
            {number.format(missing)}
            <span>
              {percent.format(cells ? missing / cells : 0)} of all cells
            </span>
          </dd>
        </div>
        <div className="panel">
          <dt>Duplicate rows</dt>
          <dd>
            {number.format(duplicates)}
            <span>Repeats beyond the first</span>
          </dd>
        </div>
      </dl>

      <section className="panel" id="schema" aria-labelledby="schema-title">
        <div className="panel-heading">
          <h2 id="schema-title">Schema</h2>
          <p>Column names, detected types, and counts used in analysis.</p>
        </div>
        <div
          className="table-scroll"
          role="region"
          aria-label="Dataset schema table"
          tabIndex={0}
        >
          <table>
            <thead>
              <tr>
                <th scope="col">Column</th>
                <th scope="col">Type</th>
                <th scope="col" className="numeric">
                  Distinct values
                </th>
                <th scope="col" className="numeric">
                  Missing
                </th>
              </tr>
            </thead>
            <tbody>
              {schema.map((column) => {
                const stats = profileByField.get(column.safe_name);
                const missingCount = stats?.null_count ?? 0;
                const missingShare = dataset.row_count
                  ? missingCount / dataset.row_count
                  : 0;
                return (
                  <tr key={column.safe_name}>
                    <th scope="row">
                      {column.original_name}
                      {column.original_name !== column.safe_name && (
                        <code>{column.safe_name}</code>
                      )}
                    </th>
                    <td>
                      <span className="field-type">
                        {column.effective_type}
                      </span>
                      {column.type_source === "override" && (
                        <span className="override">Override</span>
                      )}
                    </td>
                    <td className="numeric">
                      {number.format(stats?.distinct_count ?? 0)}
                    </td>
                    <td className="numeric">
                      <div className="missing-value">
                        <meter
                          aria-label={`Missing share for ${column.original_name}`}
                          aria-valuetext={percent.format(missingShare)}
                          value={missingShare}
                        />
                        {number.format(missingCount)}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>

      <section
        className="panel quality"
        id="quality"
        aria-labelledby="quality-title"
      >
        <div className="panel-heading">
          <h2 id="quality-title">Data quality</h2>
          <p>Warnings from schema detection and dataset profiling.</p>
        </div>
        {warningList.length === 0 ? (
          <p className="quality-message">No warnings reported.</p>
        ) : (
          <>
            <ul className="quality-warnings">
              {warningList.slice(0, 8).map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
            {warningList.length > 8 && (
              <details>
                <summary>
                  Show {number.format(warningList.length - 8)} more
                </summary>
                <ul className="quality-warnings">
                  {warningList.slice(8).map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
      </section>
    </div>
  );
}
