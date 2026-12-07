# Creator and App Integrations

Status: Product direction and technical plan only. This document does not claim that external integrations are implemented.

## Product goal

MediaTranscode should grow from a browser-based converter into a video-processing service that creators and other applications can call. A creator should be able to send a video from an existing workflow, request one or more outputs, track processing, and receive the finished files without manually repeating the same steps on the MediaTranscode website.

The integration promise is not simply "we have an API". It must be dependable, secure, documented, and easier to use than running FFmpeg or another provider directly.

## Who could integrate it, and why

- Creator tools and small editing apps: offer export presets or batch processing without building and maintaining their own transcoding infrastructure.
- Agencies and social-media teams: standardise delivery formats and create multiple resolutions for clients.
- SaaS products with user-uploaded video: outsource conversion and compression rather than operating FFmpeg workers themselves.
- Developers and automation builders: connect processing to their own upload forms, cloud storage, CMS, or publishing workflow.

Potential integrations are opportunities, not confirmed partnerships. Larger platforms may prefer their own processing pipelines or established vendors. MediaTranscode needs a clear advantage (simple API, predictable cost, reliable processing, useful presets, and good support) before they have a reason to adopt it.

## Competitive position to validate

Relevant alternatives include:
- Cloudinary and ImageKit: broader media-management and image/video delivery platforms.
- Mux and api.video: video infrastructure APIs focused on video ingestion, processing, hosting, and delivery.
- AWS Elemental MediaConvert: powerful cloud transcoding for teams already using AWS.
- Shotstack: video editing/rendering API and automation workflows.
- HandBrake and FFmpeg: free/self-hosted tools that are strong substitutes for basic conversion.

These are not all identical competitors. Some are full video infrastructure platforms; others are tools or underlying engines. Before making public comparison claims, validate current pricing, features, limits, and terms from their official documentation.

## Recommended build sequence

### Phase A — Stable API contract (first integration milestone)
- Preserve the existing website endpoints; do not break the current frontend.
- Introduce a separate versioned namespace, `/api/v1/`.
- Define request/response schemas for upload, job status, cancellation, and result retrieval.
- Return consistent JSON errors, HTTP status codes, request IDs, and documented limits.
- Support asynchronous jobs: submit once, poll status, retrieve result when complete.
- Add OpenAPI documentation and copy-paste examples (curl and Python).
- Keep this phase in a development/test environment until authentication and storage are ready.

### Phase B — API keys and tenant ownership
- Issue per-integration API keys; store only a secure hash of each key.
- Show the secret once at creation; never log or return it again.
- Support revoke/rotate, scopes, last-used time, and per-key usage limits.
- Associate every job and file with an account/tenant; enforce ownership on every endpoint.
- Add rate limits, quotas, file/duration limits, and abuse controls.
- Do not ship a public API protected only by the existing browser session key. That key is for the website's temporary browser workflow, not third-party authentication.

### Phase C — Durable processing foundation
- Move job state from process memory to a database (for example PostgreSQL).
- Move uploads/results from ephemeral local disk to private object storage.
- Use a durable queue/worker model; make retries safe and jobs idempotent.
- Use short-lived signed download URLs; define retention and deletion behaviour.
- Add operational monitoring, logs, and alerts before promising production reliability.

### Phase D — Webhooks
- Let an integration register a callback URL.
- Sign webhook payloads with a per-endpoint secret and timestamp.
- Include event ID, job ID, status, output metadata, and a result reference.
- Retry transient failures with backoff; document delivery guarantees.
- Provide event replay or delivery logs and prevent duplicate processing with idempotency.

### Phase E — Cloud storage and creator workflow integrations
- Start with one provider only after API, auth, and durable storage work.
- Evaluate Google Drive and Dropbox import/export; use OAuth with least-privilege scopes.
- Keep creator in control of the files and make disconnect/revoke clear.
- Add a downloadable preset/profile for common creator workflows.

### Phase F — Publishing and editor integrations
- Investigate YouTube and other platform publishing only through their official APIs and current policies. OAuth, permissions, review requirements, quotas, and user consent may apply.
- Do not promise direct Instagram/YouTube publishing until an approved, tested integration exists.
- Consider a lightweight desktop helper, watch-folder workflow, or editor extension only after the API is stable. A Premiere Pro plugin is a later-stage project, not a first milestone.

## Minimum API shape (proposal)

- `POST /api/v1/jobs` — submit a video and requested operation/presets; require an idempotency key.
- `GET /api/v1/jobs/{job_id}` — read status and progress.
- `POST /api/v1/jobs/{job_id}/cancel` — cancel an active job.
- `GET /api/v1/jobs/{job_id}/result` — obtain a short-lived result URL when complete.
- `GET /api/v1/account/usage` — inspect quota and usage.
- `POST /api/v1/webhook-endpoints` and `DELETE /api/v1/webhook-endpoints/{id}` — manage callbacks (later phase).

This is a proposed contract, not a statement that these routes currently exist.

## What must be true before inviting third-party developers

- Authentication and tenant isolation have been security-reviewed.
- Job state and files survive worker/server restarts.
- Limits, pricing/quotas, retention, privacy, and support contact are clear.
- API documentation and examples work against a staging environment.
- Webhook signing/retry behaviour is tested before callbacks are advertised.
- There is monitoring and a documented incident/abuse response process.

## Scope for the 8 December draft release

The 8 December push is the planned release date for the prepared and reviewed draft changes, not a reason to ship unsafe infrastructure. By that date, prioritise:
1. A clear integration roadmap and product positioning.
2. A documented API contract and example request/response flows.
3. A technical feasibility review against the current Flask/Render architecture.
4. A realistic next-phase estimate and known limitations.

Do not expose a public third-party API, create pretend API keys, promise webhooks/cloud integrations, or connect external creator accounts until the required security, database, storage, and platform approvals are in place. Keep all work on `feature/production-upgrades`; do not merge or deploy to production without explicit approval.
