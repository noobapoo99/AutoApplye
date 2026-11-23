"use client";

import { useEffect, useState } from "react";
import {
  AlertTriangle,
  Bug,
  ChevronDown,
  ChevronRight,
  Globe,
  Radio,
  Trash2,
  X,
} from "lucide-react";
import { useDebug, type DebugEntry, type DebugLevel } from "@/lib/debugContext";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const fmtTime = (iso: string) =>
  new Date(iso).toTimeString().slice(0, 8);

const levelConfig: Record<
  DebugLevel,
  { bg: string; text: string; dot: string; border: string }
> = {
  error: {
    bg: "bg-red-950/60",
    text: "text-red-300",
    dot: "bg-red-400",
    border: "border-red-900/60",
  },
  warn: {
    bg: "bg-yellow-950/50",
    text: "text-yellow-300",
    dot: "bg-yellow-400",
    border: "border-yellow-900/50",
  },
  info: {
    bg: "bg-zinc-900/40",
    text: "text-zinc-300",
    dot: "bg-sky-500",
    border: "border-zinc-800/60",
  },
  success: {
    bg: "bg-emerald-950/40",
    text: "text-emerald-300",
    dot: "bg-emerald-400",
    border: "border-emerald-900/50",
  },
};

const typeIcon = {
  api: <Globe className="h-3 w-3" />,
  websocket: <Radio className="h-3 w-3" />,
  error: <AlertTriangle className="h-3 w-3" />,
};

type TabFilter = "all" | "error" | "api" | "websocket";

// ---------------------------------------------------------------------------
// Single entry row
// ---------------------------------------------------------------------------

function EntryRow({ entry }: { entry: DebugEntry }) {
  const [expanded, setExpanded] = useState(false);
  const cfg = levelConfig[entry.level];
  const hasPayload = entry.payload !== undefined;

  return (
    <div
      className={`border-b ${cfg.border} ${cfg.bg} transition-colors`}
    >
      <button
        className="w-full flex items-start gap-2.5 px-4 py-2.5 text-left hover:brightness-110 transition-all"
        onClick={() => hasPayload && setExpanded((v) => !v)}
      >
        {/* dot */}
        <span
          className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${cfg.dot}`}
        />

        {/* timestamp */}
        <span className="shrink-0 font-mono text-[10px] text-zinc-500 w-16 pt-0.5">
          {fmtTime(entry.timestamp)}
        </span>

        {/* type icon */}
        <span className={`shrink-0 mt-0.5 ${cfg.text}`}>
          {typeIcon[entry.type]}
        </span>

        {/* label + detail */}
        <span className="flex-1 min-w-0">
          <span className={`block text-xs font-medium font-mono ${cfg.text} truncate`}>
            {entry.label}
          </span>
          {entry.detail && (
            <span className="block text-[11px] text-zinc-500 truncate mt-0.5">
              {entry.detail}
            </span>
          )}
        </span>

        {/* expand chevron */}
        {hasPayload && (
          <span className="shrink-0 text-zinc-600 mt-0.5">
            {expanded ? (
              <ChevronDown className="h-3 w-3" />
            ) : (
              <ChevronRight className="h-3 w-3" />
            )}
          </span>
        )}
      </button>

      {/* expanded payload */}
      {expanded && hasPayload && (
        <pre className="px-4 pb-3 pt-0 text-[10px] font-mono text-zinc-400 bg-zinc-950/60 overflow-x-auto whitespace-pre-wrap break-all max-h-60 overflow-y-auto">
          {JSON.stringify(entry.payload, null, 2)}
        </pre>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main Drawer
// ---------------------------------------------------------------------------

export function DebugDrawer() {
  const { entries, errorCount, clearAll } = useDebug();
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<TabFilter>("all");
  const [prevErrorCount, setPrevErrorCount] = useState(0);
  const [shake, setShake] = useState(false);

  // Shake badge when new errors arrive
  useEffect(() => {
    if (errorCount > prevErrorCount) {
      setShake(true);
      const t = setTimeout(() => setShake(false), 600);
      setPrevErrorCount(errorCount);
      return () => clearTimeout(t);
    }
    // Count went down (e.g. after Clear): resync so the next error shakes again.
    if (errorCount < prevErrorCount) setPrevErrorCount(errorCount);
  }, [errorCount, prevErrorCount]);

  const filtered = entries.filter((e) => {
    if (tab === "all") return true;
    if (tab === "error") return e.level === "error" || e.level === "warn";
    return e.type === tab;
  });

  const tabCounts = {
    all: entries.length,
    error: entries.filter((e) => e.level === "error" || e.level === "warn").length,
    api: entries.filter((e) => e.type === "api").length,
    websocket: entries.filter((e) => e.type === "websocket").length,
  };

  return (
    <>
      {/* ----------------------------------------------------------------- */}
      {/* Floating trigger button                                            */}
      {/* ----------------------------------------------------------------- */}
      <button
        id="debug-drawer-trigger"
        onClick={() => setOpen((v) => !v)}
        className={`
          fixed bottom-5 right-5 z-50 flex items-center gap-2 
          rounded-full bg-zinc-900 border border-zinc-700 
          px-4 py-2.5 shadow-2xl text-xs font-mono font-medium 
          text-zinc-300 hover:bg-zinc-800 hover:border-zinc-500
          transition-all duration-200
          ${shake ? "animate-[shake_0.4s_ease-in-out]" : ""}
        `}
        aria-label="Toggle debug drawer"
      >
        <Bug className="h-3.5 w-3.5 text-sky-400" />
        <span>Debug</span>
        {errorCount > 0 && (
          <span className="flex h-4 min-w-4 items-center justify-center rounded-full bg-red-500 px-1 text-[10px] font-bold text-white">
            {errorCount > 99 ? "99+" : errorCount}
          </span>
        )}
      </button>

      {/* ----------------------------------------------------------------- */}
      {/* Backdrop                                                           */}
      {/* ----------------------------------------------------------------- */}
      {open && (
        <div
          className="fixed inset-0 z-40 bg-black/20 backdrop-blur-sm"
          onClick={() => setOpen(false)}
        />
      )}

      {/* ----------------------------------------------------------------- */}
      {/* Drawer panel                                                       */}
      {/* ----------------------------------------------------------------- */}
      <div
        className={`
          fixed bottom-0 left-0 right-0 z-50
          flex flex-col
          bg-zinc-950 border-t border-zinc-800
          shadow-[0_-8px_40px_rgba(0,0,0,0.6)]
          transition-transform duration-300 ease-in-out
          ${open ? "translate-y-0" : "translate-y-full"}
        `}
        style={{ height: "55vh", maxHeight: "640px" }}
      >
        {/* Header */}
        <div className="flex items-center gap-3 px-4 py-3 border-b border-zinc-800 shrink-0">
          <Bug className="h-4 w-4 text-sky-400 shrink-0" />
          <span className="font-mono text-sm font-semibold text-white">
            Debug Panel
          </span>

          {/* Tabs */}
          <div className="flex gap-1 ml-2">
            {(["all", "error", "api", "websocket"] as TabFilter[]).map((t) => (
              <button
                key={t}
                onClick={() => setTab(t)}
                className={`
                  flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-mono transition-colors
                  ${tab === t
                    ? "bg-zinc-700 text-white"
                    : "text-zinc-500 hover:text-zinc-300 hover:bg-zinc-800/60"
                  }
                `}
              >
                {t === "error" && <AlertTriangle className="h-3 w-3 text-red-400" />}
                {t === "api" && <Globe className="h-3 w-3 text-sky-400" />}
                {t === "websocket" && <Radio className="h-3 w-3 text-emerald-400" />}
                <span className="capitalize">{t === "websocket" ? "WS" : t}</span>
                {tabCounts[t] > 0 && (
                  <span
                    className={`rounded px-1 text-[10px] font-bold
                    ${t === "error" && tabCounts[t] > 0
                      ? "bg-red-900/60 text-red-300"
                      : "bg-zinc-700 text-zinc-400"
                    }`}
                  >
                    {tabCounts[t]}
                  </span>
                )}
              </button>
            ))}
          </div>

          {/* Actions */}
          <div className="ml-auto flex items-center gap-2">
            <button
              onClick={clearAll}
              className="flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-mono text-zinc-500 hover:text-zinc-300 hover:bg-zinc-800 transition-colors"
              title="Clear all"
            >
              <Trash2 className="h-3 w-3" />
              Clear
            </button>
            <button
              onClick={() => setOpen(false)}
              className="rounded-md p-1.5 text-zinc-500 hover:text-zinc-300 hover:bg-zinc-800 transition-colors"
              aria-label="Close debug drawer"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Summary strip (errors + warnings count) */}
        {(tabCounts.error > 0) && (
          <div className="flex items-center gap-3 px-4 py-1.5 bg-red-950/30 border-b border-red-900/40 shrink-0">
            <AlertTriangle className="h-3.5 w-3.5 text-red-400 shrink-0" />
            <span className="text-xs font-mono text-red-300">
              {tabCounts.error} error{tabCounts.error !== 1 ? "s" : ""} detected
            </span>
          </div>
        )}

        {/* Entry list */}
        <div className="flex-1 overflow-y-auto">
          {filtered.length === 0 ? (
            <div className="flex flex-col items-center justify-center h-full gap-3 text-zinc-600">
              <Bug className="h-8 w-8 opacity-30" />
              <p className="text-sm font-mono">
                {tab === "error"
                  ? "No errors yet 🎉"
                  : "No events captured yet"}
              </p>
            </div>
          ) : (
            filtered.map((entry) => (
              <EntryRow key={entry.id} entry={entry} />
            ))
          )}
        </div>

        {/* Footer */}
        <div className="px-4 py-2 border-t border-zinc-800 shrink-0 flex items-center justify-between">
          <span className="text-[10px] font-mono text-zinc-600">
            {entries.length} event{entries.length !== 1 ? "s" : ""} captured (last 300)
          </span>
          <span className="text-[10px] font-mono text-zinc-700">
            AutoApplye Debug Console
          </span>
        </div>
      </div>

      <style jsx global>{`
        @keyframes shake {
          0%, 100% { transform: translateX(0); }
          20% { transform: translateX(-4px); }
          40% { transform: translateX(4px); }
          60% { transform: translateX(-3px); }
          80% { transform: translateX(3px); }
        }
      `}</style>
    </>
  );
}
