import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

const dataset = {
  id: "id/with space",
  version: "v1",
  name: "audited.csv",
  row_count: 4,
  byte_count: 100,
  sha256: "checksum",
  created_at: "2026-02-03T00:00:00Z",
};
const revision = {
  dataset_id: dataset.id,
  dataset_version: dataset.version,
  schema_revision: 2,
};
const schema = {
  ...revision,
  rows_examined: 4,
  columns: [
    {
      original_name: "Order code",
      safe_name: "order_code",
      effective_type: "identifier",
      type_source: "override",
      warnings: [{ code: "clash", message: "Check the column." }],
    },
  ],
};
const profile = {
  ...revision,
  row_count: 4,
  duplicate_row_count: 1,
  columns: [
    {
      safe_name: "order_code",
      null_count: 2,
      distinct_count: 1,
      warnings: ["clash", "missing_values"],
    },
  ],
  warnings: ["duplicate_rows"],
};
const signal = new AbortController().signal;
let vite;
let api;
let DatasetOverview;
let validateCsvFile;
let investigations;
let charts;
let Turn;

class FakeUpload extends EventTarget {
  upload = new EventTarget();
  headers = {};

  open(method, path) {
    this.method = method;
    this.path = path;
  }

  setRequestHeader(name, value) {
    this.headers[name] = value;
  }

  abort() {
    this.dispatchEvent(new Event("abort"));
    this.dispatchEvent(new Event("loadend"));
  }
}

before(async () => {
  vite = await createServer({
    server: { middlewareMode: true, ws: false },
    appType: "custom",
  });
  api = await vite.ssrLoadModule("/src/api.ts");
  investigations = await vite.ssrLoadModule("/src/investigations.ts");
  charts = await vite.ssrLoadModule("/src/chart.ts");
  ({ Turn } = await vite.ssrLoadModule("/src/Conversation.tsx"));
  ({ DatasetOverview } = await vite.ssrLoadModule("/src/DatasetOverview.tsx"));
  ({ validateCsvFile } = await vite.ssrLoadModule("/src/CsvUpload.tsx"));
});
after(async () => {
  await vite?.close();
});

test("recognizes a missing session and keeps other authorization errors visible", async ({
  mock,
}) => {
  let code = "session_required";
  mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(path, "/api/datasets?limit=100&offset=0");
    assert.equal(init.credentials, "same-origin");
    return Response.json(
      { error: { code, message: "Session unavailable." } },
      { status: 401 },
    );
  });
  assert.deepEqual(await api.listDatasets(signal), []);
  code = "unauthorized";
  await assert.rejects(api.listDatasets(signal), {
    status: 401,
    code: "unauthorized",
  });
});

test("lists later pages and rejects a cursor that would repeat a page", async ({
  mock,
}) => {
  let cursor = 100;
  const firstPage = Array.from({ length: 100 }, (_, index) => ({
    ...dataset,
    id: String(index),
  }));
  mock.method(globalThis, "fetch", async (url) => {
    if (url.endsWith("offset=0"))
      return Response.json({ datasets: firstPage, next_offset: cursor });
    assert.ok(url.endsWith("offset=100"));
    return Response.json({ datasets: [dataset], next_offset: null });
  });
  assert.deepEqual(await api.listDatasets(signal), [...firstPage, dataset]);
  cursor = 0;
  await assert.rejects(api.listDatasets(signal), { code: "invalid_response" });
});

test("renders clarification, tool timing and the server answer without local result rows", () => {
  const events = [
    { kind: "awaiting_clarification", prompt: { question: "Gross or net?" } },
    { kind: "clarified", answer: "Net" },
    { kind: "tool_started", tool: "run_sql" },
    { kind: "tool_succeeded", local_result: { rows: [["private row"]] } },
    {
      kind: "finished",
      outcome: { kind: "answer", text: "Verified value: 13 rows." },
      report: {},
    },
  ].map((event, index) => ({
    event,
    created_at: new Date(index * 125).toISOString(),
  }));
  const body = {
    id: "run",
    dataset_id: dataset.id,
    question: "How many?",
    parent_id: null,
    turn: 1,
    status: "completed",
    events,
  };
  const run = investigations.parseRun(body, dataset.id);
  assert.equal(run.canFollowUp, true);
  const html = renderToStaticMarkup(createElement(Turn, { run }));
  assert.match(html, /Gross or net\?/);
  assert.match(html, /Net/);
  assert.match(html, /run_sql.*125 ms/);
  assert.match(html, /Verified value: 13 rows/);
  assert.doesNotMatch(html, /private row/);
  assert.throws(() => investigations.parseRun(body, "another dataset"), {
    code: "invalid_response",
  });
});

function chartFixture(kind) {
  const labels = {
    bar: ["West", "East"],
    line: ["2026-02-02", "2026-02-01"],
    scatter: [5, 9],
  };
  const rows = labels[kind].map((x, i) => [x, String(i + 1) + ".50"]);
  const result = {
    id: "result/42",
    version: "version-1",
    columns: ["key", "sales"],
    rows,
    truncated: false,
    execution: { requested_limit: 2 },
  };
  const spec = {
    schema_version: 1,
    kind,
    source: {
      result_id: result.id,
      dataset_version: result.version,
      result_truncated: false,
      requested_limit: 2,
    },
    x: {
      column: 0,
      label: "key",
      scale: { bar: "category", line: "date", scatter: "linear" }[kind],
      unit: "unspecified",
    },
    y: { column: 1, label: "sales", scale: "linear", unit: "USD" },
    points: rows.map(([x, y], source_row) => ({ x, y: Number(y), source_row })),
    zero_baseline: true,
  };
  if (kind === "line") spec.points.reverse();
  return { result, spec };
}

test("keeps point identities across category, sorted date, and numeric axes", () => {
  for (const kind of ["bar", "line", "scatter"]) {
    const { result, spec } = chartFixture(kind);
    const parsed = charts.parseChart(spec, result);
    const trace = charts.plotData(parsed);
    assert.equal(charts.axisTitle(parsed.y), "sales (USD)");
    assert.deepEqual(trace.customdata, kind === "line" ? [2, 1] : [1, 2]);
    assert.equal(trace.type, kind === "bar" ? "bar" : "scatter");
    if (kind === "scatter") assert.equal(trace.mode, "markers");
    if (kind === "line") assert.equal(trace.mode, "lines+markers");
  }
});

test("rejects mismatched sources, unsafe labels and altered chart points", () => {
  for (const change of [
    (spec) => {
      spec.source.result_id = "another";
    },
    (spec) => {
      spec.source.dataset_version = "old";
    },
    (spec) => {
      spec.source.requested_limit = 4;
    },
    (spec) => {
      spec.points[0].y = 99;
    },
    (spec) => {
      spec.points[1].source_row = 0;
    },
    (spec) => {
      spec.x.label = "<a>key</a>";
    },
    (spec) => {
      spec.zero_baseline = false;
    },
    (spec) => {
      spec.points.pop();
    },
  ]) {
    const { result, spec } = chartFixture("bar");
    change(spec);
    assert.throws(() => charts.parseChart(spec, result), /saved result/);
  }
});

test("requests a chart for the selected turn and explains table fallback", async ({
  mock,
}) => {
  const { result, spec } = chartFixture("bar");
  mock.method(globalThis, "fetch", async (url, init) => {
    assert.equal(url, "/api/investigations/run%201/evidence/result%2F42/chart");
    assert.equal(init.credentials, "same-origin");
    return Response.json({ ...spec, kind: "table", reason: "point_limit" });
  });
  const fallback = await charts.readChart("run 1", result, signal);
  assert.equal(fallback.kind, "table");
  assert.match(fallback.message, /40 points/);
});

function evidenceFixture() {
  const handle = {
    tool: "run_sql",
    result_id: "result-42",
    dataset_version: dataset.version,
    column_count: 2,
    returned_rows: 11,
    truncated: false,
  };
  const rows = Array.from({ length: 11 }, (_, index) => [
    "West",
    String(index) + ".50",
  ]);
  const result = {
    columns: ["region", "total"],
    rows,
    truncated: false,
    execution: {
      statement:
        "SELECT region, SUM(amount) AS total FROM data WHERE region = ? GROUP BY region",
      parameters: ["West"],
      where: "region = ?",
      where_parameter_count: 1,
      requested_limit: null,
    },
  };
  const saved = {
    handle,
    sql: "SELECT region, SUM(amount) AS total FROM data WHERE region = 'West' GROUP BY region",
    result,
  };
  const finding = {
    result_id: handle.result_id,
    dataset_version: dataset.version,
    row: 10,
    column: 1,
    measure: "total",
    value: "10.50",
    unit: "USD",
    groups: [{ column: "region", label: "West" }],
    filtered: true,
    limitations: [],
  };
  const finished = {
    kind: "finished",
    outcome: { kind: "answer", text: "Verified value: 10.50 USD." },
    evidence: [handle.result_id],
    metric_context: "Amounts are in USD.",
    report: { findings: [finding], limitations: ["non_causal"] },
  };
  const events = [
    { kind: "tool_succeeded", output: { ...handle }, local_result: saved },
    finished,
  ].map((event) => ({ event, created_at: dataset.created_at }));
  function render(version = dataset.version) {
    const run = investigations.parseRun(
      {
        id: "turn",
        dataset_id: dataset.id,
        parent_id: null,
        turn: 1,
        status: "completed",
        question: "Total?",
        events,
      },
      dataset.id,
    );
    return renderToStaticMarkup(createElement(Turn, { run, version }));
  }
  return { render, result, handle, finding, finished, events };
}

test("links a finding beyond the preview to the exact saved cell and execution receipt", () => {
  const html = evidenceFixture().render();
  const target = html.match(/href="#([^"]+)"/)[1];
  assert.ok(target.endsWith("result-42"));
  assert.ok(
    html.includes('id="' + target + '" tabindex="-1"><mark>10.50</mark>'),
  );
  assert.match(html, /View row 11, column 2/);
  assert.match(html, /Executed SQL/);
  assert.match(html, /Amounts are in USD/);
  assert.match(html, /Filter parameters/);
  assert.match(html, /cannot establish causation/);
});

test("keeps the original digits of large investigation values", async ({
  mock,
}) => {
  mock.method(
    globalThis,
    "fetch",
    async () => new Response('{"rows":[[9007199254740993]]}'),
  );
  const result = await api.request("/investigations/turn", signal);
  assert.equal(result.rows[0][0], "9007199254740993");
});

test("prevents stale, mismatched, or missing evidence from producing a link", () => {
  for (const change of [
    (fixture) => {
      fixture.finding.result_id = "other";
    },
    (fixture) => {
      fixture.finished.evidence = [];
    },
    (fixture) => {
      fixture.finding.dataset_version = "old";
    },
    (fixture) => {
      fixture.finding.row = 11;
    },
    (fixture) => {
      fixture.finding.value = "9.50";
    },
    (fixture) => {
      fixture.handle.result_id = "other";
    },
    (fixture) => {
      fixture.events.shift();
    },
  ]) {
    const fixture = evidenceFixture();
    change(fixture);
    const html = fixture.render();
    assert.match(html, /could not be matched/);
    assert.doesNotMatch(html, /Copy SQL|Download result|<mark>/);
  }
  assert.match(evidenceFixture().render("old"), /could not be matched/);
});

test("distinguishes missing receipts, null cells, truncation, and empty results", () => {
  const { render, result, handle, finding, events } = evidenceFixture();
  result.execution = null;
  result.rows[10][1] = null;
  finding.value = null;
  finding.limitations = ["null_value"];
  assert.match(render(), /Proposed SQL/);
  assert.match(render(), /<mark><em>NULL<\/em><\/mark>/);
  result.truncated = handle.truncated = events[0].event.output.truncated = true;
  assert.match(render(), /Truncated result/);
  result.truncated =
    handle.truncated =
    events[0].event.output.truncated =
      false;
  result.rows = [];
  handle.returned_rows = events[0].event.output.returned_rows = 0;
  finding.row = finding.column = null;
  assert.match(render(), /View empty result/);
});

test("uses background requests for questions and replies and recovers from polling errors", async ({
  mock,
}) => {
  const body = {
    id: "run",
    dataset_id: dataset.id,
    question: "Which month?",
    parent_id: null,
    turn: 1,
    status: "awaiting_clarification",
    events: [],
  };
  let polls = 0;
  mock.method(globalThis, "fetch", async (url, init) => {
    if (init.method === "POST") {
      if (url.endsWith("/cancel"))
        return Response.json({ ...body, status: "cancelled" });
      assert.equal(init.headers.Prefer, "respond-async");
      if (url.endsWith("/clarification")) {
        assert.deepEqual(JSON.parse(init.body), { answer: "May" });
        return Response.json({ ...body, status: "running" }, { status: 202 });
      }
      assert.deepEqual(JSON.parse(init.body), {
        dataset_id: dataset.id,
        question: body.question,
        share_with_model: true,
      });
      return Response.json(body, { status: 202 });
    }
    assert.equal(url, "/api/investigations/run");
    if (++polls === 1)
      return Response.json(
        { error: { code: "busy", message: "Try later" } },
        { status: 503 },
      );
    return Response.json({ ...body, status: "running" });
  });
  const paused = await investigations.submitTurn(
    dataset.id,
    body.question,
    undefined,
    signal,
  );
  const running = await investigations.submitTurn(
    dataset.id,
    "May",
    paused,
    signal,
  );
  assert.equal(running.status, "running");
  await assert.rejects(investigations.readRun(dataset.id, "run", signal), {
    code: "busy",
  });
  assert.equal(
    (await investigations.readRun(dataset.id, "run", signal)).status,
    "running",
  );
  assert.equal(
    (await investigations.cancelRun(dataset.id, "run", signal)).status,
    "cancelled",
  );
});

test("validates local file type, name, emptiness, and size", () => {
  assert.equal(
    validateCsvFile({ name: "revenue.CSV", size: 25_000_000 }),
    undefined,
  );
  assert.match(
    validateCsvFile({ name: "revenue.xlsx", size: 12 }),
    /extension/,
  );
  assert.match(
    validateCsvFile({ name: "report/path.csv", size: 12 }),
    /filename/,
  );
  assert.match(validateCsvFile({ name: "revenue.csv", size: 0 }), /empty/);
  assert.match(
    validateCsvFile({ name: "revenue.csv", size: 25_000_001 }),
    /25 MB/,
  );
});

test("uploads raw CSV, reports bytes sent, and supports cancellation", async ({
  mock,
}) => {
  const original = Object.getOwnPropertyDescriptor(
    globalThis,
    "XMLHttpRequest",
  );
  const file = new File(["Region,Sales\nWest,1\n"], "caf\u00e9 sales.csv");
  let pending;
  class Upload extends FakeUpload {
    send(body) {
      assert.equal(this.path, "/api/datasets");
      assert.equal(this.method, "POST");
      assert.deepEqual(this.headers, {
        "Content-Type": "text/csv",
        "X-Filename": "caf%C3%A9%20sales.csv",
      });
      assert.equal(body, file);
      pending = this;
    }
  }
  Object.defineProperty(globalThis, "XMLHttpRequest", {
    configurable: true,
    value: Upload,
  });
  try {
    const report = mock.fn();
    const result = api.uploadCsv(file, signal, report);
    const progress = new Event("progress");
    Object.defineProperty(progress, "loaded", { value: 4 });
    pending.upload.dispatchEvent(progress);
    pending.upload.dispatchEvent(new Event("load"));
    pending.status = 201;
    pending.response = dataset;
    pending.dispatchEvent(new Event("load"));
    pending.dispatchEvent(new Event("loadend"));
    assert.deepEqual(await result, dataset);
    assert.deepEqual(
      report.mock.calls.map((call) => call.arguments[0]),
      [4, file.size],
    );

    const controller = new AbortController();
    const canceled = api.uploadCsv(file, controller.signal, report);
    controller.abort();
    await assert.rejects(canceled, { name: "AbortError" });

    const rejected = api.uploadCsv(file, signal, report);
    pending.status = 413;
    pending.response = {
      error: { code: "upload_too_large", message: "File too large." },
    };
    pending.dispatchEvent(new Event("load"));
    pending.dispatchEvent(new Event("loadend"));
    await assert.rejects(rejected, { status: 413, message: "File too large." });
  } finally {
    if (original) Object.defineProperty(globalThis, "XMLHttpRequest", original);
    else delete globalThis.XMLHttpRequest;
  }
});

test("validates paginated preview shapes and sends a same-origin delete", async ({
  mock,
}) => {
  const selected = { ...dataset, row_count: 12 };
  const preview = {
    dataset_id: dataset.id,
    dataset_version: dataset.version,
    columns: [{ original_name: "Order code", safe_name: "order_code" }],
    offset: 10,
    next_offset: null,
    row_count: 12,
    rows: [
      [{ value: null, truncated: false }],
      [{ value: "Long cell", truncated: true }],
    ],
  };
  mock.method(globalThis, "fetch", async (path, init) => {
    assert.equal(init.credentials, "same-origin");
    if (init.method === "DELETE") {
      assert.equal(path, "/api/datasets/id%2Fwith%20space");
      return new Response(null, { status: 204 });
    }
    assert.equal(
      path,
      "/api/datasets/id%2Fwith%20space/preview?limit=10&offset=10",
    );
    return Response.json(preview);
  });
  const page = await api.previewDataset(selected, 10, signal);
  assert.deepEqual(page.rows, preview.rows);
  assert.equal(page.next_offset, null);
  preview.dataset_version = "other";
  await assert.rejects(api.previewDataset(selected, 10, signal), {
    code: "invalid_response",
  });
  await api.deleteDataset(selected, signal);
});

test("loads and renders a consistent schema and profile, then rejects a changed revision", async ({
  mock,
}) => {
  let schemaRevision = 2;
  let schemaWasRead = false;
  mock.method(globalThis, "fetch", async (path) => {
    switch (path) {
      case "/api/datasets/id%2Fwith%20space/schema": {
        const response = Response.json(schema);
        const read = response.json.bind(response);
        mock.method(response, "json", async () => {
          const body = await read();
          schemaWasRead = true;
          return body;
        });
        return response;
      }
      case "/api/datasets/id%2Fwith%20space/profile":
        assert.equal(schemaWasRead, true);
        schemaWasRead = false;
        return Response.json({ ...profile, schema_revision: schemaRevision });
      default:
        assert.fail(`Unexpected request ${path}`);
    }
  });
  const overview = await api.inspectDataset(dataset, signal);
  const html = renderToStaticMarkup(
    createElement(DatasetOverview, { overview }),
  );
  assert.match(html, /audited\.csv/);
  assert.match(html, /Order code<code>order_code<\/code>/);
  assert.match(html, />Override<\/span>/);
  assert.match(html, /<dt>Missing cells<\/dt><dd>2<span>/);
  assert.match(html, /<dt>Duplicate rows<\/dt><dd>1<span>/);
  assert.match(html, /<meter[^>]+value="0.5"/);
  assert.equal(html.match(/Check the column\./g)?.length, 1);
  assert.match(html, /Some source rows are identical\./);
  assert.match(html, /Some rows have no value\./);
  assert.doesNotMatch(html, /clash|missing_values|duplicate_rows/);
  schemaRevision = 3;
  await assert.rejects(api.inspectDataset(dataset, signal), {
    code: "invalid_response",
  });
});

test("renders an empty data-quality state for a valid profile without warnings", () => {
  const overview = {
    dataset,
    schema: [{ ...schema.columns[0], warnings: [] }],
    profile: [{ ...profile.columns[0], warnings: [] }],
    warnings: [],
    duplicates: 0,
  };
  const html = renderToStaticMarkup(
    createElement(DatasetOverview, { overview }),
  );
  assert.match(html, /No warnings reported\./);
  assert.match(html, /<dt>Duplicate rows<\/dt><dd>0<span>/);
});
