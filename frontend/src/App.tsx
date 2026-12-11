import { DatasetOverview } from "./DatasetOverview";
import { useOverview } from "./useOverview";

const connectionLabel = {
  checking: "Checking API",
  connected: "API connected",
  unavailable: "API unavailable",
};

export function App() {
  const { state, connection, load } = useOverview();
  const loading = state.kind === "loading";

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
          {state.kind === "ready" && (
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
            onClick={() => void load(false)}
            type="button"
            disabled={loading}
          >
            Refresh
          </button>
        </header>
        <div className="content">
          <div className="intro">
            <h1>Dataset overview</h1>
            <p>
              Inspect the latest dataset in this session before you start an
              investigation.
            </p>
          </div>
          {state.kind === "loading" && (
            <div className="panel state-panel" role="status">
              {state.sample
                ? "Loading and profiling sample data…"
                : "Loading your dataset overview…"}
            </div>
          )}
          {state.kind === "empty" && (
            <section
              className="panel state-panel"
              aria-labelledby="empty-title"
            >
              <div className="file-icon" aria-hidden="true">
                CSV
              </div>
              <h2 id="empty-title">No dataset in this session</h2>
              <p>
                Load a synthetic sales CSV to explore the schema, missing
                values, and duplicate rows.
              </p>
              <button
                className="primary"
                onClick={() => void load(true)}
                type="button"
              >
                Load sales sample
              </button>
            </section>
          )}
          {state.kind === "error" && (
            <section
              className="panel state-panel error-panel"
              aria-labelledby="error-title"
            >
              <h2 id="error-title">Could not load the overview</h2>
              <p role="alert">{state.message}</p>
              <button
                className="primary"
                onClick={() => void load(false)}
                type="button"
              >
                Try again
              </button>
            </section>
          )}
          {state.kind === "ready" && (
            <DatasetOverview overview={state.overview} />
          )}
        </div>
      </main>
    </div>
  );
}
