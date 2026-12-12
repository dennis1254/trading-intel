# Deployment

## Local or single server with Docker Compose

```bash
git clone https://github.com/dennis1254/trading-intel.git && cd trading-intel
cp backend/.env.example backend/.env       # fill in keys; set a long random API_TOKEN
export POSTGRES_PASSWORD='a-strong-password'
docker compose up -d --build
docker compose logs -f worker              # watch the scheduler
```

- Dashboard and API: `http://<host>:8000` (OpenAPI docs at `/docs`).
- Services: `db` (PostgreSQL 17, persistent volume), `api` (FastAPI), `worker` (hourly scan at :01
  WAT + 5-minute monitor). Run **one** worker; the cycle key keeps a second one from duplicating
  scans, but it would waste provider quota.
- Trigger a scan now: `curl -X POST -H "X-API-Token: $API_TOKEN" http://localhost:8000/api/scan`.

## Cloud

Any host that runs Docker works (a small VPS with 1 vCPU / 1-2 GB RAM is enough for phase 1):

1. Provision the server, install Docker, clone the repo, create `backend/.env`.
2. Put the API behind a reverse proxy with TLS (Caddy or nginx) and restrict access (the dashboard
   has no login in phase 1; use the proxy's basic auth or an IP allowlist).
3. Use a managed PostgreSQL if preferred: point `DATABASE_URL` at it and remove the `db` service.
4. Set `PUBLIC_BASE_URL` to the public URL so Telegram chart links work.

## Secrets

Keys live only in `backend/.env` (git-ignored) or the host's secret manager. Nothing is logged.
Write endpoints require `X-API-Token`.

## Logging and monitoring

Both containers log to stdout (`docker compose logs`). Each scan writes a `scan_runs` row with status
and per-instrument failure reasons, visible at `/api/status`. Phase 2 adds structured JSON logs,
health alerts to Telegram when a scan fails, and metrics.

## Upgrades

`git pull && docker compose up -d --build`. Phase 1 creates tables automatically; Alembic
migrations are introduced before any schema change in phase 2.

## Dashboard

The Next.js dashboard (`frontend/`) runs as the `web` service on port 3000. It calls the API from
the browser, so set `PUBLIC_API_URL` (build argument) to the API address users' browsers can reach,
and add the dashboard's origin to `CORS_ORIGINS` in `backend/.env`. Actions that change state
(start a scan or backtest, log a trade) need `API_TOKEN`, which each user pastes once on the
Settings page; it stays in that browser only.

For local development: `cd frontend && npm install && npm run dev` (expects the API on port 8000,
or set `NEXT_PUBLIC_API_URL`).

## Running natively on Windows (next to the MT5 bridge)

**One command:** after creating `mt5bridge\.env` (from `.env.example`) and `backend\.env`, double-click
`start-all.cmd` in the repository root. It checks that the two tokens match, installs missing
dependencies on first run, then opens the bridge, API, worker and dashboard in separate Windows
Terminal tabs (or PowerShell windows) and opens the dashboard in your browser.

Manual steps, if you prefer:

Tested pieces: the bridge on Windows with Python 3.14. The backend runs the same way:

```powershell
cd backend; py -m venv .venv; .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # set MT5_BRIDGE_URL, MT5_BRIDGE_TOKEN, API_TOKEN
uvicorn app.api.main:app --port 8000     # window 1
python -m app.worker                      # window 2 (Ctrl+C stops it cleanly)
```

SQLite (`trading_intel.db` in `backend/`) is the default database; Postgres is optional.
