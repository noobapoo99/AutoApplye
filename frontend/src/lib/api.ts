import axios from "axios";

import type {
  Application,
  EmailThread,
  FlaggedJob,
  PipelineEvent,
  ResumeStatus,
  RunDetail,
  RunSummary,
  SearchResult,
  Stats,
  SystemHealth,
  UserProfile,
} from "@/types";

// Exported so the debug interceptor can hook this instance: interceptors
// registered on the global `axios` object do not apply to created instances.
export const api = axios.create({
  baseURL: process.env.NEXT_PUBLIC_API_URL || "",
});

type ReviewDecision = "proceed" | "skip";
export type StrategyName =
  | "keyword_injection"
  | "skills_reorder"
  | (string & {});

export interface StrategyOption {
  name: StrategyName;
  label: string;
  description: string;
}

export async function getApplications(): Promise<Application[]> {
  const { data } = await api.get<Application[]>("/api/applications");
  return data;
}

export async function getApplicationDetail(
  id: string,
): Promise<{ application: Application; email_threads: EmailThread[] }> {
  const { data } = await api.get<Application & { email_threads?: EmailThread[] }>(
    `/api/applications/${id}`,
  );
  const { email_threads = [], ...application } = data;
  return {
    application,
    email_threads,
  };
}

export async function getFlagged(): Promise<FlaggedJob[]> {
  const { data } = await api.get<FlaggedJob[]>("/api/flagged");
  return data;
}

export async function getEmailThreads(): Promise<EmailThread[]> {
  const { data } = await api.get<EmailThread[]>("/api/emails");
  return data;
}

export async function getStats(): Promise<Stats> {
  const { data } = await api.get<Stats>("/api/stats");
  return data;
}

export async function submitReviewDecision(
  job_id: string,
  decision: ReviewDecision,
): Promise<void> {
  await api.post(`/api/jobs/review/${job_id}`, {
    job_id,
    decision,
  });
}

export async function triggerJobSearch(
  query: string,
  max_jobs = 10,
  location?: string | null,
  experience?: { min: number | null; max: number | null },
): Promise<{ pipeline_id: string }> {
  const { data } = await api.post<{
    pipeline_id: string;
    status: string;
    query: string;
  }>("/api/jobs/search", {
    query,
    max_jobs,
    location: location?.trim() || null,
    min_experience: experience?.min ?? null,
    max_experience: experience?.max ?? null,
  });

  return { pipeline_id: data.pipeline_id };
}


// ---------------------------------------------------------------------------
// Resume management
// ---------------------------------------------------------------------------

export async function getResumeStatus(): Promise<ResumeStatus> {
  const { data } = await api.get<ResumeStatus>("/api/resume/status");
  return data;
}

export async function uploadResume(file: File): Promise<ResumeStatus & { status: string }> {
  const formData = new FormData();
  formData.append("file", file);
  const { data } = await api.post<ResumeStatus & { status: string }>(
    "/api/resume/upload",
    formData,
    { headers: { "Content-Type": "multipart/form-data" } },
  );
  return data;
}


// ---------------------------------------------------------------------------
// User profile
// ---------------------------------------------------------------------------

export async function getUserProfile(): Promise<UserProfile | null> {
  const { data } = await api.get<UserProfile | Record<string, never>>("/api/user/profile");
  if (!data || Object.keys(data).length === 0) return null;
  return data as UserProfile;
}

export async function saveUserProfile(profile: UserProfile): Promise<void> {
  await api.post("/api/user/profile", profile);
}


// ---------------------------------------------------------------------------
// Advanced Flow Control
// ---------------------------------------------------------------------------

export function getResumeUrl(resumeVersionId: string): string {
  const baseUrl = process.env.NEXT_PUBLIC_API_URL || "";
  return `${baseUrl}/api/applications/resume/${resumeVersionId}`;
}

export async function updateApplicationStatus(
  applicationId: string,
  status: string
): Promise<void> {
  await api.post(`/api/applications/${applicationId}/status`, { status });
}

/** Queue a flagged job for assisted apply (the helper on your Mac opens it). */
export async function requestAssistedApply(
  applicationId: string
): Promise<{ queued: boolean; helper_running: boolean }> {
  // Answers in well under a second; don't leave the button spinning if the API is stuck.
  const { data } = await api.post(`/api/applications/${applicationId}/assist`, undefined, { timeout: 15000 });
  return data;
}

export async function rerunApplicationPipeline(
  applicationId: string
): Promise<void> {
  await api.post(`/api/applications/${applicationId}/rerun`);
}



// ---------------------------------------------------------------------------
// Run tracking
// ---------------------------------------------------------------------------

export async function getRuns(limit = 30): Promise<RunSummary[]> {
  const { data } = await api.get<RunSummary[]>("/api/runs", { params: { limit } });
  return data;
}

export async function getRun(runId: string): Promise<RunDetail> {
  const { data } = await api.get<RunDetail>(`/api/runs/${runId}`);
  return data;
}

export async function getEvents(params: {
  run_id?: string;
  job_id?: string;
  status?: string;
  stage?: string;
  limit?: number;
  order?: "asc" | "desc";
}): Promise<PipelineEvent[]> {
  const { data } = await api.get<PipelineEvent[]>("/api/events", { params });
  return data;
}

export async function getSystemHealth(): Promise<SystemHealth> {
  const { data } = await api.get<SystemHealth>("/api/system/health");
  return data;
}


// ---------------------------------------------------------------------------
// Search results: pick which listings go through the pipeline
// ---------------------------------------------------------------------------

export async function getStrategies(): Promise<{ default: StrategyName; strategies: StrategyOption[] }> {
  const { data } = await api.get("/api/jobs/strategies");
  return data;
}

export async function startResults(
  runId: string,
  resultIds: string[],
  strategy: StrategyName,
): Promise<{
  started: number;
  queued: number;
  failed: number;
  skipped: number;
  strategy: StrategyName;
  results: SearchResult[];
}> {
  const { data } = await api.post("/api/jobs/results/start", {
    run_id: runId,
    result_ids: resultIds,
    strategy,
  });
  return data;
}

export async function dismissResults(runId: string, resultIds: string[]): Promise<{ dismissed: number }> {
  const { data } = await api.post("/api/jobs/results/dismiss", { run_id: runId, result_ids: resultIds });
  return data;
}

export async function restoreResults(runId: string, resultIds: string[]): Promise<{ restored: number }> {
  const { data } = await api.post("/api/jobs/results/restore", { run_id: runId, result_ids: resultIds });
  return data;
}


// ---------------------------------------------------------------------------
// Extra skills: skills you have that the base resume doesn't show
// ---------------------------------------------------------------------------

export async function getExtraSkills(): Promise<string[]> {
  const { data } = await api.get<{ skills: string[] }>("/api/resume/extra-skills");
  return data.skills ?? [];
}

export async function saveExtraSkills(skills: string[]): Promise<string[]> {
  const { data } = await api.put<{ skills: string[] }>("/api/resume/extra-skills", { skills });
  return data.skills ?? [];
}
