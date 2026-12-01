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
