# Draft Release Checklist

Do not deploy this branch to production until the user explicitly approves.

## Automated checks
- [ ] GitHub Actions passes on the exact release commit
- [ ] Python syntax and API smoke tests pass
- [ ] FFmpeg integration tests pass (compression and multi-quality output)
- [ ] JavaScript module syntax check passes

## Manual browser tests
- [ ] Keyboard-only workspace smoke test (do not use a mouse):
  1. Skip the intro, then use Tab and Shift+Tab to reach Library and Upload; confirm a visible focus indicator on each control.
  2. Activate each view with Enter or Space and confirm the expected view opens.
  3. In Upload, Tab to the file picker and conversion controls; confirm their focus is visible and that Enter or Space activates buttons and selectable controls.
  4. Shift+Tab back through the same controls; confirm focus remains visible and the order is usable in reverse.
  5. Record any failure with the browser, operating system, focused control, and reproduction steps in a separate issue linked from this checklist review.
- [ ] Main production site remains unchanged
- [ ] Intro can be skipped and workspace is reachable
- [ ] Desktop and mobile layout
- [ ] Upload progress and cancel upload
- [ ] Conversion single quality
- [ ] Conversion multiple qualities in one upload
- [ ] Compression Light/Balanced/Strong
- [ ] Approximate target size, including too-small target validation
- [ ] Enhancement toggle and upscaling
- [ ] Queue status/progress and cancel
- [ ] Download in Library and Queue
- [ ] Delete completed/failed/cancelled jobs
- [ ] Output size comparison (smaller and larger outputs)
- [ ] Invalid file, unsupported extension, malformed file, over-limit file
- [ ] CORS preflight for DELETE/cancel/download/list owner headers
- [ ] Job-list owner token is sent in X-Owner-Key header, never in URL
- [ ] Queue capacity rejects a multi-output upload atomically when all outputs cannot fit
- [ ] Two separate browser sessions cannot see, download or delete each other's jobs
- [ ] Refresh/restart behavior and file expiration messages

## Hosting checks
- [ ] Confirm Render environment values: CORS_ORIGINS, SERVE_FRONTEND=0, MAX_CONCURRENT_JOBS=1, TRUST_PROXY=1, CLEANUP_AFTER_HOURS=6
- [ ] Confirm Render deployment disk/RAM limits and logs
- [ ] Confirm Vercel preview works and no production branch deployment is triggered
- [ ] Review retention and privacy wording against actual configuration

## Legal/product
- [ ] Replace draft policy placeholders with service operator/contact information
- [ ] Review FFmpeg build/license and codecs
- [ ] Legal review for public/commercial use
- [ ] Analytics/privacy disclosure (if analytics are enabled)
- [ ] Confirm abuse/copyright complaint contact and procedure

## Release
- [ ] Review diff from main
- [ ] User approves merge/deployment
- [ ] Merge to main
- [ ] Confirm Vercel/Render deploys
- [ ] Smoke-test live endpoints and upload/download/delete
- [ ] Keep rollback commit ready
