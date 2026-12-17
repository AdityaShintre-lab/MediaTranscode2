# Architecture v3 — review branch

This branch keeps the existing converter UI, cinematic intro, codec choices, Flask route contract and guest-session ownership. Its changes are staged; do not merge or change the live deployment until the review checklist is complete.

## What changed

- Vite 8 bundles the workspace, keeps the cinematic modules lazy-loaded, and packages the original HTML, styles, fonts and media without altering their bytes. The existing no-Node Flask quickstart still works using checked-in TypeScript output.
- The JSON network client and browser-worker lifecycle now use strict TypeScript. Requests have bounded deadlines, cancelled workers settle once, and unsupported browser exports retain the existing server fallback.
- A PostgreSQL/SQLite job ledger is available behind `JOB_DATABASE_URL`. Admission of sibling jobs is transactional. Starting, completing, retrying, cancelling, deleting and expiring jobs saves their state. On restart, queued/interrupted jobs are re-enqueued if the source is present; finished downloads and retry leases are recovered if their files still exist. A repeated interruption is bounded rather than retried indefinitely.
- The current processor remains single-instance. The SQLite file lock or PostgreSQL advisory lock prevents two processor processes from opening the same ledger. This is a restart-recovery foundation, not a distributed queue.
- Backend dependencies have a tested constraints file; frontend tooling has a lockfile. CI validates database recovery, actual FFmpeg conversion, typed code, built assets, browser workflows and the isolated preview.

## Run the updated project locally

The existing Python quickstart works without Node. For deterministic dependencies, use `python -m pip install -r requirements.txt -c constraints.txt`.

Optional durable state (PowerShell, from the repository root):

```powershell
$env:DATA_DIR = "$(Get-Location)/private/data"
$env:JOB_DATABASE_URL = "sqlite:///$($env:DATA_DIR)/jobs.sqlite3"
$env:CLEANUP_AFTER_HOURS = "6"
python backend/app.py
```

For PostgreSQL, use a dedicated database URL of the form `postgresql://user:password@host/database`, keep it in an environment variable, and point `DATA_DIR` at persistent private storage. Run exactly one API/processor process (the Dockerfile already does). The ledger is optional and defaults to the previous in-memory behaviour without `JOB_DATABASE_URL`. A durable ledger alone does **not** preserve media stored on Render's ephemeral filesystem: if media is missing, the job reports failure instead of serving a broken download. Avoid automatic overlapping deployments with the same job database: the exclusive processor lock intentionally refuses the second process.

To build the frontend (Node 22.12+):

```powershell
cd frontend
npm ci
npm run typecheck
npm run build
npm run verify:build
npm test
```

Vercel branch previews also default to isolated browser-only mode. A private static preview can be built with `$env:MEDIATRANSCODE_PREVIEW = "1"` before `npm run build`. It runs supported browser conversions, disables analytics and Google sign-in, and will not contact production. Server conversion requires an explicitly configured **separate** HTTPS staging API (`MEDIATRANSCODE_PREVIEW_API_BASE`) with the preview origin allowed in CORS. Never set that variable to the production backend. Clear the preview variables before a normal build. The staging API can set `STAGING_PREVIEW=1` with an exact HTTPS `CORS_ORIGINS` value, which removes the production and local browser origins and rejects unapproved browser requests. This is not network authentication: the API remains publicly reachable and guest ownership and signed media tokens still protect individual jobs. A free staging instance should process one job at a time and use short cleanup windows and limited video durations.

## Validation

- `python -m unittest discover -s tests -v` tests the legacy API, auth, real FFmpeg, SQLite recovery and (if `TEST_POSTGRES_URL` points to a dedicated throwaway database) PostgreSQL recovery.
- `npm run test:browser` from `frontend/` starts a local Flask service and Vite preview. It uses synthetic clips to exercise multi-output conversion, review, download, deletion, reload, mobile navigation and the intro. In browser-only preview mode it checks on-device conversion and verifies no calls reach the live backend.
- The browser suite requires installed Playwright Chromium (`npx playwright install chromium`) and system `ffmpeg`/`ffprobe`. It uses local test media only.

## Before production merge

1. Review the branch diff and confirm no UI changes are desired.
2. Test target devices and real creator clips (mobile WebCodecs, HDR, unusual MOV/MKV formats, long and large files).
3. Provision persistent private object storage and implement lifecycle/deletion handling before relying on the ledger across hosting restarts; R2 remains a distinct next step. Keep current ephemeral staging limits explicit.
4. Add distributed workers and tenant-scoped account ownership, then a versioned API, only after storage and abuse-control review. Google sign-in currently remains an optional profile, not ownership of media.
5. Test and measure a separate production-sized staging backend. No production pricing or hosting change is part of this branch.
