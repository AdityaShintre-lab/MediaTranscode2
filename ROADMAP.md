# MediaTranscode2 Draft Upgrade Roadmap

Status: Active draft upgrades; code changes are on the feature branch and testing is ongoing.
Working branch: feature/production-upgrades
Production branch: main (protected by workflow; do not modify)

## Phase 0 — Safe foundation
- [ ] Confirm branch and baseline
- [ ] Shared project context (PROJECT_CONTEXT.md)
- [ ] Roadmap (this file)
- [ ] Baseline smoke tests and record current behavior
- [ ] Add CHANGELOG.md

## Phase 1 — Video features
- [x] Draft Video compressor mode (Light/Balanced/Strong)
- [x] Draft compression presets: Light / Balanced / Strong
- [x] Draft target-size mode (approximate; not guaranteed)
- [x] Draft source/output size and percentage saved
- [x] Draft multi-quality conversion from one upload
- [ ] Preserve existing converter behavior

## Phase 2 — Security and privacy
- [x] Draft browser-session ownership checks for jobs
- [x] Draft owner checks for listing, download and deletion
- [x] Draft FFprobe validation of video stream and duration
- [x] Draft upload size cap, IP rate limit and duration cap
- [x] Draft FFmpeg processing timeout
- [x] Draft privacy/retention notice and source cleanup; output cleanup is configured in Render
- [ ] Security review of API routes and CORS

## Phase 3 — Reliability
- [x] Better FFmpeg failure reporting (basic FFmpeg output in failed job message)
- [x] Draft cancel queued/processing jobs
- [ ] Accurate progress (avoid fake progress)
- [x] Draft bounded worker pool
- [ ] Persistence across process restarts (database design)
- [ ] Durable file storage (object-storage design)

## Phase 4 — UX and performance
- [x] Skip intro / direct-to-tool path
- [x] Stream intro video instead of buffering entire file into a Blob
- [ ] Mobile/responsive review
- [ ] Video preview and metadata
- [x] Queue/library controls and clear states (delete/cancel, progress and results)
- [ ] Accessibility checks

## Phase 5 — Product infrastructure (later)
- [ ] Analytics with minimal data collection
- [ ] User accounts
- [ ] Usage limits/credits
- [ ] Subscription/payment integration (after legal/security review)
- [ ] Monitoring and operational alerts

## Phase 6 — Quality and launch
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
5. Keep production untouched until the user explicitly approves.
