"use client";

import useSWR from "swr";
import { AlertTriangle, CheckCircle2, CircleDashed, Loader2, XCircle } from "lucide-react";

import { getSystemHealth } from "@/lib/api";
import type { HealthCheck } from "@/types";
import { timeAgo } from "./runStyles";

const SERVICE_LABEL: Record<string, string> = {
  api: "API",
  database: "Database",
  redis: "Redis",
  rabbitmq: "RabbitMQ",
};

/** What a component being down means for the pipeline, in plain words. */
const IMPACT: Record<string, string> = {
  database: "Nothing can be saved or shown.",
  redis: "Live updates, caching and worker heartbeats are unavailable.",
  rabbitmq: "Jobs can't move between stages until it's back.",
  scrape: "Jobs you start on the Search page will wait in the scrape queue.",
  research: "Scraped jobs will wait in the research queue.",
  resume: "Researched jobs will wait in the resume queue.",
  application: "Tailored jobs won't be submitted.",
  gmail: "Replies to applications won't be picked up.",
};

/** Worker status can't be known while Redis (where heartbeats live) is down. */
const isUnknown = (check: HealthCheck) => !check.ok && check.detail.startsWith("Unknown");

function Chip({ check, label }: { check: HealthCheck; label: string }) {
  const unknown = isUnknown(check);
  const Icon = check.ok ? CheckCircle2 : unknown ? CircleDashed : XCircle;
  return (
    <span
      title={check.detail}
      className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-xs ${
        check.ok || unknown
          ? "border-zinc-800 bg-zinc-900 text-zinc-300"
          : "border-red-500/40 bg-red-500/10 text-red-300"
      }`}
    >
      <Icon
        className={`h-3.5 w-3.5 ${check.ok ? "text-emerald-400" : unknown ? "text-zinc-500" : "text-red-400"}`}
        aria-hidden
      />
      {label}
      <span className="sr-only">{check.ok ? "ok" : unknown ? "status unknown" : "down"}</span>
    </span>
  );
}

export function SystemHealthBar() {
  const { data, error, isLoading } = useSWR("health", getSystemHealth, {
    refreshInterval: 15000,
    shouldRetryOnError: true,
    errorRetryInterval: 5000,
  });

  if (error && !data) {
    const base = process.env.NEXT_PUBLIC_API_URL || window.location.origin;
    return (
      <div className="rounded-2xl border border-red-500/40 bg-red-500/10 px-4 py-3 text-sm text-red-200">
        <div className="flex items-center gap-2 font-medium">
          <XCircle className="h-4 w-4 text-red-400" aria-hidden />
          Can&apos;t reach the API at {base}
        </div>
        <p className="mt-1 text-red-300/80">
          The backend isn&apos;t running or NEXT_PUBLIC_API_URL points to the wrong place. Nothing below can
          update until it&apos;s reachable.
        </p>
      </div>
    );
  }

  if (isLoading || !data) {
    return (
      <div className="flex items-center gap-2 rounded-2xl border border-zinc-800 bg-zinc-900/60 px-4 py-3 text-sm text-zinc-400">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> Checking system health…
      </div>
    );
  }

  const problems = [
    ...data.services.filter((s) => !s.ok).map((s) => ({ ...s, label: SERVICE_LABEL[s.name] ?? s.name })),
    ...data.workers
      .filter((w) => !w.ok && !isUnknown(w))
      .map((w) => ({ ...w, label: `${w.name} worker` })),
  ];

  return (
    <div
      className={`rounded-2xl border px-4 py-3 ${
        data.ok ? "border-zinc-800 bg-zinc-900/60" : "border-amber-500/30 bg-amber-500/5"
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="mr-1 text-xs font-semibold uppercase tracking-wider text-zinc-500">System</span>
        {data.services.map((s) => (
          <Chip key={s.name} check={s} label={SERVICE_LABEL[s.name] ?? s.name} />
        ))}
        <span className="mx-1 hidden h-4 w-px bg-zinc-800 sm:block" aria-hidden />
        <span className="mr-1 text-xs font-semibold uppercase tracking-wider text-zinc-500">Workers</span>
        {data.workers.map((w) => (
          <Chip key={w.name} check={w} label={w.name} />
        ))}
        <span className="ml-auto text-xs text-zinc-500">checked {timeAgo(data.checked_at)}</span>
      </div>

      {problems.length > 0 && (
        <ul className="mt-3 space-y-1.5 border-t border-amber-500/20 pt-3 text-sm">
          {problems.map((p) => (
            <li key={p.label} className="flex gap-2 text-amber-200">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-400" aria-hidden />
              <span>
                <span className="font-medium">{p.label.charAt(0).toUpperCase() + p.label.slice(1)} is down.</span>{" "}
                {IMPACT[p.name] ?? ""}{" "}
                <span className="break-all text-amber-200/60">({p.detail})</span>
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
