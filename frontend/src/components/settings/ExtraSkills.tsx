"use client";

import { useEffect, useState } from "react";
import { Loader2, Save, Sparkles } from "lucide-react";
import { getExtraSkills, saveExtraSkills } from "@/lib/api";

// Skills you have that the base resume doesn't show. When a job asks for one,
// keyword tailoring may add it to an existing line of your Technical Skills.
export default function ExtraSkills() {
  const [text, setText] = useState("");
  const [count, setCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    getExtraSkills()
      .then((skills) => {
        setText(skills.join("\n"));
        setCount(skills.length);
      })
      .catch(() => setMsg({ ok: false, text: "Couldn't load your extra skills." }))
      .finally(() => setLoading(false));
  }, []);

  const save = async () => {
    setSaving(true);
    setMsg(null);
    try {
      const skills = await saveExtraSkills(text.split(/[\n,]/));
      setText(skills.join("\n"));
      setCount(skills.length);
      setMsg({ ok: true, text: `Saved ${skills.length} skills.` });
    } catch {
      setMsg({ ok: false, text: "Save failed." });
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="panel overflow-hidden">
      <div className="flex items-center gap-3 border-b border-white/10 px-6 py-4">
        <span className="rounded-xl bg-amber-500/10 p-2 dark:bg-amber-500/15">
          <Sparkles className="h-5 w-5 text-amber-500" />
        </span>
        <div>
          <h2 className="text-lg font-semibold text-slate-950 dark:text-white">
            Extra skills {count > 0 && <span className="text-sm font-normal text-slate-500">({count})</span>}
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Skills you really have that your resume doesn&apos;t list. When a job asks for one, tailoring may
            add it to your Technical Skills. Only list what you can talk about in an interview.
          </p>
        </div>
      </div>

      <div className="space-y-4 p-6">
        {loading ? (
          <div className="h-40 animate-pulse rounded-xl bg-slate-100 dark:bg-slate-800" />
        ) : (
          <>
            <label className="block">
              <span className="mb-1.5 block text-xs font-medium text-slate-600 dark:text-slate-300">
                One skill per line (commas also work)
              </span>
              <textarea
                value={text}
                onChange={(e) => setText(e.target.value)}
                rows={10}
                placeholder={"TypeScript\nLangChain\nNeo4j"}
                className="w-full rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 font-mono text-sm text-slate-900 outline-none transition focus:border-sky-400 focus:ring-2 focus:ring-sky-400/20 dark:border-white/10 dark:bg-slate-900 dark:text-white"
              />
            </label>
            <div className="flex items-center gap-3">
              <button
                onClick={save}
                disabled={saving}
                className="inline-flex items-center gap-2 rounded-xl bg-slate-950 px-5 py-2.5 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-50 dark:bg-sky-600 dark:hover:bg-sky-500"
              >
                {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
                {saving ? "Saving…" : "Save skills"}
              </button>
              {msg && (
                <span className={`text-sm ${msg.ok ? "text-emerald-600 dark:text-emerald-400" : "text-red-600 dark:text-red-400"}`}>
                  {msg.ok ? "✓" : "✕"} {msg.text}
                </span>
              )}
            </div>
          </>
        )}
      </div>
    </section>
  );
}
