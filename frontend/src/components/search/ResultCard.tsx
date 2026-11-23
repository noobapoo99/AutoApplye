"use client";

import Link from "next/link";
import { ArrowRight, Building2, ExternalLink, MapPin, RotateCcw, Undo2 } from "lucide-react";

import type { JobRun, SearchResult } from "@/types";
import { JOB_STATE, Pill } from "@/components/runs/runStyles";

function Title({ result, htmlFor }: { result: SearchResult; htmlFor?: string }) {
  const role = result.role_title || result.title || "Untitled listing";
  const meta = [result.company_name, result.location].filter(Boolean);
  const content = (
    <>
      <span className="block font-medium text-zinc-100">{role}</span>
      {meta.length > 0 && (
        <span className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-sm text-zinc-400">
          {result.company_name && (
            <span className="inline-flex items-center gap-1">
              <Building2 className="h-3.5 w-3.5" aria-hidden />
              {result.company_name}
            </span>
          )}
          {result.location && (
            <span className="inline-flex items-center gap-1">
              <MapPin className="h-3.5 w-3.5" aria-hidden />
              {result.location}
            </span>
          )}
        </span>
      )}
    </>
  );
  return htmlFor ? (
    <label htmlFor={htmlFor} className="block cursor-pointer">
      {content}
    </label>
  ) : (
    <div>{content}</div>
  );
}

function ListingLink({ url }: { url: string }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 text-xs text-sky-400 hover:text-sky-300"
    >
      View listing <ExternalLink className="h-3 w-3" aria-hidden />
    </a>
  );
}

export function ResultCard({
  result,
  job,
  selected,
  onToggle,
  onRestore,
  onRetry,
  busy,
}: {
  result: SearchResult;
  /** The job this listing became, when it was started in this search. */
  job?: JobRun;
  selected?: boolean;
  onToggle?: (id: string) => void;
  onRestore?: (id: string) => void;
  onRetry?: (id: string) => void;
  busy?: boolean;
}) {
  const checkboxId = `result-${result.id}`;

  if (result.status === "new") {
    return (
      <li
        className={`flex gap-3 rounded-xl border p-4 transition ${
          selected ? "border-sky-500/50 bg-sky-500/5" : "border-zinc-800 bg-zinc-900/50 hover:border-zinc-700"
        }`}
      >
        <input
          id={checkboxId}
          type="checkbox"
          checked={!!selected}
          onChange={() => onToggle?.(result.id)}
          aria-label={`Select ${result.role_title || result.title}${result.company_name ? ` at ${result.company_name}` : ""}`}
          className="mt-1 h-4 w-4 shrink-0 cursor-pointer accent-sky-500"
        />
        <div className="min-w-0 flex-1">
          <Title result={result} htmlFor={checkboxId} />
          {result.snippet && <p className="mt-2 line-clamp-3 text-sm text-zinc-400">{result.snippet}</p>}
          <div className="mt-2">
            <ListingLink url={result.url} />
          </div>
        </div>
      </li>
    );
  }

  if (result.status === "dismissed") {
    return (
      <li className="flex items-start justify-between gap-3 rounded-xl border border-zinc-800/70 bg-zinc-900/30 p-4 opacity-80">
        <div className="min-w-0">
          <Title result={result} />
          <div className="mt-2">
            <ListingLink url={result.url} />
          </div>
        </div>
        <button
          type="button"
          disabled={busy}
          onClick={() => onRestore?.(result.id)}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 hover:border-zinc-500 disabled:opacity-50"
        >
          <Undo2 className="h-3.5 w-3.5" aria-hidden /> Restore
        </button>
      </li>
    );
  }

  // Started
  const tone = job ? JOB_STATE[job.state] : null;
  const scrapeFailed = job?.state === "failed" && job.current_stage === "scrape";
  const trackHref = result.job_run_id
    ? `/runs?run=${result.job_run_id}&job=${result.job_id}`
    : `/runs?run=${result.run_id}`;

  return (
    <li className="rounded-xl border border-zinc-800 bg-zinc-900/50 p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <Title result={result} />
        </div>
        {tone ? (
          <Pill tone={tone} />
        ) : (
          <span className="shrink-0 rounded-full border border-zinc-700 px-2.5 py-0.5 text-xs text-zinc-400">
            {result.job_run_id && result.job_run_id !== result.run_id ? "Started earlier" : "Starting…"}
          </span>
        )}
      </div>
      {job && (
        <p className={`mt-2 break-words text-sm ${job.state === "failed" ? tone?.text : "text-zinc-400"}`}>
          {job.detail}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <Link
          href={trackHref}
          className="inline-flex items-center gap-1 text-xs font-medium text-sky-400 hover:text-sky-300"
        >
          Track in Runs <ArrowRight className="h-3 w-3" aria-hidden />
        </Link>
        <ListingLink url={result.url} />
        {scrapeFailed && (
          <button
            type="button"
            disabled={busy}
            onClick={() => onRetry?.(result.id)}
            className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 hover:border-zinc-500 disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5" aria-hidden /> Retry
          </button>
        )}
      </div>
    </li>
  );
}
