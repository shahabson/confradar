# ConfRadar

A self-hosted tracker for NLP / ML / AI / privacy & security research
conferences: CFP cycles with live **AoE countdowns**, conference dates and
locations, proceedings links, **CORE ranks**, and **acceptance-rate /
submission history** — kept fresh by a monthly *review-then-apply* update
agent. Nothing is ever changed silently: the agent only **proposes**, a human
approves, and every applied change is logged with its source.

Built with FastAPI + SQLAlchemy + SQLite, server-rendered (Jinja2 + a little
vanilla JS), no frontend build step, self-hosted fonts. 21 venues out of the
box (ACL, EMNLP, NAACL, EACL, TACL, ARR, NeurIPS, ICML, ICLR, AISTATS, UAI,
AAAI, IJCAI, KDD, SIGIR, TheWebConf, IEEE S&P, USENIX Security, ACM CCS,
NDSS, PETS, SaTML) — adding more is just another YAML file in `data/seed/`.

## Run it locally

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/)
(`brew install uv` on macOS, see uv docs for Linux).

```bash
git clone https://github.com/<you>/confradar.git
cd confradar

uv sync                      # create .venv/ and install dependencies
cp .env.example .env         # then edit .env — see below

uv run alembic upgrade head  # apply migrations (creates data/tracker.db)
uv run python -m app.seed    # load data/seed/*.yaml into the database

uv run uvicorn app.main:app --reload --port 8000
```

Open <http://localhost:8000>. Shortcuts: `make migrate`, `make seed`,
`make dev`, `make test`.

### Your `.env`

The repo ships `.env.example`; copy it to `.env` (never committed) and set
what you need:

| Variable | Needed for | Notes |
|---|---|---|
| `CONFRADAR_DB_PATH` | always | default `data/tracker.db` is fine |
| `CONFRADAR_ADMIN_PASSWORD` | locking the admin | unset = `/admin` and `/changes` are open, but only to requests from this machine (localhost) and only while `CONFRADAR_DOMAIN` is unset. With a domain set, the site refuses to start without a password. Use 20+ random characters |
| `CONFRADAR_ANTHROPIC_API_KEY` | agent's LLM layer only | create at console.anthropic.com, set a low spend limit; everything else works without it |
| `CONFRADAR_EXTRACT_MODEL` | optional | override the extraction model |
| `CONFRADAR_DOMAIN`, `CONFRADAR_CONTACT_EMAIL` | deployment | cookie security + polite crawler User-Agent |

## What you get

- `/` — every venue with its **next deadline** (live countdown, urgency
  colors), event dates + location, CORE rank, latest acceptance rate and
  submission count. Every column sorts; filters for field, A*-only,
  deadline window, and text search.
- `/map` — the selectivity map: submissions (log scale) × acceptance rate,
  bubble area = venue size, color = CORE rank, dashed = dates TBA. Nothing
  estimated: venues that don't publish numbers are named as absent.
- `/conference/<slug>` — the venue page: current cycle as a timeline (the
  ARR two-step "submit to ARR → commit" is rendered explicitly), editions
  history, acceptance-rate trend chart, proceedings links, per-fact sources.
- `/api/…` — JSON: `/api/conferences`, `/api/conferences/<slug>`,
  `/api/deadlines?within_days=90`, `/healthz`; the OpenAPI spec is at
  `/openapi.json` (the `/docs` and `/redoc` pages are off: they load
  third-party scripts).
- `/admin` — the review queue (see below). `/changes`, the audit changelog,
  is part of the admin area.

Deadlines are stored as dates with a timezone label (almost always AoE,
UTC−12); the browser shows your local time on hover.

## The update agent

The agent keeps the deadline/date data fresh. It has two layers:

1. **Feeds (free, no key)** — parses the community-maintained sources:
   [ai-deadlines](https://github.com/huggingface/ai-deadlines),
   [ccf-deadlines](https://github.com/ccfddl/ccf-deadlines),
   [sec-deadlines](https://sec-deadlines.github.io/), and the
   [ARR dates page](https://aclrollingreview.org/dates).
2. **Official pages (needs the API key)** — fetches each venue's official
   CFP/dates page; if its text changed since the last run (SHA-256 cache),
   Claude extracts the dates into a strict schema where **every date must
   carry a verbatim evidence quote**. Validation gates drop anything whose
   quote isn't actually on the page, whose dates are out of order, or whose
   year is implausible.
3. **ACL Anthology (free, no key)** — for the *ACL venues, reads the
   Anthology's authoritative metadata repo
   ([acl-org/acl-anthology](https://github.com/acl-org/acl-anthology)) and
   proposes proceedings links, release dates (the exact day a volume went
   online, from its `ingest-date`), and **accepted**-paper counts for the
   main and Findings tracks. For TACL it maps each yearly Anthology volume
   to a "Volumes" row on the journal's page — volume link plus article count
   (counted only once a year's volume is complete). The Anthology never publishes
   submission counts, so this can never invent an acceptance rate; small
   count drifts (withdrawn papers) and equivalent existing links are
   auto-suppressed so only genuine gaps reach the queue.

Both layers only ever queue **proposals**. Nothing touches the database
until you approve it.

```bash
make agent-dry     # = uv run python -m agent run --dry-run  (print, write nothing)
make agent         # fetch feeds + official pages, queue proposals for review
make agent-review  # approve/reject in the terminal (or use /admin in the browser)
```

Useful flags for `uv run python -m agent run`: `--only acl,ccs` (limit
venues), `--no-llm` (feeds only), `--force-pages` (re-extract unchanged
pages), `--offline DIR` (read feeds from local clones; used by tests).
Each run archives page snapshots under `data/snapshots/` and writes a
markdown report to `data/reports/`. Run it monthly — with the page-hash
cache, a typical run sends only a few changed pages to the API (cents).

The venue ↔ feed mapping and the official-page crawl list live in
`agent/registry.yaml`; a JS-rendered site can be marked `js: true`
(needs `uv sync --extra js && uv run playwright install chromium`).

## Admin

Set `CONFRADAR_ADMIN_PASSWORD` in `.env`, restart, and log in at
`/admin/login` (rate-limited; a random session that lasts
`CONFRADAR_SESSION_HOURS`, default 8, and ends with **Log out** in the header
or a restart). Then:

- **`/admin`** — the review queue: each proposal shows old → new, its
  confidence, sources, and (for official pages) the verbatim quote. Approve
  applies it instantly and logs it; reject discards it. Agent run history
  is on the same page.
- **`/admin/edit`** — manual corrections: edit any cycle or edition by hand,
  or add new ones. Manual edits are logged exactly like agent approvals.
- **`/changes`** — the audit changelog (admin-only): every applied change
  with old → new values, who applied it, and the source.
- **After any edit or approval**, persist the state back to the seed files
  so a future `make seed` can't lose it:

```bash
make export-seed   # = uv run python -m app.export_seed  → data/seed/*.yaml
```

Acceptance-rate and submission numbers are *not* touched by the agent —
they're curated per edition per track in `data/seed/*.yaml` (each stat
carries a `source_url`) and maintained via `/admin/edit`.

## Tests

```bash
make test          # pytest against a temp database seeded from data/seed/
```

## Layout

```
app/          FastAPI app: models, JSON API, server-rendered pages, viz (map
              SVGs), admin queue + manual edit, seed loader/exporter
agent/        update agent: registry.yaml, feed parsers, official-page fetch +
              LLM extraction + validation, diff → proposals, apply, reports
data/seed/    one YAML per venue — the durable dataset (editions, cycles,
              acceptance stats with per-fact sources)
migrations/   Alembic (make revision m="..." after editing app/models.py)
tests/        pytest suite: API, deadline logic, agent parsers/diff/LLM
              gates, admin edits, security regressions
scripts/      one-off maintenance scripts (kept for provenance)
```

## Deployment

`deploy/compose.yaml` runs the site behind Caddy (automatic HTTPS). The
containers run as a normal user with a read-only file system; only `data/`
is writable, and the code is mounted read-only from the repo. Secrets live
outside the repo, one env file per container (`web.env`, `caddy.env`,
`agent.env` in `../confradar-secrets/`); `deploy/split-env.sh` creates them
once from an existing `.env`. The app sets the browser security headers
itself (CSP, HSTS when a domain is set, no framing).
The admin area (`/admin`, `/changes`) answers only requests from the RUB
network (campus, eduroam, RUB VPN): Caddy blocks everyone else, and the app
checks again when `CONFRADAR_ADMIN_NETWORKS` is set.

## Data & credits

Seeded from official conference sites and cross-checked against community
datasets: ai-deadlines, ccf-deadlines, sec-deadlines, the ARR dates page,
the [ICORE portal](https://portal.core.edu.au/conf-ranks/) (CORE ranks),
[csconferences](https://github.com/emeryberger/csconferences) and other
acceptance-rate collections, the ACL Anthology, and venue proceedings pages.
Unknown values are null, never guessed. **Always double-check the official
CFP before planning a submission.**
