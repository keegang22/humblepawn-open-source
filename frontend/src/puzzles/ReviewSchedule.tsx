import type { DrillAttemptResponse, DueDrillItem } from "../types/api";

export function ReviewTime({ time }: { time: string }) {
  const local = new Date(time);
  return (
    <time dateTime={time} title={local.toLocaleString()}>
      {local.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}
    </time>
  );
}

export function ReviewSchedule({ drill, result }: {
  drill: DueDrillItem;
  result: DrillAttemptResponse | null;
}) {
  const state = result ?? drill;
  const memory = state.memory;
  return (
    <section className="mt-4 w-full space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3 text-xs text-[var(--text-secondary)]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-[var(--text-primary)]">
          {result ? "Next review" : "Due"} · <ReviewTime time={state.next_due_at} />
        </h3>
        <span className="capitalize">FSRS · {memory?.state ?? "new"}</span>
      </div>
      {memory ? (
        <dl className="flex flex-wrap justify-between gap-2 tabular-nums">
          <div title="Estimated days to 90% recall"><dt>Stability</dt><dd className="font-semibold">{memory.stability_days.toFixed(2)} days</dd></div>
          <div><dt>Difficulty</dt><dd className="font-semibold">{memory.difficulty.toFixed(1)} / 10</dd></div>
          <div title="Estimated chance of recall at the latest update"><dt>Recall estimate</dt><dd className="font-semibold">{(100 * memory.retrievability).toFixed(1)}%</dd></div>
        </dl>
      ) : <p>Your first attempt sets the next review date.</p>}
      <p>{state.times_passed} correct · {state.times_failed} missed</p>
    </section>
  );
}
