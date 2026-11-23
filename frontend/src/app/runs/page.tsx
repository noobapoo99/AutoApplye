"use client";

import { Suspense, useCallback, useEffect, useRef } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import useSWR, { useSWRConfig } from "swr";
import { Loader2, RefreshCw, Workflow } from "lucide-react";

import { getEvents, getRun, getRuns, getSystemHealth } from "@/lib/api";
import { useAgentLogs } from "@/lib/websocket";
import { RunDetail } from "@/components/runs/RunDetail";
import { ErrorsFeed, RunList } from "@/components/runs/RunList";
import { SystemHealthBar } from "@/components/runs/SystemHealthBar";

type Tab = "runs" | "errors";

/** Refetch run data when the backend pushes a pipeline event (debounced). */
function useLiveRefresh() {
  const { logs, connected } = useAgentLogs();
  const { mutate } = useSWRConfig();
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const latest = logs[logs.length - 1];

  useEffect(() => {
    if (latest?.event !== "pipeline_event" || timer.current) return;
    timer.current = setTimeout(() => {
      timer.current = null;
      mutate(
        (key) =>
          typeof key === "string" &&
          (key === "runs" || key === "errors" || key.startsWith("run:") || key.startsWith("events:")),
      );
    }, 400);
  }, [latest, mutate]);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  return connected;
}

function RunsView() {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const socketConnected = useLiveRefresh();
  // Pipeline events reach the browser through Redis, so the socket alone isn't enough.
  const health = useSWR("health", getSystemHealth, { refreshInterval: 15000 });
  const redisUp = health.data?.services.find((s) => s.name === "redis")?.ok ?? false;
  const live = socketConnected && redisUp;
  // Poll slowly when live updates work (keeps "waiting 12m" fresh), faster when they don't.
  const refreshInterval = live ? 30000 : 5000;

  const tab: Tab = params.get("tab") === "errors" ? "errors" : "runs";
  const runParam = params.get("run");
  const jobParam = params.get("job");

  const runs = useSWR("runs", () => getRuns(30), { refreshInterval });
  const errors = useSWR("errors", () => getEvents({ status: "failed", limit: 50 }), { refreshInterval });
  const selectedRunId = runParam ?? runs.data?.[0]?.id ?? null;
  const run = useSWR(selectedRunId ? `run:${selectedRunId}` : null, () => getRun(selectedRunId!), {
    refreshInterval,
  });

  const setQuery = useCallback(
    (next: Record<string, string | null>) => {
      const q = new URLSearchParams(params.toString());
      for (const [k, v] of Object.entries(next)) {
        if (v) q.set(k, v);
        else q.delete(k);
      }
      router.replace(`${pathname}?${q.toString()}`, { scroll: false });
    },
    [params, pathname, router],
  );

  const refreshAll = () => {
    runs.mutate();
    errors.mutate();
    run.mutate();
  };

  return (
    <div className="flex min-h-screen flex-col gap-4 bg-zinc-950 p-4 text-white sm:p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Workflow className="h-6 w-6 text-sky-400" aria-hidden />
          <div>
            <h1 className="text-xl font-bold">Pipeline Runs</h1>
            <p className="text-sm text-zinc-400">Every search, every job, every stage — and why anything failed.</p>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span className="flex items-center gap-1.5 text-xs text-zinc-400">
            <span
              className={`h-2 w-2 rounded-full ${live ? "animate-pulse bg-emerald-400" : "bg-zinc-600"}`}
              aria-hidden
            />
            {live ? "Live" : socketConnected ? "Polling every 5s (Redis down)" : "Polling every 5s"}
          </span>
          <button
            type="button"
            onClick={refreshAll}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-800 px-3 py-1.5 text-xs text-zinc-300 hover:border-zinc-600"
          >
            <RefreshCw className="h-3.5 w-3.5" aria-hidden /> Refresh
          </button>
        </div>
      </header>

      <SystemHealthBar />

      <div className="grid flex-1 gap-4 lg:grid-cols-[320px_minmax(0,1fr)]">
        <aside className="min-w-0 rounded-2xl border border-zinc-800 bg-zinc-900/30 p-2">
          <div role="tablist" className="mb-2 grid grid-cols-2 gap-1 rounded-xl bg-zinc-900 p-1">
            {(["runs", "errors"] as const).map((t) => (
              <button
                key={t}
                type="button"
                role="tab"
                aria-selected={tab === t}
                onClick={() => setQuery({ tab: t === "runs" ? null : t })}
                className={`rounded-lg px-3 py-1.5 text-sm font-medium transition ${
                  tab === t ? "bg-zinc-700 text-white" : "text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {t === "runs" ? "Runs" : "Errors"}
                {t === "errors" && errors.data && errors.data.length > 0 && (
                  <span className="ml-1.5 rounded-full bg-red-500/20 px-1.5 text-[11px] text-red-300">
                    {errors.data.length >= 50 ? "50+" : errors.data.length}
                  </span>
                )}
              </button>
            ))}
          </div>

          <div className="max-h-[70vh] overflow-y-auto lg:max-h-[calc(100vh-260px)]">
            {tab === "runs" ? (
              runs.error ? (
                <p className="px-2 py-6 text-sm text-red-300">Couldn&apos;t load runs: {String(runs.error.message)}</p>
              ) : !runs.data ? (
                <Loader2 className="mx-auto my-8 h-5 w-5 animate-spin text-zinc-500" aria-label="Loading runs" />
              ) : (
                <RunList
                  runs={runs.data}
                  selectedRunId={selectedRunId}
                  onSelect={(id) => setQuery({ run: id, job: null })}
                />
              )
            ) : errors.error ? (
              <p className="px-2 py-6 text-sm text-red-300">Couldn&apos;t load errors: {String(errors.error.message)}</p>
            ) : !errors.data ? (
              <Loader2 className="mx-auto my-8 h-5 w-5 animate-spin text-zinc-500" aria-label="Loading errors" />
            ) : (
              <ErrorsFeed
                events={errors.data}
                onOpen={(runId, jobId) => setQuery({ run: runId, job: jobId, tab: null })}
              />
            )}
          </div>
        </aside>

        <main className="min-w-0 rounded-2xl border border-zinc-800 bg-zinc-900/30 p-4 sm:p-5">
          {!selectedRunId ? (
            <p className="py-16 text-center text-sm text-zinc-500">
              {runs.data ? "No runs yet — start a search from the Dashboard." : "Loading…"}
            </p>
          ) : run.error ? (
            <p className="py-16 text-center text-sm text-red-300">
              Couldn&apos;t load this run: {String(run.error.message)}
            </p>
          ) : !run.data ? (
            <Loader2 className="mx-auto my-16 h-6 w-6 animate-spin text-zinc-500" aria-label="Loading run" />
          ) : (
            <RunDetail
              run={run.data}
              selectedJobId={jobParam}
              onSelectJob={(jobId) => setQuery({ run: selectedRunId, job: jobId })}
            />
          )}
        </main>
      </div>
    </div>
  );
}

export default function RunsPage() {
  // useSearchParams needs a Suspense boundary for static rendering.
  return (
    <Suspense fallback={<div className="min-h-screen bg-zinc-950" />}>
      <RunsView />
    </Suspense>
  );
}
