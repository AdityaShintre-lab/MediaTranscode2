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

## Durable private staging (optional)

The review preview can use a separate owner-private ChatGPT Sites Worker with D1 and R2, implemented in `storage/`. It is not a production deployment. Render continues to run one FFmpeg processor. Set the processor's server-only `SITE_STORAGE_URL`, `SITE_STORAGE_TOKEN` (Sites service access credential), and `SITE_STORAGE_SECRET` (a separate random shared secret configured on the storage Worker). Never put those values in a frontend, Git, logs, or a deploy archive. The Worker requires both the Sites private access boundary and its own secret. With these variables, the staged processor uses the D1 ledger instead of local SQLite. Without them the application uses the original optional SQLite/PostgreSQL ledger and local media paths.

- The processor reserves private storage space before accepting a source. Original videos and validated converted outputs are stored as independently checksummed 4 MiB parts. The D1 ledger commits the job admission and completion; sources are released only after the final job or retry lease. The storage service reserves at most 2 GiB total, with at most 256 file reservations; files larger than 1 GiB are rejected. The original 750 MiB input limit remains.
- Starting a fresh processor claims a generation. D1 writes and file changes are fenced so an older processor cannot overwrite the current generation. This is single-processor failover, not horizontal scaling. Interrupted queued/processing jobs are restored and retried within the existing bounded recovery policy. Completed videos can be fetched from private storage on demand after loss of the local disk.
- For a private staging frontend build, set `MEDIATRANSCODE_PREVIEW=1`, `MEDIATRANSCODE_PREVIEW_API_BASE` to the separate staging origin, and `MEDIATRANSCODE_RESUMABLE=1`. The original UI is preserved. Resumable uploads keep an upload ID in the browser and verify each saved part before skipping it; reselect the same file and settings after a network interruption or processor restart. Admission is idempotent. The durable preview uses local browser storage for its existing guest key, so the same browser can reopen the library. Guest keys are not cross-device account ownership.
- Staging admission remains rate/queue limited, and the storage bridge is not exposed to the browser. The Render API still uses preview-origin restrictions and guest ownership; CORS alone is not network authentication. Production deployment should require tenant authentication and an abuse-control review.
- With the free staging policy, jobs are eligible for cleanup after 24 hours when the processor is active. Abandoned unreferenced storage reservations are eligible for garbage collection after 24 hours. The storage cap prevents unlimited retention; do not use this preview as permanent archival storage. No periodic keep-alive or paid compute service is required.
- `npm ci && npm test` in `storage/` runs the Worker against local D1 and R2. The Python durability integration uses that emulator with fresh empty directories, partial uploads, recovery, real FFmpeg, ownership and deletion. `DURABLE_E2E=1 npm run test:browser` in `frontend/` tests a real interrupted and resumed browser upload with the preserved UI.

## Before production merge

1. Review the branch diff and confirm no UI changes are desired.
2. Test target devices and real creator clips (mobile WebCodecs, HDR, unusual MOV/MKV formats, long and large files).
3. Review the optional D1/R2 storage lifecycle, retention, capacity and failure/recovery tests. Choose production storage quotas and policies before migrating live media.
4. Add distributed workers and tenant-scoped account ownership, then a versioned API, only after storage and abuse-control review. Google sign-in currently remains an optional profile, not ownership of media.
5. Test and measure a separate production-sized staging backend. No production pricing or hosting change is part of this branch.

## Staging security and reliability review

The same-origin preview build uses `MEDIATRANSCODE_PREVIEW=1`, `MEDIATRANSCODE_PREVIEW_SAME_ORIGIN=1`, and `MEDIATRANSCODE_RESUMABLE=1`. Do not set a cross-origin API base in this mode. The owner-private Sites Worker in `storage/preview-gateway.mjs` serves the original static workspace and forwards only allowed API routes to the separate staging origin. Configure a randomly generated 64-character hex `PREVIEW_GATEWAY_SECRET` in the preview Worker and the same value as `STAGING_GATEWAY_SECRET` in the Render staging service; keep both server-only. Once the gateway is verified, enable the Render secret to reject direct access even with a forged browser origin. Health checks stay public; the private gateway strips cookies and authorization headers and forwards media ranges as streams. Guest ownership remains unchanged and is not cross-device account ownership. Do not use this fixed staging gateway for production.

This review also validates settings before reserving storage, makes cancellation win over late requests, refreshes resumable reservations, fences deletion against file replacement, reuses secure storage connections, coalesces concurrent media restoration, recovers from short cold-start errors with bounded retries, and prevents signed media tokens from appearing in Gunicorn access logs. The pinned Python dependencies are audited in CI in addition to both npm dependency trees.

## Performance and enhancement review

See [PERFORMANCE_V3.md](PERFORMANCE_V3.md) for the free optimization design, reproducible benchmark and quality gates, open-source AI enhancement candidates, and alternative-hosting comparison.
