"use client";

import { useEffect, useState } from "react";
import useSWR from "swr";

import { getStrategies, type StrategyName, type StrategyOption } from "@/lib/api";

const STORAGE_KEY = "autoapply.resumeStrategy";

// Used if the API can't be reached, so the picker still works.
const FALLBACK: StrategyOption[] = [
  { name: "keyword_injection", label: "Keyword injection", description: "" },
  { name: "summary_rewrite", label: "Summary rewrite", description: "" },
  { name: "skills_reorder", label: "Skills reorder", description: "" },
];

/** The resume strategy to start jobs with; remembers the last choice in this browser. */
export function useStrategyChoice() {
  const { data } = useSWR("strategies", getStrategies, { revalidateOnFocus: false });
  const options = data?.strategies?.length ? data.strategies : FALLBACK;
  const [value, setValueState] = useState<StrategyName | null>(null);

  useEffect(() => {
    try {
      const saved = window.localStorage.getItem(STORAGE_KEY);
      if (saved) setValueState(saved);
    } catch {
      /* storage unavailable */
    }
  }, []);

  const setValue = (next: StrategyName) => {
    setValueState(next);
    try {
      window.localStorage.setItem(STORAGE_KEY, next);
    } catch {
      /* storage unavailable */
    }
  };

  // A saved choice that no longer exists falls back to the server default.
  const resolved =
    value && options.some((o) => o.name === value) ? value : (data?.default ?? options[0].name);
  const current = options.find((o) => o.name === resolved) ?? options[0];
  return { options, value: resolved, current, setValue };
}

export function StrategyPicker({
  options,
  value,
  onChange,
  disabled,
}: {
  options: StrategyOption[];
  value: StrategyName;
  onChange: (value: StrategyName) => void;
  disabled?: boolean;
}) {
  return (
    <label className="flex items-center gap-2 text-sm text-zinc-400">
      <span className="whitespace-nowrap">Tailor resume with</span>
      <select
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value)}
        className="rounded-lg border border-zinc-700 bg-zinc-900 px-2 py-1.5 text-sm text-white focus:border-sky-500 focus:outline-none disabled:opacity-50"
      >
        {options.map((option) => (
          <option key={option.name} value={option.name}>
            {option.label}
          </option>
        ))}
      </select>
    </label>
  );
}
