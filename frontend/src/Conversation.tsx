import { useEffect, useRef, useState } from "react";
import { ApiError, type Dataset } from "./api";
import { EvidencePanel } from "./EvidencePanel";
import {
  cancelRun,
  type Run,
  readRun,
  recentThread,
  statuses,
  submitTurn,
} from "./investigations";

const examples = [
  "How many rows are there?",
  "Which columns have missing values?",
];
function errorText(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : "The investigation could not be loaded.";
}

export function Turn({ run, version }: { run: Run; version: string }) {
  return (
    <article className="turn">
      <p className="user-message">
        <strong>You</strong>
        {run.question}
      </p>
      {run.items.map((item, index) =>
        item.kind === "tool" ? (
          <p className="tool-activity" key={index}>
            <code>{item.name}</code> · {item.result ?? "Running"}
            {item.duration !== undefined &&
              " · " + item.duration.toLocaleString() + " ms"}
          </p>
        ) : (
          <p key={index} className={item.kind + "-message"}>
            <strong>{item.kind === "user" ? "You" : "Investigator"}</strong>
            {item.text}
          </p>
        ),
      )}
      {run.findings && (
        <EvidencePanel
          runId={run.id}
          findings={run.findings}
          version={version}
          additionalResults={run.additionalResults}
        />
      )}
      <p className="run-status" role="status">
        {statuses[run.status]}
      </p>
    </article>
  );
}

export function Conversation({ dataset }: { dataset: Dataset }) {
  const [thread, setThread] = useState<Run[]>([]);
  const [draft, setDraft] = useState("");
  const [consent, setConsent] = useState(false);
  const [fresh, setFresh] = useState(false);
  const [busy, setBusy] = useState<"loading" | "sending" | "canceling" | null>(
    "loading",
  );
  const [problem, setProblem] = useState<string>();
  const [reload, setReload] = useState(0);
  const action = useRef<AbortController | null>(null);
  const last = thread.at(-1);
  const active = last?.status === "running" || last?.status === "queued";
  const reply = last?.status === "awaiting_clarification";
  const follow = last?.canFollowUp && !fresh;
  const label = reply
    ? "Clarification reply"
    : follow
      ? "Follow-up question"
      : "Question";

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    recentThread(dataset.id, signal).then(
      (history) => {
        if (signal.aborted) return;
        setThread(history);
        setBusy(null);
      },
      (error) => {
        if (signal.aborted) return;
        setProblem(errorText(error));
        setBusy(null);
      },
    );
    return () => {
      controller.abort();
      action.current?.abort();
    };
  }, [dataset.id, reload]);

  useEffect(() => {
    if (!last || !active || busy || problem) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timer = window.setTimeout(async () => {
      try {
        const updated = await readRun(dataset.id, last.id, signal);
        if (!signal.aborted && !action.current)
          setThread((current) => [...current.slice(0, -1), updated]);
      } catch (error) {
        if (!signal.aborted && !action.current) setProblem(errorText(error));
      }
    }, 900);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [active, last, dataset.id, busy, problem]);

  async function perform(cancel: boolean) {
    if (busy || action.current) return;
    if (!cancel && (!draft.trim() || !consent || active)) return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(cancel ? "canceling" : "sending");
    setProblem(undefined);
    try {
      const result =
        cancel && last
          ? await cancelRun(dataset.id, last.id, controller.signal)
          : await submitTurn(
              dataset.id,
              draft.trim(),
              reply || follow ? last : undefined,
              controller.signal,
            );
      if (controller.signal.aborted) return;
      setThread(
        cancel || reply
          ? [...thread.slice(0, -1), result]
          : follow
            ? [...thread, result]
            : [result],
      );
      setConsent(false);
      setDraft("");
      setFresh(false);
    } catch (error) {
      if (!controller.signal.aborted) setProblem(errorText(error));
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setBusy(null);
    }
  }

  return (
    <section
      id="conversation"
      className="panel panel-heading conversation"
      aria-labelledby="conversation-title"
    >
      <h2 id="conversation-title">Investigate {dataset.name}</h2>
      {thread.map((run) => (
        <Turn key={run.id} run={run} version={dataset.version} />
      ))}
      {busy && (
        <p role="status">
          {
            {
              loading: "Loading conversation…",
              sending: "Sending…",
              canceling: "Canceling…",
            }[busy]
          }
        </p>
      )}
      {problem && (
        <div className="dataset-actions">
          <p role="alert">{problem}</p>
          <button
            type="button"
            className="secondary"
            disabled={!!busy}
            onClick={() => {
              setProblem(undefined);
              setBusy("loading");
              setReload((value) => value + 1);
              setConsent(false);
            }}
          >
            Reload conversation
          </button>
        </div>
      )}
      {(active || reply) && (
        <button
          className="secondary"
          type="button"
          disabled={!!busy}
          onClick={() => void perform(true)}
        >
          Cancel investigation
        </button>
      )}
      {!active && busy !== "loading" && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void perform(false);
          }}
        >
          {last?.canFollowUp && (
            <button
              className="secondary"
              type="button"
              disabled={!!busy}
              onClick={() => {
                setFresh(!fresh);
                setConsent(false);
              }}
            >
              {fresh ? "Continue conversation" : "Start new investigation"}
            </button>
          )}
          <label className="question">
            {label}
            <textarea
              rows={3}
              maxLength={reply ? 2048 : 4000}
              disabled={!!busy}
              value={draft}
              onChange={(event) => setDraft(event.currentTarget.value)}
              required
            />
          </label>
          {!reply && !follow && (
            <div className="dataset-actions">
              {examples.map((example) => (
                <button
                  type="button"
                  className="secondary"
                  key={example}
                  disabled={!!busy}
                  onClick={() => setDraft(example)}
                >
                  {example}
                </button>
              ))}
            </div>
          )}
          <label className="sharing">
            <input
              type="checkbox"
              required
              checked={consent}
              disabled={!!busy}
              onChange={(event) => setConsent(event.currentTarget.checked)}
            />
            <span>
              Allow the configured model to receive this question or reply,
              column names, summaries, and permitted aggregates. Follow-ups may
              include prior filters and facts. Provider charges may apply.
            </span>
          </label>
          <button
            type="submit"
            className="primary"
            disabled={!!busy || !consent || !draft.trim()}
          >
            {reply ? "Send reply" : follow ? "Ask follow-up" : "Ask question"}
          </button>
          {last?.status === "failed" && !draft && (
            <button
              type="button"
              className="secondary"
              disabled={!!busy}
              onClick={() => {
                setDraft(last.question);
                setConsent(false);
              }}
            >
              Retry as new question
            </button>
          )}
        </form>
      )}
    </section>
  );
}
