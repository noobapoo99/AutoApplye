export enum ApplicationStatus {
  discovered = "discovered",
  researching = "researching",
  resume_editing = "resume_editing",
  flagged_human = "flagged_human",
  applying = "applying",
  applied = "applied",
  email_received = "email_received",
  interview = "interview",
  rejected = "rejected",
  withdrawn = "withdrawn",
}

export interface EmailThread {
  id: string;
  application_id: string;
  gmail_thread_id: string;
  subject: string;
  sender: string;
  classification:
    | "interview_invite"
    | "rejection"
    | "assessment"
    | "follow_up_needed"
    | "other";
  ai_summary: string | null;
  draft_followup: string | null;
  received_at: string | null;
  dlq_attempts: number;
}

export interface Application {
  id: string;
  job_id: string;
  company_name: string;
  role_title: string;
  status: ApplicationStatus;
  match_score: number | null;
  applied_at: string | null;
  last_updated: string | null;
  resume_version_id?: string | null;
  flagged_reason?: string | null;
  hallucination_score?: number | null;
  notes?: string | null;
  form_fill_result?: Record<string, unknown> | null;
  email_threads?: EmailThread[];
}

export interface FlaggedJob {
  id: string;
  job_id: string;
  company_name: string;
  role_title: string;
  status: ApplicationStatus;
  match_score: number | null;
  flagged_reason: string | null;
  hallucination_score: number | null;
  resume_version_id: string | null;
  /** The job's apply page (or posting), for applying by hand. */
  apply_url?: string | null;
  /** The latest fact check: which criteria failed, or unavailable if it couldn't run. */
  fact_check?: {
    stage: string;
    score: number | null;
    max_score: number | null;
    failed: string[] | null;
    unavailable: boolean;
  } | null;
  last_updated: string | null;
}

export interface ApplicationDetail {
  application: Application;
  email_threads: EmailThread[];
}

export interface Stats {
  total_applications: number;
  status_breakdown: Record<string, number>;
  avg_match_score: number;
  cache_connected: boolean;
}

export interface LogEvent {
  event: string;
  timestamp: string;
  pipeline_id?: string;
  query?: string;
  max_jobs?: number;
  strategy?: string;
  jobs_found?: number;
  error?: string;
  job_id?: string;
  application_id?: string;
  status?: string;
  [key: string]: unknown;
}

export interface ResumeStatus {
  uploaded: boolean;
  filename?: string;
  size_bytes?: number;
  last_modified?: string;
}

export interface UserProfile {
  full_name: string;
  first_name: string;
  last_name: string;
  email: string;
  phone: string;
  linkedin_url: string;
  github_url?: string;
}

// ---------------------------------------------------------------------------
// Run tracking (Runs page)
// ---------------------------------------------------------------------------

export type StageName = "search" | "scrape" | "research" | "resume" | "apply";
export type StageState = "pending" | "queued" | "running" | "done" | "warning" | "failed";
export type JobRunState =
  | "pending"
  | "running"
  | "waiting"
  | "stalled"
  | "failed"
  | "needs_review"
  | "warning"
  | "applied";
export type RunStatus = "running" | "failed" | "attention" | "awaiting" | "done";

export interface StageSummary {
  state: StageState;
  message?: string;
  error?: string | null;
  hint?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  event_id?: string;
  progress?: string;
  progress_data?: { step?: number; total_steps?: number } | null;
}

export interface JobRun {
  job_id: string;
  company_name: string | null;
  role_title: string | null;
  source_url: string | null;
  state: JobRunState;
  detail: string;
  hint: string | null;
  current_stage: StageName | null;
  waiting_for_worker: string | null;
  updated_at: string | null;
  stages: Record<"scrape" | "research" | "resume" | "apply", StageSummary>;
}

export interface RunSummary {
  id: string;
  kind: "search" | "manual" | string;
  query: string | null;
  params: Record<string, unknown> | null;
  created_at: string;
  updated_at: string;
  status: RunStatus;
  search: StageSummary;
  job_count: number;
  job_states: Partial<Record<JobRunState, number>>;
  error_count: number;
  result_counts: Partial<Record<SearchResultStatus, number>>;
}

export interface PipelineEvent {
  id: string;
  run_id: string | null;
  job_id: string | null;
  stage: string;
  status: "started" | "succeeded" | "failed" | "warning" | "info";
  message: string;
  error: string | null;
  error_type?: string | null;
  traceback?: string | null;
  data?: Record<string, unknown> | null;
  hint?: string | null;
  duration_ms: number | null;
  created_at: string;
  job?: { company_name: string; role_title: string; source_url: string } | null;
}

export type SearchResultStatus = "new" | "started" | "dismissed";

/** A listing a search found (preview only, nothing scraped yet). */
export interface SearchResult {
  id: string;
  run_id: string;
  url: string;
  title: string;
  role_title: string | null;
  company_name: string | null;
  location: string | null;
  snippet: string | null;
  rank: number;
  status: SearchResultStatus;
  job_id: string | null;
  /** Run that tracks this listing's job (may be an earlier search). */
  job_run_id: string | null;
  created_at: string | null;
}

export interface RunDetail extends RunSummary {
  jobs: JobRun[];
  run_events: PipelineEvent[];
  results: SearchResult[];
}

export interface HealthCheck {
  name: string;
  ok: boolean;
  detail: string;
  last_seen?: string | null;
}

export interface SystemHealth {
  ok: boolean;
  checked_at: string;
  services: HealthCheck[];
  workers: HealthCheck[];
}
