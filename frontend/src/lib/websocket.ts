"use client";

import { useEffect, useRef, useState } from "react";
import type { LogEvent } from "@/types";
import { useDebugActions } from "@/lib/debugContext";

const RECONNECT_DELAY_MS = 3000;
const HEARTBEAT_MS = 25000;
const MAX_LOGS = 200;

function getSocketUrl(): string | null {
  const wsEnv = process.env.NEXT_PUBLIC_WS_URL?.replace(/\/$/, "");
  if (wsEnv) return `${wsEnv}/ws/logs`;

  const apiUrl = process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "");
  if (apiUrl) {
    const wsUrl = apiUrl
      .replace(/^https:\/\//, "wss://")
      .replace(/^http:\/\//, "ws://");
    return `${wsUrl}/ws/logs`;
  }

  if (typeof window !== "undefined") {
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    return `${proto}://${window.location.host}/ws/logs`;
  }

  return null;
}

export function useAgentLogs() {
  const [logs, setLogs] = useState<LogEvent[]>([]);
  const [connected, setConnected] = useState(false);
  const socketRef = useRef<WebSocket | null>(null);
  const reconnectRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const heartbeatRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const { addEntry } = useDebugActions();

  useEffect(() => {
    const socketUrl = getSocketUrl();
    let cancelled = false;

    const clearHeartbeat = () => {
      if (heartbeatRef.current) {
        clearInterval(heartbeatRef.current);
        heartbeatRef.current = null;
      }
    };

    const clearReconnect = () => {
      if (reconnectRef.current) {
        clearTimeout(reconnectRef.current);
        reconnectRef.current = null;
      }
    };

    const scheduleReconnect = () => {
      if (cancelled || reconnectRef.current || !socketUrl) return;
      reconnectRef.current = setTimeout(() => {
        reconnectRef.current = null;
        connect();
      }, RECONNECT_DELAY_MS);
    };

    const startHeartbeat = () => {
      clearHeartbeat();
      heartbeatRef.current = setInterval(() => {
        if (socketRef.current?.readyState === WebSocket.OPEN) {
          try {
            socketRef.current.send("ping");
          } catch {
            clearHeartbeat();
          }
        }
      }, HEARTBEAT_MS);
    };

    const connect = () => {
      if (!socketUrl || cancelled) return;

      const socket = new WebSocket(socketUrl);
      socketRef.current = socket;

      socket.onopen = () => {
        if (cancelled) {
          socket.close();
          return;
        }
        setConnected(true);
        startHeartbeat();
        addEntry({
          type: "websocket",
          level: "success",
          label: "WebSocket connected",
          detail: socketUrl,
        });
      };

      socket.onmessage = (event) => {
        try {
          const parsed = JSON.parse(event.data) as LogEvent;
          setLogs((current) => [...current, parsed].slice(-MAX_LOGS));

          // Route to debug drawer
          const isPipelineEvent = parsed.event === "pipeline_event";
          const isError =
            parsed.event === "pipeline_error" ||
            parsed.event?.includes("error") ||
            parsed.event?.includes("fail") ||
            (isPipelineEvent && parsed.status === "failed");

          addEntry({
            type: "websocket",
            level: isError ? "error" : isPipelineEvent && parsed.status === "warning" ? "warn" : "info",
            label: isPipelineEvent
              ? `${String(parsed.stage)} ${String(parsed.status)}: ${String(parsed.message ?? "")}`.slice(0, 140)
              : `WS: ${parsed.event}`,
            detail: parsed.error
              ? `Error: ${parsed.error}`
              : parsed.query
                ? `Query: ${parsed.query}`
                : parsed.jobs_found !== undefined
                  ? `${parsed.jobs_found} jobs`
                  : undefined,
            payload: parsed,
          });
        } catch {
          setLogs((current) =>
            [
              ...current,
              {
                event: "message",
                timestamp: new Date().toISOString(),
                payload: event.data,
              },
            ].slice(-MAX_LOGS),
          );
          addEntry({
            type: "websocket",
            level: "warn",
            label: "WS: unparseable message",
            detail: event.data?.slice(0, 200),
          });
        }
      };

      socket.onerror = () => {
        // Closing a socket that is still connecting (on unmount, and on every
        // mount in React's dev mode) fires an error event. That's us, not a fault.
        if (cancelled) return;
        setConnected(false);
        addEntry({
          type: "websocket",
          level: "error",
          label: "WebSocket error",
          detail: socketUrl ?? "unknown url",
        });
      };

      socket.onclose = () => {
        clearHeartbeat();
        setConnected(false);
        if (socketRef.current === socket) {
          socketRef.current = null;
        }
        if (!cancelled) {
          addEntry({
            type: "websocket",
            level: "warn",
            label: "WebSocket disconnected — retrying in 3s",
            detail: socketUrl ?? undefined,
          });
        }
        scheduleReconnect();
      };
    };

    if (!socketUrl) {
      setConnected(false);
      addEntry({
        type: "websocket",
        level: "error",
        label: "WebSocket URL could not be determined",
        detail: "Set NEXT_PUBLIC_WS_URL or NEXT_PUBLIC_API_URL",
      });
      return;
    }

    connect();

    return () => {
      cancelled = true;
      clearHeartbeat();
      clearReconnect();
      if (socketRef.current) {
        socketRef.current.close();
        socketRef.current = null;
      }
    };
  }, [addEntry]);

  return { logs, connected };
}
