"use client";

import Link from "next/link";
import useSWR from "swr";
import { ArrowRight, ChevronDown, ExternalLink } from "lucide-react";

import { getEvents } from "@/lib/api";
import type { JobRun, RunDetail as RunDetailType, StageSummary } from "@/types";
import { EventTimeline, Hint } from "./EventTimeline";
import {
  JOB_STAGES,
  JOB_STATE,
  Pill,
  RUN_STATUS,
  STAGE_LABEL,
  STAGE_STATE,
  formatDuration,
  fullTime,
  jobLabel,
  timeAgo,
} from "./runStyles";

/** Visual state for one stage chip, including "queued"/"stuck" for the next stage. */
function chipState(job: JobRun, stage: (typeof JOB_STAGES)[number], summary: StageSummary) {
  if (
    job.state === "stalled" &&
    stage === job.current_stage &&
    (summary.state === "running" || summary.state === "queued")
  )
    return "stuck";
  if (summary.state !== "pending") return summary.state;
  // The next stage is only "queued"/"stuck" when the current one finished and is
  // waiting for hand-off (not when the current stage itself is stuck mid-run).
  const current = job.current_stage as (typeof JOB_STAGES)[number] | null;
  const handedOff = current !== null && job.stages[current]?.state === "done";
  const next = current ? JOB_STAGES[JOB_STAGES.indexOf(current) + 1] : null;
  if (handedOff && stage === next && job.state === "waiting") return "queued";
  if (handedOff && stage === next && job.state === "stalled") return "stuck";
  return "pending";
}

function StagePipeline({ job }: { job: JobRun }) {
  return (
    <ol className="flex flex-wrap items-center gap-1" aria-label="Pipeline stages">
      {JOB_STAGES.map((stage, i) => {
        const summary = job.stages[stage] ?? { state: "pending" };
        const tone = STAGE_STATE[chipState(job, stage, summary)];
        const Icon = tone.icon;
        const duration = formatDuration(summary.duration_ms);
        const title = [
          `${STAGE_LABEL[stage]}: ${tone.label}`,
          summary.message,
          summary.progress && `Now: ${summary.progress}`,
          duration && `Took ${duration}`,
        ]
          .filter(Boolean)
          .join("\n");
        return (
          <li key={stage} className="flex items-center gap-1">
            {i > 0 && <ArrowRight className="h-3 w-3 text-zinc-700" aria-hidden />}
            <span
              title={title}
              className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs ${tone.pill}`}
            >
              <Icon className={`h-3.5 w-3.5 ${tone.spin ? "animate-spin" : ""}`} aria-hidden />
              {STAGE_LABEL[stage]}
              <span className="sr-only">: {tone.label}</span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

function JobTimeline({ jobId, shownHint }: { jobId: string; shownHint: string | null }) {
  const { data, isLoading } = useSWR(`events:job:${jobId}`, () =>
    getEvents({ job_id: jobId, order: "asc", limit: 300 }),
  );
  return <EventTimeline events={data} isLoading={isLoading} suppressHint={shownHint} />;
}

function JobRow({
  job,
  expanded,
  onToggle,
}: {
  job: JobRun;
  expanded: boolean;
  onToggle: () => void;
}) {
  const tone = JOB_STATE[job.state];
  const { title, subtitle } = jobLabel(job);
  const problem = job.state === "failed" || job.state === "stalled" || job.state === "needs_review";

  return (
    <li className={`rounded-xl border ${expanded ? "border-zinc-600 bg-zinc-900" : "border-zinc-800 bg-zinc-900/50"}`}>
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="w-full px-4 py-3 text-left transition hover:bg-zinc-800/40"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <p className="truncate font-medium text-zinc-100">{title}</p>
            <p className="truncate text-sm text-zinc-400">{subtitle}</p>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Pill tone={tone} />
            <ChevronDown
              className={`h-4 w-4 text-zinc-500 transition ${expanded ? "rotate-180" : ""}`}
              aria-hidden
            />
          </div>
        </div>
        <div className="mt-3">
          <StagePipeline job={job} />
        </div>
        <p className={`mt-2 break-words text-sm ${problem ? tone.text : "text-zinc-400"}`}>{job.detail}</p>
      </button>

      {(job.hint || expanded) && (
        <div className="space-y-4 px-4 pb-4">
          {job.hint && <Hint text={job.hint} tone={job.state === "failed" ? "red" : "amber"} />}
          {expanded && (
            <div className="border-t border-zinc-800 pt-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-xs font-semibold uppercase tracking-wider text-zinc-500">Timeline</h4>
                <div className="flex items-center gap-3 text-xs text-zinc-500">
                  <span className="font-mono">job {job.job_id.slice(0, 8)}</span>
                  {job.source_url && (
                    <a
                      href={job.source_url}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 text-sky-400 hover:text-sky-300"
                    >
                      Listing <ExternalLink className="h-3 w-3" aria-hidden />
                    </a>
                  )}
                </div>
              </div>
              <JobTimeline jobId={job.job_id} shownHint={job.hint} />
            </div>
          )}
        </div>
      )}
    </li>
  );
}

function SearchStage({ run }: { run: RunDetailType }) {
  const tone = STAGE_STATE[run.search.state];
  const Icon = tone.icon;
  const failed = run.search.state === "failed";
  const { data: searchEvents } = useSWR(failed ? `events:run:${run.id}:search` : null, () =>
    getEvents({ run_id: run.id, stage: "search", order: "asc" }),
  );
  const duration = formatDuration(run.search.duration_ms);

  return (
    <section className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
      <div className="flex items-start gap-3">
        <Icon className={`mt-0.5 h-5 w-5 shrink-0 ${tone.text} ${tone.spin ? "animate-spin" : ""}`} aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="text-xs font-semibold uppercase tracking-wider text-zinc-500">
            Search {duration && <span className="font-normal normal-case tracking-normal">· took {duration}</span>}
          </p>
          <p className={`mt-1 break-words text-sm ${failed ? "text-red-300" : "text-zinc-200"}`}>
            {run.search.message || (run.search.state === "pending" ? "No search recorded for this run." : tone.label)}
          </p>
        </div>
      </div>
      {failed && (
        <div className="mt-3 space-y-3">
          {run.search.hint && <Hint text={run.search.hint} tone="red" />}
          <EventTimeline events={searchEvents?.filter((e) => e.status === "failed")} />
        </div>
      )}
    </section>
  );
}

export function RunDetail({
  run,
  selectedJobId,
  onSelectJob,
}: {
  run: RunDetailType;
  selectedJobId: string | null;
  onSelectJob: (jobId: string | null) => void;
}) {
  const tone = RUN_STATUS[run.status];
  const params = run.params ?? {};
  const meta = [
    typeof params.location === "string" && `in ${params.location}`,
    (typeof params.min_experience === "number" || typeof params.max_experience === "number") &&
      `experience ${params.min_experience ?? 0}–${params.max_experience ?? "any"} yrs`,
    typeof params.max_jobs === "number" &&
      `up to ${params.max_jobs} ${run.kind === "search" ? "listing" : "job"}${params.max_jobs === 1 ? "" : "s"}`,
  ].filter(Boolean);

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs font-semibold uppercase tracking-wider text-zinc-500">
            {run.kind === "manual" ? "Manual action" : "Job search"}
          </p>
          <h2 className="break-words text-xl font-semibold text-white">
            {run.query ? (run.kind === "search" ? `“${run.query}”` : run.query) : "Untitled run"}
          </h2>
          <p className="mt-1 text-sm text-zinc-400">
            <span title={fullTime(run.created_at)}>Started {timeAgo(run.created_at)}</span>
            {meta.length > 0 && <> · {meta.join(" · ")}</>}
            {" · "}last activity {timeAgo(run.updated_at)}
          </p>
        </div>
        <Pill tone={tone} />
      </header>

      {run.kind === "search" && <SearchStage run={run} />}

      {run.kind === "search" && run.results.length > 0 && (
        <p className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-zinc-800 bg-zinc-900/50 px-4 py-3 text-sm text-zinc-300">
          <span>
            {run.results.length} listing{run.results.length === 1 ? "" : "s"} found
            {[
              run.result_counts.new && `${run.result_counts.new} to review`,
              run.result_counts.started && `${run.result_counts.started} started`,
              run.result_counts.dismissed && `${run.result_counts.dismissed} dismissed`,
            ]
              .filter(Boolean)
              .map((part) => ` · ${part}`)
              .join("")}
          </span>
          <Link href={`/search?run=${run.id}`} className="inline-flex items-center gap-1 text-sky-400 hover:text-sky-300">
            Review listings <ArrowRight className="h-3.5 w-3.5" aria-hidden />
          </Link>
        </p>
      )}

      <section>
        <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-zinc-500">
          Jobs ({run.jobs.length})
        </h3>
        {run.jobs.length === 0 ? (
          <p className="rounded-xl border border-dashed border-zinc-800 px-4 py-6 text-center text-sm text-zinc-500">
            {run.search.state === "running"
              ? "Searching…"
              : run.result_counts.new
                ? "No jobs started yet. Pick the listings you want on the Search page."
                : "No jobs in this run."}
          </p>
        ) : (
          <ul className="space-y-2">
            {run.jobs.map((job) => (
              <JobRow
                key={job.job_id}
                job={job}
                expanded={selectedJobId === job.job_id}
                onToggle={() => onSelectJob(selectedJobId === job.job_id ? null : job.job_id)}
              />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
