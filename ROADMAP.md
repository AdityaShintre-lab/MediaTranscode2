# MediaTranscode2 Draft Upgrade Roadmap

Status: Active draft upgrades; code changes are on the feature branch and testing is ongoing.
Working branch: feature/production-upgrades
Production branch: main (protected by workflow; do not modify)
Target draft release: 8 December 2026 — prepare and review changes before this date; do not deploy without explicit approval.

## Phase 0 — Safe foundation
- [ ] Confirm branch and baseline
- [x] Shared project context (PROJECT_CONTEXT.md)
- [x] Roadmap (this file)
- [ ] Baseline smoke tests and record current behavior
- [x] Add CHANGELOG.md

## Phase 1 — Video features
- [x] Draft Video compressor mode (Light/Balanced/Strong)
- [x] Draft compression presets: Light / Balanced / Strong
- [x] Draft target-size mode (approximate; not guaranteed)
- [x] Draft source/output size and percentage saved
- [x] Draft multi-quality conversion from one upload
- [x] Validate output quality before entering upload state
- [ ] Preserve existing converter behavior

## Phase 2 — Security and privacy
- [x] Draft browser-session ownership checks for jobs
- [x] Draft owner checks for listing, download and deletion
- [x] Send job-list owner capability in a request header rather than a URL query
- [x] Reserve multi-output queue capacity atomically
- [x] Draft FFprobe validation of video stream and duration
- [x] Draft upload size cap, IP rate limit and duration cap
- [x] Draft FFmpeg processing timeout
- [ ] Security review of API routes and CORS

## Phase 3 — Reliability
- [x] Better FFmpeg failure reporting (basic FFmpeg output in failed job message)
- [x] Draft cancel queued/processing jobs
- [x] Draft bounded worker pool
- [ ] Accurate progress (avoid fake progress)
- [ ] Persistence across process restarts (database design)
- [ ] Durable file storage (object-storage design)

## Phase 4 — UX and performance
- [x] Skip intro / direct-to-tool path
- [x] Stream intro video instead of buffering entire file into a Blob
- [ ] Mobile/responsive review
- [ ] Video preview and metadata
- [x] Queue/library controls and clear states (delete/cancel, progress and results)
- [ ] Accessibility checks

## Phase 5 — Creator and app integrations
- [x] Document product direction, target integrators, and competitive categories
- [x] Draft phased integration architecture and proposed API contract
- [ ] Implement versioned API only after authentication and durable storage design
- [ ] API key lifecycle, scopes, tenant isolation, quotas and abuse controls
- [ ] Durable database, object storage and worker queue
- [ ] Signed webhooks with retries and delivery logs
- [ ] First cloud-storage integration (choose provider after feasibility review)
- [ ] Official publishing/editor integrations (later; subject to platform APIs and approvals)

See [API_INTEGRATION_ROADMAP.md](API_INTEGRATION_ROADMAP.md) for scope and sequencing.

## Phase 6 — Product infrastructure
- [ ] Analytics with minimal data collection
- [ ] User accounts
- [ ] Usage limits/credits
- [ ] Subscription/payment integration (after legal/security review)
- [ ] Monitoring and operational alerts

## Phase 7 — Quality and launch
- [ ] Backend tests
- [ ] Frontend tests/checks
- [ ] CI
- [ ] SEO metadata, sitemap, robots, Search Console setup
- [ ] README/deployment docs
- [x] Draft Terms and Privacy pages (operator/contact/copyright details still need legal review)
- [ ] FFmpeg build/license and codec/patent review
- [ ] Final acceptance testing on desktop/mobile
- [ ] Release checklist and rollback plan

## Priority principles
1. Security and privacy before public growth.
2. Reliable conversion before more features.
3. Compression must explain quality/file-size trade-offs and never promise a fixed result.
4. CPU-friendly production encoding; account for free-tier constraints.
5. Build integrations in layers: API contract, authentication, durable processing, webhooks, then provider/editor integrations.
6. Keep production untouched until the user explicitly approves.
