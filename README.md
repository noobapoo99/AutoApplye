# AutoApply

A personal job-application pipeline. You search for jobs, pick the ones you
want, and AutoApply takes each one through:

1. **Scrape**: opens the posting in a headless browser and extracts the job details.
2. **Research**: looks up the company and pulls the job's key skills.
3. **Resume**: makes a copy of your resume tailored to the job's keywords.
4. **Apply**: fills the application form and uploads the tailored resume.
5. **Gmail** (optional): watches your inbox for replies to jobs you applied to.

Jobs it can't finish on its own (a sign-in wall, a weak resume match) go to the
**Flagged** page with the reason, so you can review them or finish them with
**Assisted apply**.

It runs locally: a FastAPI backend with RabbitMQ, Redis and Postgres, and a
Next.js frontend, all started with Docker Compose.

> **Your resume is never rewritten.** Tailoring only adjusts keywords on lines
> that already exist. It never adds sections or skills your resume doesn't show,
> except skills you list yourself under **Extra skills** in Settings. It also
> keeps the layout and the length to one page.

---

## What you need

- **Docker Desktop** (with Docker Compose)
- **A Groq API key**: free at <https://console.groq.com>. Used for extraction,
  research, tailoring and fact-checking.
- **A SerpAPI key**: free at <https://serpapi.com> (100 searches a month). Used
  for job search through Google Jobs. One search page uses one credit.
- *Optional:* **[Ollama](https://ollama.com)** running on your machine with
  `nomic-embed-text` pulled, for better match scores. Without it a simpler
  word-based score is used.
- *Optional:* a **Google Cloud OAuth client**, for Gmail reply tracking.
- *Optional, for Assisted apply and running tests:* Python 3.11 and Node 18+.

## Quick start

```bash
git clone <this repo>
cd AutoApplye
cp backend/.env.example backend/.env
```

Open `backend/.env` and fill in `GROQ_API_KEY`, `SERPAPI_KEY` and `SECRET_KEY`
(any long random string). The rest can stay as it is.

Then start everything:

```bash
make dev
```

The first build takes a few minutes (it installs Chromium and Tesseract). When
it's up:

| What | Where |
|---|---|
| App | <http://localhost:3000> |
| API docs | <http://localhost:8000/docs> |
| RabbitMQ dashboard | <http://localhost:15672> (guest / guest) |

> If something already uses port 5432 (a local Postgres, for example), stop it
> first. On macOS with Homebrew: `brew services stop postgresql`.

## First-time setup in the app

Open **Settings** at <http://localhost:3000/settings> and:

1. **Upload your resume** as `.docx` or `.pdf`. A PDF is converted to a
   formatted `.docx`, so check that the result looks right.
2. **Fill in your profile**: name, email, phone, LinkedIn and so on. The apply
   step uses these to fill forms.
3. *Optional:* add **Extra skills**, skills you really have that your resume
   doesn't mention. Tailoring may add these to your existing skills lines when a
   job asks for them.

Your resume and profile are stored in `backend/data/` and are gitignored.

## Using it

1. **Search**: enter a role, an optional location (`Bengaluru, India`, or
   `Remote`) and an optional experience range. Results are previews and
   nothing is scraped yet. Dismiss listings you don't want, and they stay
   hidden in later searches.
2. **Pick and start**: select listings and start them with a tailoring
   strategy:
   - *Keyword alignment* (default): works the job's missing keywords into
     your existing lines.
   - *Skills reorder*: only reorders your skills so the relevant ones come first.
3. **Runs**: follow each job through every stage, see the keyword coverage and
   match score before and after tailoring, and any errors with hints.
4. **Flagged**: jobs that need you. Typical reasons:
   - the tailored resume covers less than 50% of the job's keywords;
   - the site needs you to sign in or create an account;
   - no apply button could be found.

   From here you can re-run a job, open its apply page, or use Assisted apply.
5. **Dashboard / Gmail**: totals, and replies once Gmail is connected.

If a posting turns out to ask for more experience than your search range, it
is skipped automatically after scraping.

## Assisted apply (for sites behind a sign-in)

Many applicant tracking systems (Workday and others) make you sign in before
applying, and the bot won't type your password. Assisted apply runs a visible
browser on your own computer so you can sign in yourself:

```bash
make install   # once: Python deps + Chromium (expects a venv at ./venv)
make assist
```

Then on the Flagged page, click **Assisted apply** on a job. The helper opens
the job, clicks Apply, and waits while you sign in. It then fills each form step
with your profile and tailored resume. It **never clicks Next or Submit**:
you review and submit each step yourself. The browser profile (with your
sign-ins) is kept in `backend/data/browser_profile/`, so you only sign in once
per site.

To create the venv the first time:

```bash
python3.11 -m venv venv
```

## Gmail reply tracking (optional)

1. In Google Cloud Console, enable the Gmail API and create an OAuth client of
   type *Web application*.
2. Add `http://localhost:8000/auth/gmail/callback` as an authorised redirect URI.
3. Put the client ID and secret in `backend/.env` (`GMAIL_CLIENT_ID`,
   `GMAIL_CLIENT_SECRET`) and restart with `make dev`.
4. Open <http://localhost:8000/auth/gmail>, follow the `auth_url` it returns,
   and grant access.

## Configuration

All settings are in `backend/.env` (see `backend/.env.example`). The ones you
might change:

| Variable | Default | What it does |
|---|---|---|
| `KEYWORD_COVERAGE_THRESHOLD` | `0.5` | Flag a tailored resume that covers less than this share of the job's keywords |
| `RESUME_MATCH_THRESHOLD` | `0.2` | Match score threshold, used for jobs with fewer than 3 keywords |
| `GROQ_MODEL` | `openai/gpt-oss-20b` | Model for extraction and tailoring |
| `GROQ_CHECK_MODEL` | `openai/gpt-oss-120b` | Model for the fact-check |
| `JD_PROMPT_CHARS` | `8000` | How much job text goes into resume prompts |
| `SCRAPE_CONCURRENCY` | `2` | Browser sessions per scrape worker (set in `docker-compose.yml`) |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Ollama, for embeddings |

## Commands

| Command | What it does |
|---|---|
| `make dev` | Build and start everything |
| `make logs` | Follow all container logs |
| `make clean` | Stop everything and **delete the database volume** |
| `make install` | Install local Python and Node dependencies (for tests and Assisted apply) |
| `make assist` | Run the Assisted apply helper |
| `make test` | Run the backend tests |
| `make lint` | Lint the backend with ruff |

The API reloads when you change backend code, but the workers don't. After
changing worker code, run `make dev` again (or restart that worker's container).

## Troubleshooting

- **Groq 429 / rate limited**: the free tier has per-minute limits. Wait about
  30 seconds and re-run the job from Flagged or Runs.
- **Match score says "rough"**: Ollama isn't reachable. Start it and run
  `ollama pull nomic-embed-text`.
- **A stage never starts**: check that its worker is running (`docker compose ps`,
  or the health indicator in the app). Use `make dev` rather than restarting old
  containers, so new services get created.
- **Every request hangs**: the API's auto-reload can get stuck. Run
  `docker restart autoapplye-api-1`.
- **Search returns nothing**: check `SERPAPI_KEY` and your monthly credits.
  Results are cached for an hour per query.

## Project layout

```
backend/
  agents/     scout, scrape, research, resume and application agents
  api/        FastAPI routers
  core/       config, LLM calls, run tracking, resume editing, keyword coverage
  db/         database models
  workers/    queue consumers (WORKER_TYPE = scrape | research | resume | application | gmail)
  tools/      assisted_apply.py (runs on your machine, not in Docker)
  tests/
frontend/     Next.js app: search, runs, flagged, settings, dashboard
docs/         deployment notes and free-tier service limits
```

## A word of caution

Read each site's terms before automating applications, check what gets
submitted in your name, and keep your `.env` and `backend/data/` private.
