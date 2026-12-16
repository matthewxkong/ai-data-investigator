import { Conversation } from "./Conversation";
import { CsvUpload } from "./CsvUpload";
import { DatasetOverview } from "./DatasetOverview";
import { DatasetPicker } from "./DatasetPicker";
import { DatasetPreview } from "./DatasetPreview";
import { useDatasetWorkspace } from "./useDatasetWorkspace";

const connectionLabel = {
  checking: "Checking API",
  connected: "API connected",
  unavailable: "API unavailable",
};

export function App() {
  const workspace = useDatasetWorkspace();
  const {
    datasets,
    selected,
    connection,
    notice,
    inspection,
    operation,
    listError,
    refreshing,
  } = workspace;
  const busy = refreshing || Boolean(operation);

  return (
    <div className="workspace">
      <a className="skip-link" href="#overview">
        Skip to dataset overview
      </a>
      <aside className="sidebar">
        <a className="brand" href="/">
          <span className="brand-mark" aria-hidden="true">
            AI
          </span>
          <span>AI Data Investigator</span>
        </a>
        <nav aria-label="Workspace">
          <a href="#overview">Overview</a>
          {selected && <a href="#conversation">Investigation</a>}
          {selected && <a href="#preview">Data preview</a>}
          {inspection?.kind === "ready" && (
            <>
              <a href="#schema">Schema</a>
              <a href="#quality">Data quality</a>
            </>
          )}
        </nav>
        <div className="connection" role="status">
          <span className={`indicator ${connection}`} aria-hidden="true" />
          {connectionLabel[connection]}
        </div>
      </aside>

      <main id="overview" tabIndex={-1}>
        <header className="toolbar">
          <p>Local workspace</p>
          <button
            className="secondary"
            onClick={() => void workspace.refresh()}
            type="button"
            disabled={busy}
          >
            Refresh
          </button>
        </header>
        <div className="content">
          <div className="intro">
            <h1>Dataset overview</h1>
            <p>Upload, preview, and inspect CSVs in this browser session.</p>
          </div>
          <div className="dataset">
            <CsvUpload
              busy={busy || connection !== "connected" || Boolean(listError)}
              progress={operation?.kind === "upload" ? operation : undefined}
              onUpload={workspace.upload}
              onCancel={workspace.cancelUpload}
              showSample={!selected}
            />
            {notice && (
              <div
                className={`panel dataset-notice${notice.error ? " error-panel" : ""}`}
              >
                <p role={notice.error ? "alert" : "status"}>{notice.message}</p>
                {notice.retryDelete && (
                  <button
                    className="secondary"
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      if (notice.retryDelete)
                        void workspace.remove(notice.retryDelete);
                    }}
                  >
                    Retry cleanup
                  </button>
                )}
              </div>
            )}
            {listError ? (
              <section
                className="panel state-panel error-panel"
                aria-labelledby="list-error-title"
              >
                <h2 id="list-error-title">Could not load the dataset list</h2>
                <p role="alert">{listError}</p>
                <button
                  className="secondary"
                  onClick={() => void workspace.refresh()}
                  type="button"
                >
                  Retry list
                </button>
              </section>
            ) : !selected && refreshing ? (
              <p className="panel state-panel" role="status">
                Loading datasets…
              </p>
            ) : (
              !selected && (
                <section
                  className="panel panel-heading"
                  aria-labelledby="empty-title"
                >
                  <h2 id="empty-title">No dataset in this session</h2>
                  <p>Upload a CSV or try the synthetic sales sample.</p>
                </section>
              )
            )}
            {selected && (
              <>
                <DatasetPicker
                  datasets={datasets}
                  selected={selected}
                  busy={busy}
                  onSelect={workspace.select}
                  onDelete={(dataset) => void workspace.remove(dataset)}
                />
                <Conversation key={selected.id} dataset={selected} />
                {operation?.kind === "delete" && (
                  <p role="status">Deleting dataset…</p>
                )}
                {inspection?.kind === "error" ? (
                  <section
                    className="panel state-panel error-panel"
                    aria-labelledby="error-title"
                  >
                    <h2 id="error-title">Could not load the overview</h2>
                    <p role="alert">{inspection.message}</p>
                    <button
                      className="secondary"
                      onClick={workspace.retryInspection}
                      type="button"
                    >
                      Retry overview
                    </button>
                  </section>
                ) : inspection?.kind === "ready" ? (
                  <DatasetOverview overview={inspection.overview} />
                ) : (
                  <p className="panel state-panel" role="status">
                    Loading the dataset overview…
                  </p>
                )}
                <DatasetPreview
                  key={selected.id}
                  dataset={selected}
                  waiting={!inspection}
                />
              </>
            )}
          </div>
        </div>
      </main>
    </div>
  );
}
