import { ApiError, record, request } from "./api";
import { type Citation, citations, type Result, savedResult } from "./evidence";

export const statuses = {
  queued: "Queued",
  running: "Running",
  awaiting_clarification: "Waiting for your reply",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Canceled",
};
type Status = keyof typeof statuses;
export type TurnItem =
  | { kind: "assistant" | "user"; text: string }
  | {
      kind: "tool";
      name: string;
      started: number;
      duration?: number;
      result?: string;
    };
export type Run = {
  id: string;
  parent: string | null;
  question: string;
  status: Status;
  items: TurnItem[];
  findings?: (Citation | null)[];
  additionalResults: Result[];
  canFollowUp: boolean;
};

function invalid(): never {
  throw new ApiError(
    "The investigation response was inconsistent. Reload the conversation.",
    0,
    "invalid_response",
  );
}

function nonempty(value: unknown): string {
  if (typeof value !== "string" || !value.trim()) invalid();
  return value;
}

export function parseRun(
  body: unknown,
  dataset: string,
  expectedId?: string,
): Run {
  if (
    !record(body) ||
    body.dataset_id !== dataset ||
    (expectedId && body.id !== expectedId) ||
    typeof body.status !== "string" ||
    !Object.hasOwn(statuses, body.status) ||
    !Array.isArray(body.events)
  )
    invalid();
  const items: TurnItem[] = [];
  const results = new Map<string, Result>();
  let findings: Run["findings"];
  let active: Extract<TurnItem, { kind: "tool" }> | undefined;
  let grounded = false;
  for (const entry of body.events) {
    if (!record(entry) || !record(entry.event)) invalid();
    const time = Date.parse(nonempty(entry.created_at));
    if (!Number.isFinite(time)) invalid();
    const event = entry.event;
    switch (event.kind) {
      case "started":
        break;
      case "tool_started":
        active = { kind: "tool", name: nonempty(event.tool), started: time };
        items.push(active);
        break;
      case "tool_failed":
      case "tool_succeeded":
      case "stopped":
        if (event.kind === "tool_succeeded" && event.local_result) {
          const result = savedResult(event);
          if (result) {
            if (results.has(result.id)) invalid();
            results.set(result.id, result);
          }
        }
        if (active) {
          active.duration = Math.max(0, time - active.started);
          active.result =
            event.kind === "tool_succeeded"
              ? "Completed"
              : nonempty(event.code).replaceAll("_", " ");
          active = undefined;
        }
        if (event.kind === "stopped" && event.status === "failed") {
          items.push({
            kind: "assistant",
            text:
              "Investigation failed. Reason: " +
              nonempty(event.code).replaceAll("_", " ") +
              ".",
          });
        }
        break;
      case "awaiting_clarification":
        if (!record(event.prompt)) invalid();
        items.push({
          kind: "assistant",
          text: nonempty(event.prompt.question),
        });
        break;
      case "clarified":
        items.push({ kind: "user", text: nonempty(event.answer) });
        break;
      case "finished": {
        const outcome = event.outcome;
        if (!record(outcome)) invalid();
        if (outcome.kind === "answer") {
          items.push({ kind: "assistant", text: nonempty(outcome.text) });
          grounded = record(event.report);
          findings = citations(event, results);
        } else if (outcome.kind === "refusal") {
          items.push({
            kind: "assistant",
            text:
              outcome.reason === "outside_scope"
                ? "This question is outside the dataset’s scope."
                : "The provider declined this question.",
          });
        } else if (outcome.kind === "clarification") {
          items.push({ kind: "assistant", text: nonempty(outcome.question) });
        } else invalid();
        break;
      }
      default:
        invalid();
    }
  }
  return {
    id: nonempty(body.id),
    question: nonempty(body.question),
    status: body.status as Status,
    parent: body.parent_id === null ? null : nonempty(body.parent_id),
    items,
    findings,
    additionalResults:
      findings?.length && findings.every(Boolean)
        ? [...results.values()].filter(
            (result) =>
              !findings.some((finding) => finding?.result.id === result.id),
          )
        : [],
    canFollowUp: grounded && typeof body.turn === "number" && body.turn < 8,
  };
}

const path = (id: string) => "/investigations/" + encodeURIComponent(id);

export async function readRun(
  dataset: string,
  id: string,
  signal: AbortSignal,
) {
  return parseRun(await request(path(id), signal), dataset, id);
}

export async function recentThread(
  dataset: string,
  signal: AbortSignal,
): Promise<Run[]> {
  const body = await request(
    "/investigations?dataset_id=" + encodeURIComponent(dataset) + "&limit=1",
    signal,
  );
  if (!record(body) || !Array.isArray(body.investigations)) invalid();
  if (!body.investigations.length) return [];
  const latest: unknown = body.investigations[0];
  if (!record(latest)) invalid();
  const thread: Run[] = [];
  let id: string | null = nonempty(latest.id);
  while (id) {
    if (thread.length >= 8 || thread.some((run) => run.id === id)) invalid();
    const run: Run = await readRun(dataset, id, signal);
    thread.unshift(run);
    id = run.parent;
  }
  return thread;
}

export async function submitTurn(
  dataset: string,
  text: string,
  previous: Run | undefined,
  signal: AbortSignal,
) {
  const reply = previous?.status === "awaiting_clarification";
  const endpoint = previous
    ? path(previous.id) + (reply ? "/clarification" : "/follow-ups")
    : "/investigations";
  const payload = reply
    ? { answer: text }
    : {
        question: text,
        share_with_model: true,
        dataset_id: previous ? undefined : dataset,
      };
  const response = await request(endpoint, signal, {
    method: "POST",
    headers: { "Content-Type": "application/json", Prefer: "respond-async" },
    body: JSON.stringify(payload),
  });
  const run = parseRun(response, dataset, reply ? previous?.id : undefined);
  if (!reply && run.parent !== (previous?.id ?? null)) invalid();
  return run;
}

export async function cancelRun(
  dataset: string,
  id: string,
  signal: AbortSignal,
) {
  return parseRun(
    await request(path(id) + "/cancel", signal, { method: "POST" }),
    dataset,
    id,
  );
}
