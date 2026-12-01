# MediaTranscode2 — Shared Project Context

Last updated: 2026-12-02

## Repository and deployment
- GitHub: https://github.com/AdityaShintre-lab/MediaTranscode2
- Production frontend: https://mediatranscode.vercel.app
- Production backend: https://mediatranscode2-api.onrender.com
- Default production branch: main
- Draft branch: feature/production-upgrades
- Frontend: HTML/CSS/JavaScript hosted on Vercel
- Backend: Python Flask + FFmpeg in Docker hosted on Render

## Current project goals
Build a reliable, privacy-conscious video conversion and compression service, eventually suitable for real users and monetization—not just an OJT demo.

## Existing capabilities (verified on the draft branch as of 2026-12-02)
- Upload MP4/MOV/MKV videos (configured upload limit: 500 MB).
- Convert to MP4 at 1080p / 720p / 480p presets.
- Convert one upload into multiple quality outputs.
- Compress using Light / Balanced / Strong CRF profiles or approximate target-size bitrate mode.
- Optional Lanczos upscaling + denoise + sharpening + contrast/saturation adjustment; this is FFmpeg filter processing, not AI super-resolution.
- Background jobs with queue, progress, cancellation, and Library/Queue views.
- Delete completed/cancelled jobs and download completed MP4 files.
- Browser-session owner key checks for job listing/download/delete; this is not full user authentication.
- Upload extension checks, FFprobe media validation, upload rate limiting, bounded queue and processing timeout.
- Shared upload files are reference-counted across multi-quality jobs and released only after all workers exit.
- FFmpeg process registration and job-state checks are synchronized to reduce cancellation races.
- Completed outputs are checked with FFprobe for readability, dimensions and approximate duration before being marked Done.
- Portrait rotation metadata and HDR transfer metadata are detected; HDR is not tone-mapped, and the UI warns that colours may differ.
- Optional audio mapping supports videos without an audio stream; output scaling handles odd source dimensions.
- API and FFmpeg integration tests run in GitHub Actions; JavaScript syntax is checked in CI.
- Privacy/Terms pages, sitemap/robots, skip-intro option and cinematic landing experience.

## Hosting constraints
- Render free service has limited RAM/CPU and may sleep; CPU-only encoding is expected.
- Temporary local storage and in-memory job data may be lost on restart/redeploy.
- Do not rely on GPU encoding in production; use CPU-friendly FFmpeg settings.
- Keep the static frontend compatible with Vercel.

## Safety rules for work
1. Never modify/deploy production (main, Vercel, Render) without explicit user approval.
2. Make all draft changes on feature/production-upgrades.
3. Preserve current working features and visual identity; avoid unnecessary redesign.
4. Before edits, inspect the current file and understand surrounding code.
5. Implement in small batches; test each batch and report what passed/failed.
6. Do not claim a test passed unless it was actually run.
7. Avoid adding dependencies unless justified.
8. Keep code understandable for the user; teach important changes in beginner-friendly English + Marathi mix, step-by-step.
9. The user wants to understand and explain the code for presentations/viva; don't simply make changes without explaining.
10. Don't add AI-generated sounding copy, watermarks, or unnecessary file/comment clutter.

## Remaining improvements (not yet implemented / not yet production-ready)
- Durable database-backed job records and queue recovery across Render restarts.
- Persistent object storage and secure, expiring download links; current Render local files are ephemeral.
- Real user accounts/authentication and authorization; current owner key is a browser-session token, not an account system.
- Stronger media security review, content/codec limits, and abuse controls before accepting untrusted public traffic at scale.
- Explicit cancellation/retry semantics and more adversarial concurrency tests.
- Broader media compatibility matrix: HEVC/AV1, 10-bit, HDR tone mapping, rotation edge cases, damaged files, variable frame rate, subtitles/attachments, very short/long media.
- Production analytics with privacy-conscious event tracking; do not collect filenames or video contents.
- Frontend performance, mobile accessibility, previews/metadata, and reduced landing-page asset downloads.
- Creator/editor integrations, API keys, webhooks, and upload workflows; these are roadmap concepts, not current capabilities.
- Accounts, credits/subscriptions and payment integration only after architecture/security review.
- SEO, launch, privacy/terms/copyright/license review.

## Decisions and release policy
- Develop and test in this branch first.
- Keep a change log and roadmap updated.
- On user command “push it”, clarify whether they mean push the draft branch to GitHub or merge/deploy to production. Production deployment always requires explicit confirmation.
- Planned production release target discussed: 8 Dec 2026, subject to tests and readiness.
