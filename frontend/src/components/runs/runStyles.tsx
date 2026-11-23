import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  Clock,
  Flag,
  Info,
  ListChecks,
  Loader2,
  PlayCircle,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import { format, formatDistanceToNowStrict } from "date-fns";

import type { JobRunState, PipelineEvent, RunStatus, StageState } from "@/types";

export interface Tone {
  label: string;
  icon: LucideIcon;
  /** Text + border + background classes for a pill/chip. */
  pill: string;
  /** Text colour for a bare icon. */
  text: string;
  spin?: boolean;
}

const tones = {
  sky: { pill: "border-sky-500/30 bg-sky-500/10 text-sky-300", text: "text-sky-400" },
  emerald: { pill: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300", text: "text-emerald-400" },
  red: { pill: "border-red-500/40 bg-red-500/10 text-red-300", text: "text-red-400" },
  amber: { pill: "border-amber-500/40 bg-amber-500/10 text-amber-300", text: "text-amber-400" },
  zinc: { pill: "border-zinc-700 bg-zinc-800/60 text-zinc-400", text: "text-zinc-500" },
};

export const RUN_STATUS: Record<RunStatus, Tone> = {
  running: { label: "Running", icon: Loader2, spin: true, ...tones.sky },
  failed: { label: "Failed", icon: XCircle, ...tones.red },
  attention: { label: "Needs attention", icon: AlertTriangle, ...tones.amber },
  awaiting: { label: "Awaiting your pick", icon: ListChecks, ...tones.sky },
  done: { label: "Done", icon: CheckCircle2, ...tones.emerald },
};

export const JOB_STATE: Record<JobRunState, Tone> = {
  running: { label: "Running", icon: Loader2, spin: true, ...tones.sky },
  waiting: { label: "Queued", icon: Clock, ...tones.zinc },
  stalled: { label: "Stalled", icon: AlertTriangle, ...tones.amber },
  failed: { label: "Failed", icon: XCircle, ...tones.red },
  needs_review: { label: "Needs review", icon: Flag, ...tones.amber },
  warning: { label: "Warning", icon: AlertTriangle, ...tones.amber },
  applied: { label: "Applied", icon: CheckCircle2, ...tones.emerald },
  pending: { label: "Not started", icon: CircleDashed, ...tones.zinc },
};

export const STAGE_STATE: Record<StageState | "queued" | "stuck", Tone> = {
  done: { label: "Done", icon: CheckCircle2, ...tones.emerald },
  running: { label: "Running", icon: Loader2, spin: true, ...tones.sky },
  failed: { label: "Failed", icon: XCircle, ...tones.red },
  warning: { label: "Warning", icon: AlertTriangle, ...tones.amber },
  pending: { label: "Not reached", icon: CircleDashed, ...tones.zinc },
  queued: { label: "Queued", icon: Clock, ...tones.zinc },
  stuck: { label: "Stuck", icon: Clock, ...tones.amber },
};

export const EVENT_STATUS: Record<PipelineEvent["status"], Tone> = {
  started: { label: "Started", icon: PlayCircle, ...tones.sky },
  succeeded: { label: "Succeeded", icon: CheckCircle2, ...tones.emerald },
  failed: { label: "Failed", icon: XCircle, ...tones.red },
  warning: { label: "Warning", icon: AlertTriangle, ...tones.amber },
  info: { label: "Info", icon: Info, ...tones.zinc },
};

export const STAGE_LABEL: Record<string, string> = {
  search: "Search",
  scrape: "Scrape",
  research: "Research",
  resume: "Resume",
  apply: "Apply",
  gmail: "Gmail",
  queue: "Queue",
  api: "API",
  worker: "Worker",
  manual: "Manual",
};

export const JOB_STAGES = ["scrape", "research", "resume", "apply"] as const;

export function Pill({ tone, label, className = "" }: { tone: Tone; label?: string; className?: string }) {
  const Icon = tone.icon;
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-medium ${tone.pill} ${className}`}
    >
      <Icon className={`h-3.5 w-3.5 ${tone.spin ? "animate-spin" : ""}`} aria-hidden />
      {label ?? tone.label}
    </span>
  );
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "—";
  return `${formatDistanceToNowStrict(new Date(iso))} ago`;
}

export function clockTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return format(new Date(iso), "HH:mm:ss");
}

export function fullTime(iso: string | null | undefined): string {
  if (!iso) return "";
  return format(new Date(iso), "d MMM yyyy, HH:mm:ss");
}

export function formatDuration(ms: number | null | undefined): string | null {
  if (ms == null) return null;
  if (ms < 1000) return `${ms}ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)}s`;
  const m = Math.floor(s / 60);
  return `${m}m ${Math.round(s % 60)}s`;
}

export function jobLabel(job: {
  role_title?: string | null;
  company_name?: string | null;
  source_url?: string | null;
}): { title: string; subtitle: string } {
  if (job.role_title || job.company_name) {
    return { title: job.role_title || "Unknown role", subtitle: job.company_name || "Unknown company" };
  }
  if (job.source_url) {
    try {
      const url = new URL(job.source_url);
      return { title: "Listing not scraped", subtitle: `${url.hostname}${url.pathname}` };
    } catch {
      return { title: "Listing not scraped", subtitle: job.source_url };
    }
  }
  return { title: "Unknown listing", subtitle: "" };
}
