"use client";

import { useState } from "react";
import { Check, Copy, Lightbulb } from "lucide-react";

import type { PipelineEvent } from "@/types";
import { EVENT_STATUS, STAGE_LABEL, clockTime, formatDuration, fullTime } from "./runStyles";

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } catch {
          /* clipboard unavailable */
        }
      }}
      className="inline-flex items-center gap-1 rounded-md border border-zinc-700 px-2 py-0.5 text-[11px] text-zinc-400 hover:border-zinc-500 hover:text-zinc-200"
    >
      {copied ? <Check className="h-3 w-3" aria-hidden /> : <Copy className="h-3 w-3" aria-hidden />}
      {copied ? "Copied" : label}
    </button>
  );
}

export function Hint({ text, tone = "amber" }: { text: string; tone?: "amber" | "red" }) {
  const cls =
    tone === "red"
      ? "border-red-500/30 bg-red-500/10 text-red-100"
      : "border-amber-500/30 bg-amber-500/10 text-amber-100";
  return (
    <p className={`flex gap-2 rounded-lg border px-3 py-2 text-sm ${cls}`}>
      <Lightbulb className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" aria-hidden />
      <span>{text}</span>
    </p>
  );
}

function EventRow({ event, suppressHint }: { event: PipelineEvent; suppressHint?: string | null }) {
  const tone = EVENT_STATUS[event.status] ?? EVENT_STATUS.info;
  const Icon = tone.icon;
  const duration = formatDuration(event.duration_ms);
  const isProblem = event.status === "failed" || event.status === "warning";
  const step =
    event.status === "info" && event.data && typeof event.data.step === "number"
      ? `step ${event.data.step}${event.data.total_steps ? `/${event.data.total_steps}` : ""}`
      : null;
  const hasData = event.data && Object.keys(event.data).length > 0;

  return (
    <li className="relative pb-4 pl-7 last:pb-0">
      <span className="absolute left-[9px] top-6 bottom-0 w-px bg-zinc-800" aria-hidden />
      <Icon className={`absolute left-0 top-0.5 h-5 w-5 ${tone.text}`} aria-label={tone.label} />

      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <time className="font-mono text-xs text-zinc-500" title={fullTime(event.created_at)}>
          {clockTime(event.created_at)}
        </time>
        <span className="rounded bg-zinc-800 px-1.5 py-0.5 text-[11px] font-medium uppercase tracking-wide text-zinc-300">
          {STAGE_LABEL[event.stage] ?? event.stage}
        </span>
        {step && <span className="text-[11px] text-zinc-500">{step}</span>}
        {duration && <span className="text-[11px] text-zinc-500">took {duration}</span>}
      </div>
      <p className={`mt-1 break-words text-sm ${isProblem ? tone.text : "text-zinc-200"}`}>{event.message}</p>

      {isProblem && event.hint && event.hint !== suppressHint && (
        <div className="mt-2">
          <Hint text={event.hint} tone={event.status === "failed" ? "red" : "amber"} />
        </div>
      )}

      {event.status === "failed" && event.error && (
        <div className="mt-2 rounded-lg border border-red-500/20 bg-red-950/30 p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="break-all font-mono text-xs text-red-200">
              {event.error_type ? `${event.error_type}: ` : ""}
              {event.error}
            </p>
            {event.traceback && <CopyButton text={event.traceback} label="Copy trace" />}
          </div>
          {event.traceback && (
            <details className="mt-2">
              <summary className="cursor-pointer select-none text-xs text-red-300/80 hover:text-red-200">
                Stack trace
              </summary>
              <pre className="mt-2 max-h-80 overflow-auto whitespace-pre rounded bg-zinc-950 p-3 font-mono text-[11px] leading-relaxed text-zinc-300">
                {event.traceback}
              </pre>
            </details>
          )}
        </div>
      )}

      {hasData && (
        <details className="mt-2">
          <summary className="cursor-pointer select-none text-xs text-zinc-500 hover:text-zinc-300">
            {event.status === "started" ? "Input" : "Details"}
          </summary>
          <div className="mt-2 rounded-lg border border-zinc-800 bg-zinc-950">
            <div className="flex justify-end border-b border-zinc-800 px-2 py-1">
              <CopyButton text={JSON.stringify(event.data, null, 2)} label="Copy JSON" />
            </div>
            <pre className="max-h-72 overflow-auto p-3 font-mono text-[11px] leading-relaxed text-zinc-400">
              {JSON.stringify(event.data, null, 2)}
            </pre>
          </div>
        </details>
      )}
    </li>
  );
}

export function EventTimeline({
  events,
  isLoading,
  emptyText = "No events recorded.",
  suppressHint,
}: {
  events: PipelineEvent[] | undefined;
  isLoading?: boolean;
  emptyText?: string;
  /** A hint already shown above the timeline; don't repeat it on events. */
  suppressHint?: string | null;
}) {
  if (isLoading && !events) {
    return (
      <div className="space-y-3" aria-busy>
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="h-10 animate-pulse rounded bg-zinc-800/50" />
        ))}
      </div>
    );
  }
  if (!events || events.length === 0) {
    return <p className="text-sm text-zinc-500">{emptyText}</p>;
  }
  return (
    <ol>
      {events.map((event) => (
        <EventRow key={event.id} event={event} suppressHint={suppressHint} />
      ))}
    </ol>
  );
}
