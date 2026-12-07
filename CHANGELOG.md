# Draft Upgrade Changelog

Changes in this branch only. Production main is not modified.

## 2026-12-02
- Created feature/production-upgrades branch from main.
- Added shared project context and draft roadmap.
- No application code or production deployment changed.

## 2026-12-02 — Draft compressor implementation
- Added Convert/Compress selector to upload form.
- Added Light, Balanced and Strong compression presets using CPU-based libx264 CRF settings.
- Added approximate target-size bitrate mode with validation, audio bitrate allowance, and checks for unrealistically small targets.
- Compression preserves source resolution and outputs MP4; converter path remains unchanged.
- Added output-size and percentage-change reporting after completed jobs.
- Updated library and queue labels to identify compression jobs.
- These changes are on feature/production-upgrades only. They have not been locally run against FFmpeg or browser-tested yet; validation remains required before release.

## 2026-12-02 — Additional draft improvements
- Added multiple resolution outputs from one upload (one queued job per selected quality).
- Added browser-session ownership checks for job listing, downloads and deletion.
- Added authenticated download via header rather than putting the owner key in the URL.
- Added cancel controls and backend cancellation endpoint for queued/processing jobs.
- Added bounded worker pool, FFprobe stream validation, maximum duration, upload attempt rate limit and FFmpeg timeout.
- Added API smoke/security tests and CI test step.
- Added draft Privacy Policy and Terms pages.
- These draft changes need browser and real-media testing; they are not production-ready or deployed.

- Added direct skip-intro control and changed the cinematic video asset to direct streaming with metadata preload instead of full-asset Blob buffering.
- Added canonical/description/Open Graph metadata and sitemap/robots files.

- Multiple output qualities now share one uploaded source file to avoid duplicating large uploads; source is removed after the last sibling job finishes.
- Tightened draft upload rate limit (4 attempts per 10 minutes per IP) and default max video duration to 1 hour.
- Updated Settings page to describe server processing, temporary retention and session limitations.

- Added a server-wide active-job cap to prevent the in-memory queue growing without bound.
- Added an FFmpeg integration-test warning cleanup (closing subprocess output streams) and queued-job cancel coverage.

- Added upload progress reporting and a cancel-upload control.
- Added a draft release readiness checklist for manual tests, hosting, legal review and rollback.

## 2026-12-02 — Reliability and media compatibility pass
- Fixed shared-upload cleanup with per-source worker reference counts; a multi-quality upload is removed only after all submitted workers exit.
- Synchronized FFmpeg process startup/registration with the job lock and made cancellation state authoritative through probe, encode, validation and completion.
- Added FFprobe validation before a job can become Done; incomplete, unreadable or duration-mismatched outputs are rejected.
- Sanitized user-facing conversion errors while retaining detailed diagnostics in server logs.
- Added rotation and HDR metadata detection; the Library and Queue show a warning when an HDR source is converted without tone mapping.
- Added optional audio stream mapping and tested odd-sized portrait footage without audio.
- Added deterministic tests for cancellation during probing and termination of a registered FFmpeg process, plus shared-source cleanup and output validation tests.
- GitHub Actions passed the API tests, FFmpeg integration tests, Python syntax check and JavaScript syntax check for commit `c4cf410`. Later frontend/context edits and the latest cancellation-race test are awaiting the current CI run.
- All work remains on `feature/production-upgrades`; production `main`, Vercel and Render were not changed.
