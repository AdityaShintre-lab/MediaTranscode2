# MediaTranscode2 Draft Upgrade Roadmap

Status: Draft planning. No feature implementation started yet.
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
- [ ] Multi-quality conversion from one upload
- [ ] Preserve existing converter behavior

## Phase 2 — Security and privacy
- [ ] Job/file ownership and access checks
- [ ] Prevent cross-user listing, download, deletion
- [ ] Validate actual media with ffprobe; don't trust extension/MIME alone
- [ ] Upload limits and abuse/rate controls
- [ ] FFmpeg time/resource limits
- [ ] Privacy/retention notice and automatic cleanup
- [ ] Security review of API routes and CORS

## Phase 3 — Reliability
- [ ] Better FFmpeg failure reporting
- [ ] Cancellation
- [ ] Accurate progress (avoid fake progress)
- [ ] Queue behavior under Render limits
- [ ] Persistence across process restarts (database design)
- [ ] Durable file storage (object-storage design)

## Phase 4 — UX and performance
- [ ] Skip intro / direct-to-tool path
- [ ] Optimize or defer large intro assets
- [ ] Mobile/responsive review
- [ ] Video preview and metadata
- [ ] Queue/library controls and clear states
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
- [ ] Terms, Privacy Policy, copyright/contact and retention disclosures
- [ ] FFmpeg build/license and codec/patent review
- [ ] Final acceptance testing on desktop/mobile
- [ ] Release checklist and rollback plan

## Priority principles
1. Security and privacy before public growth.
2. Reliable conversion before more features.
3. Compression must explain quality/file-size trade-offs and never promise a fixed result.
4. CPU-friendly production encoding; account for free-tier constraints.
5. Keep production untouched until the user explicitly approves.
