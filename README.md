<div align="center">

<img src="docs/brand/banner.png" alt="JobScout backend: your facts, reworded, never invented" width="100%" />

<br /><br />

<img alt="Python 3.11" src="https://img.shields.io/badge/Python-3.11-ff4200?style=for-the-badge&labelColor=26251d&color=ff4200&logo=python&logoColor=white" />
<img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-API-ff4200?style=for-the-badge&labelColor=26251d&color=ff4200&logo=fastapi&logoColor=white" />
<img alt="Pydantic 2" src="https://img.shields.io/badge/Pydantic-2-ff4200?style=for-the-badge&labelColor=26251d&color=ff4200&logo=pydantic&logoColor=white" />
<img alt="Supabase Postgres" src="https://img.shields.io/badge/Supabase-Postgres-ff4200?style=for-the-badge&labelColor=26251d&color=ff4200&logo=supabase&logoColor=white" />
<img alt="406 tests passing" src="https://img.shields.io/badge/Tests-406%20passing-ff4200?style=for-the-badge&labelColor=26251d&color=ff4200&logo=pytest&logoColor=white" />
<img alt="License MIT" src="https://img.shields.io/badge/License-MIT-ff4200?style=for-the-badge&labelColor=26251d&color=ff4200" />

<br />

**The API, job scraper and database schema behind JobScout.**

</div>

---

<img src="docs/brand/logo.png" alt="JobScout logo" width="44" align="left" />

JobScout helps job seekers find fresh roles and tailor a resume to each one. This service searches jobs, reads uploaded resumes, rewrites a resume for a job, and exports it as DOCX or PDF. Its main rule: a rewrite may reword what is true, but it can never add a skill, number or employer the resume did not have.

> [!NOTE]
> This repository is the **backend** (Python and FastAPI). The web app, with screenshots, lives in the companion repository, [jobscout-frontend](https://github.com/dheerajreddy111/jobscout-frontend).

## 🟠 What it does

| Feature | How it works |
|---|---|
| **Job search** | Search and filter a jobs table by keyword, location, type, level, source, salary and date, with paging and sorting |
| **Job scraper** | Reads 8 public sources (Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, RemoteOK, Arbeitnow), then normalises, filters and de-duplicates |
| **Resume tailoring** | An AI rewrite through any OpenAI-compatible provider, followed by a rule-based fact check on the answer |
| **ATS check** | A keyword match score and a years-of-experience check, with no AI |
| **Upload and export** | PDF and DOCX to text, and DOCX or PDF out in three single-column templates |
| **Login and plans** | Verifies Supabase access tokens and enforces Free and Pro on every request |

## ✨ Engineering highlights

- **A fact check on AI output.** The model's rewrite is compared with the original resume. Companies, titles, dates, education and contact details always come from the original. Any skill, tool or number the resume never mentioned is removed, anything dropped is restored, and every change is reported to the user. If the provider fails, tailoring falls back to a rule-based reorder, so the feature never errors because of the provider.
- **406 tests.** They cover every endpoint, forged and expired tokens, plan checks, usage limits, bad uploads, AI failures, and all 8 scraper sources against mocked responses.
- **Round-trip tests.** Exporting a resume, uploading the file again and parsing it back caught lost bullets and a merged header line before any user did.
- **Measured database savings.** The scraper's cleanup used to download whole rows to decide what to delete: 13.4 MB per 1,000 jobs. It now fetches only the two columns it reads, 138 KB per 1,000, and one cleanup step became a single filtered delete. A page of 20 search results went from 240 KB to 127 KB by leaving out the search index column, and responses are gzip-compressed.
- **Storage behind an interface.** Routes and the scraper talk to a `JobStore` with an in-memory implementation for development and tests, and a Supabase implementation for production.
- **Security basics, tested.** Uploads are identified by file content, not filename. Search input cannot alter database filters. The admin key is compared in constant time. A plan lookup that fails never grants Pro. Errors never leak internals.
- **A scraper port.** The scraper was ported to Python from an earlier TypeScript implementation (JobNudge), keeping its filters and duplicate detection.

## 🔗 How it fits together

```
jobscout-frontend (Next.js)
        |  Authorization: Bearer <Supabase access token>
        v
FastAPI app
  |-- auth:    verify the token against the project's signing keys, then look up the plan
  |-- jobs:    search and filters --> JobStore --> Supabase (Postgres)
  |-- tailor:  parse resume --> AI rewrite --> fact check --> match score
  |-- export:  DOCX (python-docx) and PDF (ReportLab)
  '-- scraper: 8 sources --> normalise --> filter --> de-duplicate --> JobStore
```

## 💻 Run it locally

You need Python 3.11+.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
AUTH_MODE=dev .venv/bin/uvicorn app.main:app --reload --port 8000
```

`AUTH_MODE=dev` lets you call the API without logging in: every caller is a Pro user called `dev-user`. It is refused when `ENV=production`. Interactive docs are at http://localhost:8000/docs.

**With Supabase:** run `supabase/schema.sql` once in the Supabase SQL editor, copy `.env.example` to `.env`, add your project URL and secret key, then start the server with the file:

```bash
.venv/bin/uvicorn app.main:app --port 8000 --env-file .env
```

**Tests:**

```bash
.venv/bin/python -m pytest -q
```

**Fill the jobs table:**

```bash
.venv/bin/python -m app.scraper.runner --once --env-file .env
```

With Supabase settings in the file, jobs go to the `jobs` table. Without them, they go to `data/jobs.json`. Add `--sources greenhouse,lever` to run only some sources, or drop `--once` to keep polling.

## 🧩 What works without any keys

| Piece | Without configuration | When configured |
|---|---|---|
| Jobs | In memory, saved to `data/jobs.json` | Supabase `jobs` table (`SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`) |
| Login | Nobody can sign in (use `AUTH_MODE=dev` locally) | Supabase access tokens, verified by JWKS or `SUPABASE_JWT_SECRET` |
| Plans | Everyone is Free (dev mode: `DEV_PLAN`) | `entitlements` table: a row with `plan = 'pro'` means Pro |
| Tailoring | Rules only: reorders skills and bullets, rewords nothing | AI rewrite (`LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`) |

Every setting is listed with an explanation in [.env.example](.env.example).

## 🗺️ Endpoints

| Method and path | Plan | What it does |
|---|---|---|
| `GET /health` | Public | Status, job count, which store and engine are active |
| `GET /api/me` | Any | Plan, unlocked features and remaining allowances |
| `POST /api/ats/check` | Any | Keyword match score and experience check |
| `POST /api/resume/extract` | Any | Upload a PDF or DOCX, get its text back. Daily limit per user |
| `GET /api/jobs` | Pro | Search with filters, sorting and paging |
| `GET /api/jobs/{id}` | Pro | One job |
| `POST /api/tailor` | Pro | Tailor a resume to a job. Returns the resume, match score and warnings |
| `POST /api/tailor/export` | Pro | Download the resume (`format=docx\|pdf`, `template=classic\|modern\|compact`) |
| `POST /api/admin/scrape` | Admin key | Run the scraper once (`sources=a,b` to choose) |

Errors always look like `{"detail": "a sentence"}`. A Free user calling a Pro endpoint gets `402`.

## 🛡️ How tailoring stays truthful

1. **The prompt** (`app/services/prompts.py`, adapted from JobNudge) tells the model not to invent anything.
2. **The guard** (`enforce_facts` in `app/services/tailor.py`) checks the answer against the original resume and removes or restores whatever broke the rule. Every change is returned in `warnings`.

If no AI provider is configured, or it fails, the rules engine answers instead.

## 📁 Layout

```
app/
  main.py            app factory, error handlers, CORS, compression
  config.py          settings from environment variables
  auth.py            token verification, current_user, require_pro
  plans.py           where a user's plan comes from
  usage.py           monthly and daily allowances, burst limit
  routes/            jobs, resume, tailor, me, admin, health
  services/          keywords (ATS), resume_parse, tailor, prompts, llm, extract, export
  store/             job storage: base (interface), memory, supabase
  scraper/           8 sources, normalise, filter, de-duplicate, runner
supabase/schema.sql  tables and row level security rules
tests/               406 tests
```

## 📌 Project status

> [!TIP]
> **Done:** the API, the scraper, the database schema, plan checks, usage limits and exports. Supabase is connected and tested with real data.

> [!WARNING]
> **Not built yet:** billing (nothing marks a user as Pro after payment), deployment and monitoring. Usage counters live in memory, so they reset on restart. The AI provider path is tested with mocked responses only.

## 📝 Notes

- Job data comes from public job listings.
- The scraper's role and location filters are simple keyword rules and let some unrelated jobs through.

## 📄 License

[MIT](LICENSE) © 2026 Dheeraj Reddy Thumma

<div align="center">
  <img src="docs/brand/logo.png" alt="" width="28" /><br />
  <sub>Built with FastAPI, Pydantic and Supabase.</sub>
</div>
