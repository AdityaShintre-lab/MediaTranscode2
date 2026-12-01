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
- Upload videos (MP4/MOV/MKV; configured upload limit previously 500 MB)
- Convert to MP4 at preset resolutions (1080p/720p/480p)
- Background conversion/jobs with status
- Optional enhancement/sharpening during upscaling
- Draft compressor (Light/Balanced/Strong and approximate target size)
- Draft multi-quality conversion in a single upload
- Draft session-owner token checks for job list/download/delete
- Draft cancellation, bounded queue, upload rate limit, FFprobe validation and processing timeout
- Draft Privacy/Terms pages, sitemap/robots, skip-intro option, streamed cinematic video
- Library/Queue interface and file download/delete controls
- Cinematic landing/intro experience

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

## Planned improvements (draft, not yet implemented)
- Video compressor: presets (Light/Balanced/Strong), target-size mode, estimated output size, before/after size and savings; estimate must be clearly labelled as estimate.
- Multi-quality output from one upload.
- Security/privacy: ownership and authorization, private file access, upload validation beyond extension, rate/abuse limits, resource/time limits, secure deletion/retention policy.
- Reliability: cancellation, honest progress/status, FFmpeg errors/timeouts, persistence, queue behavior and recovery.
- UX/performance: skip intro/direct converter, reduce intro asset download, mobile improvements, previews/metadata, accessibility.
- Analytics: privacy-conscious event tracking, avoid collecting filenames or video contents.
- Product infrastructure: database, object storage, accounts, credits/subscriptions and payment integration (later, not until architecture/security review).
- Testing: API and conversion tests, frontend checks, CI.
- SEO/launch: metadata, Open Graph, sitemap/robots, docs, privacy/terms/copyright/license review.

## Decisions and release policy
- Develop and test in this branch first.
- Keep a change log and roadmap updated.
- On user command “push it”, clarify whether they mean push the draft branch to GitHub or merge/deploy to production. Production deployment always requires explicit confirmation.
- Planned production release target discussed: 8 Dec 2026, subject to tests and readiness.
