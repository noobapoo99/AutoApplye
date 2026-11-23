"use client";

/**
 * AxiosDebugInterceptor
 *
 * Mount this component once inside DebugProvider. It registers request/
 * response interceptors on the app's Axios instance (`api`) so every HTTP
 * call appears in the debug drawer.
 */

import { useEffect } from "react";
import { api } from "@/lib/api";
import { useDebugActions } from "@/lib/debugContext";

export function AxiosDebugInterceptor() {
  const { addEntry } = useDebugActions();

  useEffect(() => {
    const reqId = api.interceptors.request.use((config) => {
      // Tag the request with a start time so we can compute duration later
      (config as typeof config & { _t: number })._t = Date.now();
      addEntry({
        type: "api",
        level: "info",
        label: `${config.method?.toUpperCase() ?? "?"} ${config.url}`,
        detail: "Request sent",
        payload: {
          method: config.method,
          url: config.url,
          params: config.params,
          data: config.data,
        },
      });
      return config;
    });

    const resId = api.interceptors.response.use(
      (response) => {
        const start =
          (response.config as typeof response.config & { _t?: number })._t ?? 0;
        const ms = start ? Date.now() - start : null;
        addEntry({
          type: "api",
          level: "success",
          label: `${response.status} ${response.config.method?.toUpperCase() ?? "?"} ${response.config.url}`,
          detail: ms ? `${ms}ms` : "OK",
          payload: response.data,
        });
        return response;
      },
      (error) => {
        const config = error.config ?? {};
        const res = error.response;
        const start = (config as typeof config & { _t?: number })._t ?? 0;
        const ms = start ? Date.now() - start : null;
        addEntry({
          type: "api",
          level: "error",
          label: `${res?.status ?? "ERR"} ${config.method?.toUpperCase() ?? "?"} ${config.url ?? "unknown"}`,
          detail: ms ? `${ms}ms — ${error.message}` : error.message,
          payload: {
            status: res?.status,
            statusText: res?.statusText,
            data: res?.data,
            message: error.message,
          },
        });
        return Promise.reject(error);
      },
    );

    return () => {
      api.interceptors.request.eject(reqId);
      api.interceptors.response.eject(resId);
    };
  }, [addEntry]);

  return null;
}
