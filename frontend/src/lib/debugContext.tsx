"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
} from "react";

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type DebugLevel = "error" | "warn" | "info" | "success";

export interface DebugEntry {
  id: string;
  type: "api" | "websocket" | "error";
  level: DebugLevel;
  timestamp: string;
  label: string;
  detail?: string;
  payload?: unknown;
}

interface DebugActions {
  addEntry: (entry: Omit<DebugEntry, "id" | "timestamp">) => void;
  clearAll: () => void;
}

interface DebugState {
  entries: DebugEntry[];
  errorCount: number;
}

/** The debug drawer and interceptor only mount when this is true. */
export const DEBUG_UI_ENABLED =
  process.env.NODE_ENV !== "production" ||
  process.env.NEXT_PUBLIC_DEBUG === "true";

const MAX_ENTRIES = 300;

// ---------------------------------------------------------------------------
// Context
//
// Split in two so components that only log (useAgentLogs, the Axios
// interceptor) hold a stable value and don't re-render on every new entry.
// ---------------------------------------------------------------------------

const DebugActionsContext = createContext<DebugActions | null>(null);
const DebugStateContext = createContext<DebugState | null>(null);

let _uidCounter = 0;
const uid = () => `dbg-${Date.now()}-${_uidCounter++}`;

export function DebugProvider({ children }: { children: React.ReactNode }) {
  const [entries, setEntries] = useState<DebugEntry[]>([]);

  const addEntry = useCallback(
    (entry: Omit<DebugEntry, "id" | "timestamp">) => {
      const newEntry: DebugEntry = {
        ...entry,
        id: uid(),
        timestamp: new Date().toISOString(),
      };
      setEntries((prev) => [newEntry, ...prev].slice(0, MAX_ENTRIES));
    },
    [],
  );

  const clearAll = useCallback(() => setEntries([]), []);

  const actions = useMemo(() => ({ addEntry, clearAll }), [addEntry, clearAll]);

  const state = useMemo(
    () => ({
      entries,
      errorCount: entries.filter((e) => e.level === "error").length,
    }),
    [entries],
  );

  return (
    <DebugActionsContext.Provider value={actions}>
      <DebugStateContext.Provider value={state}>{children}</DebugStateContext.Provider>
    </DebugActionsContext.Provider>
  );
}

/** Stable logging actions — use this when you only need to add entries. */
export function useDebugActions(): DebugActions {
  const ctx = useContext(DebugActionsContext);
  if (!ctx) throw new Error("useDebugActions must be used within DebugProvider");
  return ctx;
}

/** Entries plus actions — re-renders whenever an entry is added. */
export function useDebug(): DebugActions & DebugState {
  const actions = useDebugActions();
  const state = useContext(DebugStateContext);
  if (!state) throw new Error("useDebug must be used within DebugProvider");
  return { ...actions, ...state };
}
