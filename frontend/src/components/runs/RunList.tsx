"use client";

import { useState } from "react";

import type { PipelineEvent, RunSummary } from "@/types";
import { EventTimeline } from "./EventTimeline";
import { JOB_STATE, Pill, RUN_STATUS, STAGE_LABEL, fullTime, jobLabel, timeAgo } from "./runStyles";

function stateSummary(run: RunSummary): string {
  if (run.job_count === 0) {
    if (run.search.state === "running") return "Searching…";
    const toReview = run.result_counts?.new ?? 0;
    return toReview ? `${toReview} listing${toReview === 1 ? "" : "s"} to review` : "No jobs";
  }
  const parts = (["failed", "stalled", "needs_review", "running", "waiting", "applied"] as const)
    .filter((s) => run.job_states[s])
    .map((s) => `${run.job_states[s]} ${JOB_STATE[s].label.toLowerCase()}`);
  return `${run.job_count} job${run.job_count === 1 ? "" : "s"}${parts.length ? ` · ${parts.join(", ")}` : ""}`;
}

export function RunList({
  runs,
  selectedRunId,
  onSelect,
}: {
  runs: RunSummary[];
  selectedRunId: string | null;
  onSelect: (runId: string) => void;
}) {
  if (runs.length === 0) {
    return (
      <p className="px-2 py-8 text-center text-sm text-zinc-500">
        No runs yet. Start a search from the Dashboard and it will appear here.
      </p>
    );
  }
  return (
    <ul className="space-y-1.5">
      {runs.map((run) => {
        const selected = run.id === selectedRunId;
        return (
          <li key={run.id}>
            <button
              type="button"
              onClick={() => onSelect(run.id)}
              aria-current={selected ? "true" : undefined}
              className={`w-full rounded-xl border px-3 py-2.5 text-left transition ${
                selected
                  ? "border-zinc-600 bg-zinc-800"
                  : "border-transparent hover:border-zinc-800 hover:bg-zinc-900"
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <p className="min-w-0 truncate text-sm font-medium text-zinc-100">
                  {run.query || (run.kind === "manual" ? "Manual action" : "Untitled run")}
                </p>
                <Pill tone={RUN_STATUS[run.status]} className="!px-2 !text-[11px]" />
              </div>
              <p className="mt-1 truncate text-xs text-zinc-400">{stateSummary(run)}</p>
              <p className="mt-0.5 text-[11px] text-zinc-500" title={fullTime(run.created_at)}>
                {timeAgo(run.created_at)}
              </p>
            </button>
          </li>
        );
      })}
    </ul>
  );
}

export function ErrorsFeed({
  events,
  onOpen,
}: {
  events: PipelineEvent[];
  onOpen: (runId: string, jobId: string | null) => void;
}) {
  const [openId, setOpenId] = useState<string | null>(null);

  if (events.length === 0) {
    return <p className="px-2 py-8 text-center text-sm text-zinc-500">No failures recorded. 🎉</p>;
  }
  return (
    <ul className="space-y-1.5">
      {events.map((event) => {
        const label = event.job ? jobLabel(event.job) : null;
        const expanded = openId === event.id;
        return (
          <li key={event.id} className="rounded-xl border border-zinc-800 bg-zinc-900/50">
            <button
              type="button"
              aria-expanded={!event.run_id ? expanded : undefined}
              onClick={() =>
                event.run_id ? onOpen(event.run_id, event.job_id) : setOpenId(expanded ? null : event.id)
              }
              className="w-full px-3 py-2.5 text-left transition hover:bg-zinc-800/40"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="rounded bg-red-500/10 px-1.5 py-0.5 text-[11px] font-medium uppercase tracking-wide text-red-300">
                  {STAGE_LABEL[event.stage] ?? event.stage}
                </span>
                <span className="text-[11px] text-zinc-500" title={fullTime(event.created_at)}>
                  {timeAgo(event.created_at)}
                </span>
              </div>
              <p className="mt-1.5 line-clamp-2 break-words text-sm text-red-200">{event.message}</p>
              <p className="mt-1 truncate text-xs text-zinc-500">
                {label ? `${label.title} · ${label.subtitle}` : event.run_id ? "Run-level" : "System — not tied to a run"}
              </p>
            </button>
            {expanded && (
              <div className="border-t border-zinc-800 p-3">
                <EventTimeline events={[event]} />
              </div>
            )}
          </li>
        );
      })}
    </ul>
  );
}
