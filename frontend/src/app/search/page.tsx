"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import useSWR, { useSWRConfig } from "swr";
import { isAxiosError } from "axios";
import { AlertTriangle, ArrowRight, CheckCircle2, EyeOff, Loader2, MapPin, Play, Search, X } from "lucide-react";

import {
  dismissResults,
  getResumeStatus,
  getRun,
  getRuns,
  restoreResults,
  startResults,
  triggerJobSearch,
} from "@/lib/api";
import { useLiveRefresh } from "@/lib/useLiveRefresh";
import type { RunDetail, RunSummary, SearchResultStatus } from "@/types";
import { ResultCard } from "@/components/search/ResultCard";
import { StrategyPicker, useStrategyChoice } from "@/components/search/StrategyPicker";
import { Hint } from "@/components/runs/EventTimeline";
import { fullTime, timeAgo } from "@/components/runs/runStyles";

const COUNTS = [10, 20, 30, 50];
const TABS: { id: SearchResultStatus; label: string }[] = [
  { id: "new", label: "To review" },
  { id: "started", label: "Started" },
  { id: "dismissed", label: "Dismissed" },
];

function errorMessage(err: unknown): string {
  if (isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail) && detail[0]?.msg) return String(detail[0].msg);
    if (!err.response) return "Can't reach the API. Is the backend running?";
    return `${err.response.status} ${err.response.statusText}`;
  }
  return err instanceof Error ? err.message : String(err);
}

const LOCATION_KEY = "autoapply.searchLocation";

const EXPERIENCE_KEY = "autoapply.searchExperience";

type Experience = { min: number | null; max: number | null };

const toYears = (value: unknown): number | null =>
  typeof value === "number" ? value : typeof value === "string" && value.trim() !== "" ? Number(value) : null;

/** Experience range of a search run, if one was given. */
const runExperience = (run?: { params: Record<string, unknown> | null } | null): Experience => ({
  min: toYears(run?.params?.min_experience),
  max: toYears(run?.params?.max_experience),
});

const experienceLabel = ({ min, max }: Experience): string =>
  min !== null && max !== null
    ? `${min}–${max} yrs`
    : min !== null
      ? `${min}+ yrs`
      : max !== null
        ? `up to ${max} yrs`
        : "";

/** Location of a search run, if one was given. */
const runLocation = (run?: { params: Record<string, unknown> | null } | null) =>
  typeof run?.params?.location === "string" ? (run.params.location as string) : "";

function SearchForm({
  initialQuery,
  initialLocation,
  initialExperience,
  onSearched,
}: {
  initialQuery: string;
  initialLocation: string;
  initialExperience: Experience;
  onSearched: (runId: string) => void;
}) {
  const [query, setQuery] = useState(initialQuery);
  const [location, setLocation] = useState(initialLocation);
  const [minExp, setMinExp] = useState(initialExperience.min?.toString() ?? "");
  const [maxExp, setMaxExp] = useState(initialExperience.max?.toString() ?? "");
  const [count, setCount] = useState(10);

  // With no search selected, start from the last location used in this browser.
  useEffect(() => {
    if (initialLocation || initialExperience.min !== null || initialExperience.max !== null) return;
    try {
      const saved = window.localStorage.getItem(LOCATION_KEY);
      if (saved) setLocation(saved);
      const exp = JSON.parse(window.localStorage.getItem(EXPERIENCE_KEY) || "null");
      if (exp) {
        setMinExp(exp.min ?? "");
        setMaxExp(exp.max ?? "");
      }
    } catch {
      /* storage unavailable or bad value */
    }
  }, [initialLocation, initialExperience.min, initialExperience.max]);

  const experience: Experience = { min: toYears(minExp), max: toYears(maxExp) };
  const experienceError =
    experience.min !== null && experience.max !== null && experience.min > experience.max
      ? "Min experience can't be more than max."
      : null;
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!query.trim() || experienceError) return;
    setSubmitting(true);
    setError(null);
    try {
      const { pipeline_id } = await triggerJobSearch(query.trim(), count, location, experience);
      try {
        window.localStorage.setItem(LOCATION_KEY, location.trim());
        window.localStorage.setItem(EXPERIENCE_KEY, JSON.stringify({ min: minExp, max: maxExp }));
      } catch {
        /* storage unavailable */
      }
      onSearched(pipeline_id);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <form onSubmit={submit} className="rounded-2xl border border-zinc-800 bg-zinc-900/60 p-4">
      <div className="flex flex-col gap-3 sm:flex-row">
        <label className="relative flex-1">
          <span className="sr-only">Role or keywords</span>
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-500" aria-hidden />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Role or keywords, e.g. Python backend engineer"
            className="w-full rounded-lg border border-zinc-700 bg-zinc-950 py-2.5 pl-9 pr-3 text-sm text-white placeholder:text-zinc-500 focus:border-sky-500 focus:outline-none"
          />
        </label>
        <label className="relative sm:w-64">
          <span className="sr-only">Location</span>
          <MapPin className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-zinc-500" aria-hidden />
          <input
            value={location}
            onChange={(e) => setLocation(e.target.value)}
            placeholder="Location, e.g. Bengaluru, India or Remote"
            maxLength={100}
            className="w-full rounded-lg border border-zinc-700 bg-zinc-950 py-2.5 pl-9 pr-3 text-sm text-white placeholder:text-zinc-500 focus:border-sky-500 focus:outline-none"
          />
        </label>
        <fieldset className="flex items-center gap-1.5 text-sm text-zinc-400">
          <legend className="sr-only">Years of experience the job asks for</legend>
          <span className="whitespace-nowrap" title="Keeps jobs whose minimum experience requirement is in this range">
            Exp
          </span>
          <input
            type="number"
            inputMode="numeric"
            min={0}
            max={30}
            value={minExp}
            onChange={(e) => setMinExp(e.target.value)}
            placeholder="min"
            aria-label="Minimum years of experience"
            className="w-16 rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-2.5 text-sm text-white placeholder:text-zinc-500 focus:border-sky-500 focus:outline-none"
          />
          <span aria-hidden>–</span>
          <input
            type="number"
            inputMode="numeric"
            min={0}
            max={30}
            value={maxExp}
            onChange={(e) => setMaxExp(e.target.value)}
            placeholder="max"
            aria-label="Maximum years of experience"
            className="w-16 rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-2.5 text-sm text-white placeholder:text-zinc-500 focus:border-sky-500 focus:outline-none"
          />
          <span>yrs</span>
        </fieldset>
        <div className="flex gap-3">
          <label className="flex items-center gap-2 text-sm text-zinc-400">
            Show
            <select
              value={count}
              onChange={(e) => setCount(Number(e.target.value))}
              className="rounded-lg border border-zinc-700 bg-zinc-950 px-2 py-2.5 text-sm text-white focus:border-sky-500 focus:outline-none"
            >
              {COUNTS.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
          <button
            type="submit"
            disabled={submitting || !query.trim() || !!experienceError}
            className="inline-flex flex-1 items-center justify-center gap-2 rounded-lg bg-sky-600 px-4 py-2.5 text-sm font-medium text-white transition hover:bg-sky-500 disabled:opacity-50 sm:flex-none"
          >
            {submitting ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Search className="h-4 w-4" aria-hidden />}
            Search
          </button>
        </div>
      </div>
      <p className="mt-2 text-xs text-zinc-500">
        Shows job postings from Google Jobs in a few seconds. Nothing is scraped, tailored or applied to until you start it.
        Experience filters on what each posting asks for; postings that don't say are kept.
      </p>
      {experienceError && <p className="mt-1 text-sm text-amber-300">{experienceError}</p>}
      {error && (
        <p className="mt-2 flex items-center gap-1.5 text-sm text-red-300">
          <AlertTriangle className="h-4 w-4" aria-hidden /> Search failed: {error}
        </p>
      )}
    </form>
  );
}

function RecentSearches({
  runs,
  selectedId,
  onSelect,
}: {
  runs: RunSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  if (runs.length === 0) {
    return <p className="px-2 py-6 text-center text-sm text-zinc-500">Your searches will appear here.</p>;
  }
  return (
    <ul className="space-y-1">
      {runs.map((run) => {
        const c = run.result_counts ?? {};
        const parts = [
          c.new ? `${c.new} to review` : null,
          c.started ? `${c.started} started` : null,
        ].filter(Boolean);
        const searching = run.search.state === "running" || run.search.state === "pending";
        return (
          <li key={run.id}>
            <button
              type="button"
              onClick={() => onSelect(run.id)}
              aria-current={run.id === selectedId ? "true" : undefined}
              className={`w-full rounded-xl border px-3 py-2.5 text-left transition ${
                run.id === selectedId
                  ? "border-zinc-600 bg-zinc-800"
                  : "border-transparent hover:border-zinc-800 hover:bg-zinc-900"
              }`}
            >
              <p className="truncate text-sm font-medium text-zinc-100">
                {run.query}
                {runLocation(run) && <span className="font-normal text-zinc-400"> · {runLocation(run)}</span>}
                {experienceLabel(runExperience(run)) && (
                  <span className="font-normal text-zinc-400"> · {experienceLabel(runExperience(run))}</span>
                )}
              </p>
              <p className="mt-0.5 truncate text-xs text-zinc-400">
                {searching
                  ? "Searching…"
                  : run.search.state === "failed"
                    ? "Search failed"
                    : parts.join(" · ") || "Nothing to review"}
              </p>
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

function Results({ run, onSearchAgain }: { run: RunDetail; onSearchAgain: () => void }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const { mutate } = useSWRConfig();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const { data: resume } = useSWR("resume-status", getResumeStatus);
  const strategy = useStrategyChoice();

  const tabParam = params.get("tab");
  const tab: SearchResultStatus = tabParam === "started" || tabParam === "dismissed" ? tabParam : "new";
  const setTab = (t: SearchResultStatus) => {
    const q = new URLSearchParams(params.toString());
    if (t === "new") q.delete("tab");
    else q.set("tab", t);
    router.replace(`${pathname}?${q.toString()}`, { scroll: false });
  };

  // Reset selection and messages when switching searches.
  useEffect(() => {
    setSelected(new Set());
    setNotice(null);
    setActionError(null);
  }, [run.id]);

  const jobsById = useMemo(() => new Map(run.jobs.map((j) => [j.job_id, j])), [run.jobs]);
  const byStatus = useMemo(() => {
    const groups: Record<SearchResultStatus, typeof run.results> = { new: [], started: [], dismissed: [] };
    for (const r of run.results) groups[r.status].push(r);
    return groups;
  }, [run.results]);
  const visible = byStatus[tab];
  // Only listings still "to review" can be selected.
  const selectedIds = byStatus.new.filter((r) => selected.has(r.id)).map((r) => r.id);
  const allSelected = byStatus.new.length > 0 && selectedIds.length === byStatus.new.length;

  const refresh = () => Promise.all([mutate(`run:${run.id}`), mutate("runs")]);

  const act = async (action: () => Promise<string>) => {
    setBusy(true);
    setActionError(null);
    try {
      setNotice(await action());
      setSelected(new Set());
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      // Refresh either way: a partly failed action may still have changed listings.
      await refresh();
      setBusy(false);
    }
  };

  const start = (ids: string[]) =>
    act(async () => {
      const res = await startResults(run.id, ids, strategy.value);
      const jobs = (n: number) => `${n} job${n === 1 ? "" : "s"}`;
      if (res.queued === 0) {
        throw new Error(
          `Couldn't queue ${jobs(res.failed)} for scraping. The job queue (RabbitMQ) may be down; see the Started tab and the health bar on Runs.`,
        );
      }
      return (
        `Started ${jobs(res.queued)} with ${strategy.current.label.toLowerCase()}. The scrape worker will pick ` +
        `${res.queued === 1 ? "it" : "them"} up and hand ${res.queued === 1 ? "it" : "them"} on to research.` +
        (res.failed ? ` ${jobs(res.failed)} couldn't be queued; see the Started tab.` : "")
      );
    });
  const dismiss = (ids: string[]) =>
    act(async () => {
      const res = await dismissResults(run.id, ids);
      return `Dismissed ${res.dismissed} listing${res.dismissed === 1 ? "" : "s"}. They won't show up in future searches.`;
    });
  const restore = (id: string) =>
    act(async () => {
      await restoreResults(run.id, [id]);
      return "Listing restored to To review.";
    });

  const searching = run.search.state === "running" || run.search.state === "pending";

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words text-xl font-semibold text-white">
            “{run.query}”
            {runLocation(run) && <span className="font-normal text-zinc-400"> in {runLocation(run)}</span>}
            {experienceLabel(runExperience(run)) && (
              <span className="font-normal text-zinc-400"> · {experienceLabel(runExperience(run))} experience</span>
            )}
          </h2>
          <p className="mt-1 text-sm text-zinc-400">
            <span title={fullTime(run.created_at)}>Searched {timeAgo(run.created_at)}</span>
            {!searching && run.search.state !== "failed" && (
              <>
                {" · "}
                {run.results.length} listing{run.results.length === 1 ? "" : "s"} found
                {byStatus.new.length > 0 && ` · ${byStatus.new.length} to review`}
                {byStatus.started.length > 0 && ` · ${byStatus.started.length} started`}
              </>
            )}
          </p>
        </div>
        <Link
          href={`/runs?run=${run.id}`}
          className="inline-flex items-center gap-1 text-sm text-sky-400 hover:text-sky-300"
        >
          Open in Runs <ArrowRight className="h-3.5 w-3.5" aria-hidden />
        </Link>
      </header>

      {searching ? (
        <div aria-busy className="space-y-2">
          <p className="flex items-center gap-2 text-sm text-zinc-400">
            <Loader2 className="h-4 w-4 animate-spin text-sky-400" aria-hidden /> Searching Google Jobs…
          </p>
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-24 animate-pulse rounded-xl bg-zinc-900" />
          ))}
        </div>
      ) : run.search.state === "failed" ? (
        <div className="space-y-3 rounded-xl border border-red-500/30 bg-red-500/5 p-4">
          <p className="text-sm text-red-200">{run.search.message}</p>
          {run.search.hint && <Hint text={run.search.hint} tone="red" />}
          <div className="flex gap-3 text-sm">
            <button
              type="button"
              onClick={onSearchAgain}
              className="rounded-lg border border-zinc-700 px-3 py-1.5 text-zinc-200 hover:border-zinc-500"
            >
              Search again
            </button>
            <Link href={`/runs?run=${run.id}`} className="py-1.5 text-sky-400 hover:text-sky-300">
              See the full error
            </Link>
          </div>
        </div>
      ) : (
        <>
          <div role="tablist" className="flex gap-1 border-b border-zinc-800">
            {TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={tab === t.id}
                onClick={() => setTab(t.id)}
                className={`-mb-px border-b-2 px-3 py-2 text-sm font-medium transition ${
                  tab === t.id ? "border-sky-500 text-white" : "border-transparent text-zinc-400 hover:text-zinc-200"
                }`}
              >
                {t.label}
                <span className="ml-1.5 rounded-full bg-zinc-800 px-1.5 text-[11px] text-zinc-400">
                  {byStatus[t.id].length}
                </span>
              </button>
            ))}
          </div>

          {notice && (
            <div className="flex items-start gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-100">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" aria-hidden />
              <span className="flex-1">
                {notice}{" "}
                {notice.startsWith("Started") && (
                  <button type="button" onClick={() => setTab("started")} className="underline hover:text-white">
                    See started jobs
                  </button>
                )}
              </span>
              <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss message">
                <X className="h-4 w-4 text-emerald-300" aria-hidden />
              </button>
            </div>
          )}
          {actionError && (
            <p className="flex items-center gap-1.5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-sm text-red-200">
              <AlertTriangle className="h-4 w-4" aria-hidden /> {actionError}
            </p>
          )}

          {tab === "new" && byStatus.new.length > 0 && (
            <div className="sticky top-0 z-10 flex flex-wrap items-center gap-3 rounded-xl border border-zinc-800 bg-zinc-950/95 px-3 py-2 backdrop-blur">
              <label className="flex cursor-pointer items-center gap-2 text-sm text-zinc-300">
                <input
                  type="checkbox"
                  aria-label="Select all listings to review"
                  checked={allSelected}
                  onChange={() => setSelected(allSelected ? new Set() : new Set(byStatus.new.map((r) => r.id)))}
                  className="h-4 w-4 accent-sky-500"
                />
                {selectedIds.length > 0 ? `${selectedIds.length} selected` : "Select all"}
              </label>
              <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
                <StrategyPicker
                  options={strategy.options}
                  value={strategy.value}
                  onChange={strategy.setValue}
                  disabled={busy}
                />
                <button
                  type="button"
                  disabled={busy || selectedIds.length === 0}
                  onClick={() => dismiss(selectedIds)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-700 px-3 py-1.5 text-sm text-zinc-300 hover:border-zinc-500 disabled:opacity-40"
                >
                  <EyeOff className="h-4 w-4" aria-hidden /> Dismiss
                </button>
                <button
                  type="button"
                  disabled={busy || selectedIds.length === 0}
                  onClick={() => start(selectedIds)}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-sky-500 disabled:opacity-40"
                >
                  {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <Play className="h-4 w-4" aria-hidden />}
                  Start pipeline{selectedIds.length > 0 ? ` (${selectedIds.length})` : ""}
                </button>
              </div>
              {strategy.current.description && (
                <p className="w-full text-xs text-zinc-500">
                  {strategy.current.label}: {strategy.current.description}
                </p>
              )}
              {resume && !resume.uploaded && selectedIds.length > 0 && (
                <p className="w-full text-xs text-amber-300">
                  No resume uploaded yet: tailoring will use a placeholder.{" "}
                  <Link href="/settings" className="underline">
                    Upload one in Settings
                  </Link>
                </p>
              )}
            </div>
          )}

          {visible.length === 0 ? (
            <p className="rounded-xl border border-dashed border-zinc-800 px-4 py-10 text-center text-sm text-zinc-500">
              {tab === "new"
                ? run.results.length === 0
                  ? "This search found no individual job listings. Try broader keywords."
                  : "Nothing left to review. Started jobs are in the Started tab."
                : tab === "started"
                  ? "Nothing started yet. Pick listings in To review and press Start pipeline."
                  : "No dismissed listings."}
            </p>
          ) : (
            <ul className="space-y-2">
              {visible.map((result) => (
                <ResultCard
                  key={result.id}
                  result={result}
                  job={result.job_id ? jobsById.get(result.job_id) : undefined}
                  selected={selected.has(result.id)}
                  busy={busy}
                  onToggle={(id) =>
                    setSelected((prev) => {
                      const next = new Set(prev);
                      if (next.has(id)) next.delete(id);
                      else next.add(id);
                      return next;
                    })
                  }
                  onRestore={restore}
                  onRetry={(id) => start([id])}
                />
              ))}
            </ul>
          )}
          {tab === "dismissed" && visible.length > 0 && (
            <p className="text-xs text-zinc-500">Dismissed listings are also hidden from future searches.</p>
          )}
        </>
      )}
    </div>
  );
}

function SearchView() {
  const router = useRouter();
  const params = useSearchParams();
  const live = useLiveRefresh();
  const runParam = params.get("run");

  const runs = useSWR("runs", () => getRuns(30), { refreshInterval: live ? 30000 : 5000 });
  const searches = useMemo(() => (runs.data ?? []).filter((r) => r.kind === "search"), [runs.data]);
  const selectedId = runParam ?? searches[0]?.id ?? null;

  const run = useSWR(selectedId ? `run:${selectedId}` : null, () => getRun(selectedId!), {
    // Poll quickly while the search itself is running, then slow down.
    refreshInterval: (data) =>
      !data || data.search.state === "running" || data.search.state === "pending" ? 1500 : live ? 30000 : 5000,
  });

  const select = useCallback((id: string) => router.push(`/search?run=${id}`, { scroll: false }), [router]);
  const onSearched = useCallback(
    (id: string) => {
      runs.mutate();
      select(id);
    },
    [runs, select],
  );

  return (
    <div className="flex min-h-full flex-col gap-4 bg-zinc-950 p-4 text-white sm:p-6">
      <header>
        <h1 className="text-xl font-bold">Find jobs</h1>
        <p className="text-sm text-zinc-400">
          Search first, then choose which listings go through research, resume tailoring and applying.
        </p>
      </header>

      <SearchForm
        key={`${run.data?.query ?? "new"}|${runLocation(run.data)}|${experienceLabel(runExperience(run.data))}`}
        initialQuery={run.data?.query ?? ""}
        initialLocation={runLocation(run.data)}
        initialExperience={runExperience(run.data)}
        onSearched={onSearched}
      />

      <div className="grid flex-1 gap-4 lg:grid-cols-[260px_minmax(0,1fr)]">
        <aside className="min-w-0 rounded-2xl border border-zinc-800 bg-zinc-900/30 p-2">
          <h2 className="px-2 pb-2 pt-1 text-xs font-semibold uppercase tracking-wider text-zinc-500">
            Recent searches
          </h2>
          <div className="max-h-[40vh] overflow-y-auto lg:max-h-[55vh]">
            {runs.data ? (
              <RecentSearches runs={searches} selectedId={selectedId} onSelect={select} />
            ) : runs.error ? (
              <p className="px-2 py-6 text-sm text-red-300">Couldn&apos;t load searches: {errorMessage(runs.error)}</p>
            ) : (
              <Loader2 className="mx-auto my-6 h-5 w-5 animate-spin text-zinc-500" aria-label="Loading searches" />
            )}
          </div>
        </aside>

        <main className="min-w-0 rounded-2xl border border-zinc-800 bg-zinc-900/30 p-4 sm:p-5">
          {!selectedId ? (
            <div className="py-16 text-center text-sm text-zinc-500">
              <Search className="mx-auto mb-3 h-8 w-8 opacity-40" aria-hidden />
              {runs.data ? "Search for a role above to see listings." : "Loading…"}
            </div>
          ) : run.error ? (
            <p className="py-16 text-center text-sm text-red-300">Couldn&apos;t load this search: {errorMessage(run.error)}</p>
          ) : !run.data ? (
            <Loader2 className="mx-auto my-16 h-6 w-6 animate-spin text-zinc-500" aria-label="Loading results" />
          ) : (
            <Results
              run={run.data}
              onSearchAgain={() =>
                run.data?.query &&
                triggerJobSearch(
                  run.data.query,
                  Number(run.data.params?.max_jobs) || 10,
                  runLocation(run.data),
                  runExperience(run.data),
                )
                  .then(({ pipeline_id }) => onSearched(pipeline_id))
                  .catch(() => run.mutate())
              }
            />
          )}
        </main>
      </div>
    </div>
  );
}

export default function SearchPage() {
  // useSearchParams needs a Suspense boundary for static rendering.
  return (
    <Suspense fallback={<div className="min-h-full bg-zinc-950" />}>
      <SearchView />
    </Suspense>
  );
}
