"use client";

import { useEffect, useRef } from "react";
import { useSWRConfig } from "swr";

import { useAgentLogs } from "@/lib/websocket";

/**
 * Refetch run data (SWR keys "runs", "errors", "run:*", "events:*") when the
 * backend pushes a pipeline event. Debounced so a burst of events is one refetch.
 * Returns whether the live socket is connected.
 */
export function useLiveRefresh(): boolean {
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

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  return connected;
}
