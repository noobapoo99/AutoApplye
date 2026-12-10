# AutoApply — project reference

Personal job-application pipeline: search jobs, pick which to pursue, then each
picked job is scraped, researched, gets a keyword-tailored resume, and is
applied to. FastAPI + RabbitMQ + Redis + Postgres backend, Next.js frontend.

## How it flows

```
Search page ──POST /api/jobs/search──► scout (in API): SerpAPI Google Jobs ─► search_results table
                                       (quick: previews only, nothing scraped)
User picks listings ─POST /api/jobs/results/start {strategy}─► jd.scrape
  scrape worker   (agents/scrape_agent.py)    : Playwright + OCR + LLM extract ─► jd.raw
  research worker (agents/research_agent.py)  : company research               ─► jd.enriched
  resume worker   (agents/resume_agent.py)    : keyword tailoring of .docx     ─► jd.ready
                                                (keyword coverage < 50% → Flagged page, DB status flagged_human)
  application worker (agents/application_agent.py): fills forms, uploads tailored .docx
  gmail worker: polls Gmail for replies to applied jobs (needs OAuth via /auth/gmail)
Failed messages → dlq.* queues. Every stage is tracked (see Runs page).
```

- Every agent goes through `BaseAgent.run` (agents/base.py): one tracked stage,
  carries `run_id` and `strategy` forward (`CARRY_FORWARD_KEYS`).
- Workers: `python -m workers.worker` with `WORKER_TYPE` = scrape | research |
  resume | application | gmail. Each sends a Redis heartbeat every 30s.
  Scrape concurrency per worker: `SCRAPE_CONCURRENCY` (default 2, RabbitMQ prefetch).

## Key modules

| Area | Files |
|---|---|
| Run tracking | `core/tracking.py` (record_event, track_stage), `core/run_summary.py` (job/run state, hints, stall detection), `api/router_runs.py`, tables `pipeline_runs`/`pipeline_events` |
| Health | `core/health.py` (`/api/system/health`, worker heartbeats) |
| Search | `agents/scout_agent.py`, `core/listings.py` (Google Jobs parsing, experience parsing), `db/search_results.py` |
| Resume | `core/pdf_resume.py` (PDF → formatted .docx), `core/resume_store.py`, `core/docx_edit.py` (format-preserving edits), `agents/resume_agent.py` |
| Secrets | `core/redaction.py` (redacts api_key=/token= in logs and stored events) |
| Frontend | `app/search`, `app/runs`, `components/runs/*`, `components/search/*`, `lib/useLiveRefresh.ts`, `lib/debugContext.tsx` |

Tables are created by `init_db()` (`create_all`) — there are no migrations, so
new columns on existing tables won't appear automatically.

## Search
- SerpAPI `engine=google_jobs`, 10 results/page = 1 credit/page, max 5 pages.
  Cached 1h in Redis per (query, location, pages).
- Optional Location ("Bengaluru, India"; "Remote" is added to the query instead).
- Optional Experience min–max: parsed from each posting's text (title wins);
  postings without a stated requirement are kept and labelled.
- Dismissed listings are hidden from later searches (matched by role+company+location).
- Previews often don't state experience, so start_results passes the search's
  min/max_experience to scrape, which checks the full posting (`experience_mismatch`:
  title, then page text, then extracted field). Outside the range: scrape warns
  "Skipped …", the job is withdrawn and its listing dismissed; no research/resume.
  (Re-runs from Flagged don't carry the range, so they aren't checked.)

## Resume & tailoring (user's explicit preferences)
- The base resume is `backend/data/base_resume.docx` (uploaded via Settings or
  `POST /api/resume/upload`). PDFs are converted by `core/pdf_resume.py`,
  keeping layout (fonts → Cambria for LaTeX fonts, bold, bullets, right-aligned
  dates via tab, links). The user confirmed their converted resume looks right.
- **Tailoring may only change keywords.** Strategies: `keyword_injection`
  (label "Keyword alignment", default) and `skills_reorder`. Summary rewrite
  was removed. Never add sections (no Summary). Never add skills the resume
  doesn't show.
- **Extra skills** (Settings card, `GET/PUT /api/resume/extra-skills`, stored in
  gitignored `backend/data/extra_skills.json`): skills the user confirmed having
  that the resume doesn't list (first filled from their GitHub repos, 2026-12-10).
  Missing job skills on this list are passed to keyword_injection as "confirmed
  skills (may add)", only into existing Technical Skills lines; the safety net
  allows them; result has `skills_added` and `confirmed_skills` (also given to
  the fact-check as a source).
  Matching is forgiving about wording (`same_skill`, keyword_coverage rules:
  "PostgreSQL" ~ "PostgreSQL databases", never "SQL" ~ "PostgreSQL"). Offered:
  the user's own entries for any skill the job wants and the resume lacks, from
  gap analysis *or* the job's keywords. Result adds `keyword_coverage_possible`
  (Runs: "up to N with your extra skills") and `extra_skills_not_added`; the
  flag reason lists those separately ("on your extra skills but not on the page").
  skills_reorder never adds skills; Apply doesn't use the list.
  Skills-list lines ("Label: a, b, c") are judged by items, not characters, in
  `keyword_only_edits`: same label, ≤4 items added/removed, and never removing a
  job keyword the resume covers. Items swapped out → `skills_dropped_for_room`.
- Safety nets in `resume_agent.py`: `drop_unsupported_edits` (no invented
  skills), `keyword_only_edits` (same line count, each line ≥60% similar).
- Edits are applied with `set_text_keep_format` so bold/links/tabs survive.
- Guidelines (`core/resume_guidelines.py`, sent in every strategy prompt and
  enforced by the writer): **follow the template** (an edit that adds/removes
  lines is not applied → `edits_off_template`), **use bullets** (Word bullets
  stay bullets; typed "•"/"-" glyphs are stripped), **one page** (a line may not
  wrap onto more lines → `lines_kept_for_length`; `estimated_pages` reported).
- "After" match score is measured (embedding of the written .docx vs JD), with
  the same method as "before" (`score_method`: `ollama`, or `rough` word-based
  fallback when Ollama is down — labelled on the Runs page). Ollama is probed
  once (2s) and a failed probe is remembered for 60s; refused connections
  aren't retried.

## Running & testing
- Full stack: `make dev` (docker-compose up --build). Stop the Homebrew
  Postgres first if it holds port 5432. Restarting old containers instead of
  `make dev` won't create new services (that's how the scrape worker was missing).
- App: http://localhost:3000 (API :8000, RabbitMQ UI :15672). API reloads code
  automatically (volume mount + --reload, excluding data/, tests/ and caches: the
  assisted-apply browser profile writes constantly); workers don't. A reload once
  hung with only the reloader process left (all requests hang): `docker restart
  autoapplye-api-1`.
- Backend tests: `cd backend && ../venv/bin/python -m pytest tests -q --asyncio-mode=auto`
  (220 passing). Lint: `../venv/bin/python -m ruff check .` (config: backend/ruff.toml).
  Frontend: `cd frontend && npx tsc --noEmit -p .`. Don't run `next build`
  while the Docker frontend is running (shared .next folder).
- Dev deps: `backend/requirements-dev.txt` (pytest, pytest-asyncio, ruff).

## Working conventions (agreed with the user)
- Do each change on a branch, then fast-forward merge into `main`; push only
  when the user says so. Commit messages end with the Co-Authored-By line.
- Never commit `backend/.env`, `backend/data/base_resume.docx`,
  `backend/data/user_profile.json`, `backend/data/extra_skills.json` or `backend/data/resumes/` (all gitignored).
  Never put real keys or the user's contact details in code or tests.
- History was purged of personal data on 2026-11-30 (force-pushed). Other
  clones must re-clone.

## Open items / ideas
- Ran end-to-end once (Barclays, Workday, 2026-11-30): scrape → research → resume
  work; apply stops at Workday's sign-in/create-account wall. Jobs the bot can't
  submit go to Flagged with the reason and an "Apply page" link.
- Apply link (`score_apply_link` in scrape_agent): the link's words must say
  "apply" (or its path has /apply); menu links like Amazon's "My applications"
  score 0. Amazon's "Apply now" is a button, so no link is found: Apply then
  flags with `NO_APPLY_LINK_REASON` and the job page as the Apply page.
- **Assisted apply** (for sign-in walls): Flagged → "Assisted apply" queues the job
  (`POST /api/applications/{id}/assist`, Redis list `assist:queue`). The helper runs
  on the Mac, not Docker: `make assist` (`backend/tools/assisted_apply.py`, API only).
  It opens a visible Chromium with a persistent profile (`backend/data/browser_profile/`,
  gitignored: holds the user's sign-in cookies), clicks Apply, waits while the user
  signs in (never types into sign-in pages, `classify`), fills each form step once
  (`step_key`) with the ATS templates + tailored resume, never clicks Next/Submit, and
  marks applied when the site confirms (`POST /api/assist/{id}/progress`). Tested on a
  fake site (tests/test_assisted_apply.py); on Amazon verified up to "Log in or create
  account" only (no account to test past it).
- Flagging uses keyword coverage (`core/keyword_coverage.py`): share of the job's
  key skills (research's `required_skills_extended`) the tailored resume mentions;
  `KEYWORD_COVERAGE_THRESHOLD` (default 0.5). Jobs with < 3 keywords fall back to
  the embedding match (`RESUME_MATCH_THRESHOLD`, 0.2 in .env). The embedding match
  barely moves with keyword edits (~0.001), so it's shown for reference only.
  On the first two real jobs tailoring gained no keywords: the missing ones were
  skills the resume doesn't show.
- Job keywords are stable: research extracts them from the job text alone
  (`_job_keywords`, temperature 0 + seed), keeps only ones the posting names
  (`ground_keywords`, in posting order, vague words like "frameworks" dropped),
  stores them in `company_research.required_skills_extended`, and a re-run reuses
  them (`pinned_keywords`: ≥3 and ≥80% still in the posting). `keywords_source`:
  kept | job text | research (fallback). Same Barclays text → same 6 keywords 3/3 runs.
- Scrape fails taken-down postings (`closed_posting_phrase`: "no longer exists"…);
  the old 14-vs-7 keyword swing on NetApp was the model inventing skills from a
  "job post no longer exists" page. Page text kept: 15,000 chars (was 5,000);
  the OCR copy is dropped when the page text has ≥1,500 chars (it only repeated it).
- Groq free tier rate-limits (429, "retry in ~30s"). Resume prompts get the first
  `JD_PROMPT_CHARS` (8000) of the job text; resume LLM steps time out at 150s;
  invalid JSON from the model is asked again once. Ollama embeddings are capped
  at 8,000 chars (nomic-embed-text rejects longer input with a 400).
- Fact-check ("hallucination", `core/llm.py` HallucinationScorer): one call per
  stage on `GROQ_CHECK_MODEL` (default gpt-oss-120b; the 20b model flip-flopped),
  judging only the fields a stage produced, with the candidate resume as source.
  A check that can't run is "unavailable", never 0/6. Runs at research/resume/
  apply/gmail — could be limited to the resume stage (user decision).
- pipeline_events grows forever — add retention.
- Agent Logs page overlaps with Runs.
- User housekeeping: rotate the SerpAPI key if old Docker logs left the machine;
  delete `~/Desktop/AutoApplye-backup-before-history-purge/` once satisfied;
  GitHub may serve old commits by SHA until its GC (Support can purge).
