import { FlaggedJob, ApplicationStatus } from '@/types';
import { AlertCircle, Loader2, RefreshCw, CheckCircle, FileText, ExternalLink, MousePointerClick } from 'lucide-react';
import { useState } from 'react';
import { rerunApplicationPipeline, updateApplicationStatus, getResumeUrl, requestAssistedApply } from '@/lib/api';

interface FlaggedJobCardProps {
  job: FlaggedJob;
  onDecision: (job_id: string, decision: "proceed" | "skip", appId: string) => Promise<void>;
  /** Hide the card without recording a review decision. */
  onDismiss: (appId: string) => void;
}

export default function FlaggedJobCard({ job, onDecision, onDismiss }: FlaggedJobCardProps) {
  const [loading, setLoading] = useState<"proceed" | "skip" | "rerun" | "manual_apply" | "assist" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [assistNote, setAssistNote] = useState<string | null>(null);

  const handleAssist = async () => {
    setLoading("assist");
    setError(null);
    try {
      const { helper_running } = await requestAssistedApply(job.id);
      setAssistNote(
        helper_running
          ? "Opening in a browser window on your Mac. Sign in there; it fills the form and stops before Submit."
          : "Queued. Start the helper on your Mac to open it: run `make assist` in the project folder."
      );
    } catch (e: any) {
      setError(
        e?.code === "ECONNABORTED"
          ? "The API didn't answer in 15s. Check that it's running (make dev), then try again."
          : e?.response?.data?.detail || e.message || "Failed to start assisted apply"
      );
    } finally {
      setLoading(null);
    }
  };

  const handleDecision = async (decision: "proceed" | "skip") => {
    setLoading(decision);
    setError(null);
    try {
      await onDecision(job.job_id, decision, job.id);
    } catch (e: any) {
      setError(e.message || "An error occurred");
    } finally {
      setLoading(null);
    }
  };

  const handleRerun = async () => {
    setLoading("rerun");
    setError(null);
    try {
      await rerunApplicationPipeline(job.id);
      // Back in the pipeline from Scrape: hide the card without recording a decision.
      onDismiss(job.id);
    } catch (e: any) {
      setError(e.message || "Failed to rerun pipeline");
    } finally {
      setLoading(null);
    }
  };

  const handleManualApply = async () => {
    setLoading("manual_apply");
    setError(null);
    try {
      await updateApplicationStatus(job.id, ApplicationStatus.applied);
      onDismiss(job.id); // a Skip here would overwrite "applied" with "withdrawn"
    } catch (e: any) {
      setError(e.message || "Failed to mark as applied");
    } finally {
      setLoading(null);
    }
  };

  const criteria = [
    ["company_name_match", "Company"],
    ["role_title_match", "Role"],
    ["skills_grounded", "Skills"],
    ["resume_consistency", "Resume"],
    ["contact_accuracy", "Contact"],
    ["score_range_valid", "Score"]
  ];

  const getMatchBadgeClasses = (score: number | null) => {
    if (score === null) return 'bg-zinc-800 text-zinc-400';
    if (score < 0.65) return 'bg-red-900/60 text-red-300';
    if (score < 0.8) return 'bg-amber-900/60 text-amber-300';
    return 'bg-green-900/60 text-green-300';
  };

  return (
    <div className="bg-zinc-900 border border-amber-800/30 rounded-xl p-5 shadow-lg">
      <div className="flex justify-between items-start">
        <div className="flex-1">
          <div className="flex items-center gap-2">
            <h3 className="text-white font-semibold text-lg">{job.company_name}</h3>
            {job.id && (
              <span className="text-[10px] font-mono text-zinc-600 bg-zinc-800/50 px-1.5 py-0.5 rounded truncate max-w-[100px]">
                {job.id.slice(0, 8)}
              </span>
            )}
          </div>
          <p className="text-zinc-400 text-sm mt-0.5">{job.role_title}</p>
        </div>
        <div className="flex flex-col items-end gap-2">
          <span className={`rounded-full px-2.5 py-0.5 text-xs font-bold shrink-0 ${getMatchBadgeClasses(job.match_score)}`}>
            {job.match_score === null ? "No score" : `${(job.match_score * 100).toFixed(0)}%`}
          </span>
          <p className="text-[10px] text-zinc-500 font-mono">
            {job.last_updated ? new Date(job.last_updated).toLocaleTimeString() : "--:--"}
          </p>
        </div>
      </div>

      {job.flagged_reason && (
        <div className="flex items-start gap-2 bg-amber-950/20 border border-amber-900/20 rounded-lg p-3 mt-4">
          <AlertCircle size={16} className="text-amber-500 shrink-0 mt-0.5" />
          <p className="text-amber-200/80 text-sm leading-relaxed">{job.flagged_reason}</p>
        </div>
      )}

      {(() => {
        const check = job.fact_check;
        if (check?.unavailable) {
          return <p className="text-zinc-500 text-xs mt-4">Fact check unavailable (it couldn't run for this job).</p>;
        }
        if (!check?.failed) {
          // Older results only kept a count, not which criteria failed.
          return job.hallucination_score != null ? (
            <p className="text-zinc-500 text-xs mt-4">Fact check: {job.hallucination_score}/6 passed</p>
          ) : null;
        }
        const failed = new Set(check.failed);
        return (
          <div className="flex flex-wrap items-center gap-2 mt-4">
            <span className="text-zinc-500 text-xs">Fact check ({check.stage}):</span>
            {criteria.map((c) => {
              const isPassed = !failed.has(c[0]);
              return (
                <span
                  key={c[0]}
                  title={isPassed ? 'Passed' : 'Failed'}
                  className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-wider font-semibold ${
                    isPassed
                      ? 'bg-green-900/30 text-green-400 border border-green-800/30'
                      : 'bg-red-900/30 text-red-400 border border-red-800/30'
                  }`}
                >
                  {c[1]}
                </span>
              );
            })}
          </div>
        );
      })()}

      <div className="flex flex-wrap items-center justify-between gap-4 mt-6 pt-4 border-t border-zinc-800">
        <div className="flex gap-2">
          <button
            onClick={() => handleDecision("proceed")}
            disabled={loading !== null}
            className="bg-green-600 hover:bg-green-500 disabled:opacity-50 disabled:cursor-not-allowed text-white rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all active:scale-95"
          >
            {loading === "proceed" ? <Loader2 size={16} className="animate-spin" /> : <CheckCircle size={16} />}
            Proceed
          </button>
          
          <button
            onClick={handleRerun}
            disabled={loading !== null}
            className="bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all active:scale-95"
            title="Run this job through the whole pipeline again, starting from Scrape"
          >
            {loading === "rerun" ? <Loader2 size={16} className="animate-spin" /> : <RefreshCw size={16} />}
            Re-run pipeline
          </button>

          <button
            onClick={handleManualApply}
            disabled={loading !== null}
            className="bg-zinc-800 hover:bg-zinc-700 disabled:opacity-50 disabled:cursor-not-allowed text-zinc-300 rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all border border-zinc-700"
          >
            {loading === "manual_apply" ? <Loader2 size={16} className="animate-spin" /> : <CheckCircle size={16} className="text-zinc-500" />}
            Mark Applied
          </button>
        </div>

        <div className="flex gap-2">
          {job.apply_url && (
            <button
              onClick={handleAssist}
              disabled={loading !== null}
              title="Open this job in a browser on your Mac: you sign in, it fills the form and stops before Submit"
              className="bg-amber-600 hover:bg-amber-500 disabled:opacity-50 disabled:cursor-not-allowed text-white rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all active:scale-95"
            >
              {loading === "assist" ? <Loader2 size={16} className="animate-spin" /> : <MousePointerClick size={16} />}
              Assisted apply
            </button>
          )}
          {job.apply_url && (
            <a
              href={job.apply_url}
              target="_blank"
              rel="noopener noreferrer"
              title="Open the job's apply page to apply by hand"
              className="bg-zinc-800 hover:bg-zinc-700 text-zinc-300 rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all border border-zinc-700"
            >
              <ExternalLink size={16} className="text-amber-500" />
              Apply page
            </a>
          )}
          {job.resume_version_id && (
            <a
              href={getResumeUrl(job.resume_version_id)}
              target="_blank"
              rel="noopener noreferrer"
              className="bg-zinc-800 hover:bg-zinc-700 text-zinc-300 rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all border border-zinc-700"
            >
              <FileText size={16} className="text-amber-500" />
              Resume
            </a>
          )}
          
          <button
            onClick={() => handleDecision("skip")}
            disabled={loading !== null}
            className="bg-zinc-900 hover:bg-red-900/20 border border-zinc-700 hover:border-red-900/50 text-zinc-400 hover:text-red-400 rounded-lg px-4 py-2 text-sm font-semibold flex items-center gap-2 transition-all active:scale-95"
          >
            {loading === "skip" && <Loader2 size={16} className="animate-spin" />}
            ✕ Skip
          </button>
        </div>
      </div>
      
      {assistNote && <p className="text-amber-200/80 text-xs mt-3 bg-amber-950/20 border border-amber-900/20 p-2 rounded-lg">{assistNote}</p>}
      {error && <p className="text-red-400 text-xs mt-3 bg-red-900/10 border border-red-900/20 p-2 rounded-lg">{error}</p>}
    </div>
  );
}
