# MediaTranscode2: 480p quality and ads

## 480p benchmark

Three eight-second, 854 × 480, 30 fps video-only clips: an animated scene from our own intro, a synthetic motion pattern, and a synthetic moving-text pattern. H.264/YUV420p, two encoder threads, nominal 500 kb/s video budget, 510,000-byte output cap. SSIM compares the decoded output to its same-resolution reference (higher is closer to that reference). Results are local single runs, not a comparison with any competitor or a customer-footage guarantee.

| Clip | Current-style veryfast, one pass (SSIM / KB / seconds) | Medium, one pass | Medium, two pass |
| --- | --- | --- | --- |
| Animated scene | .9045 / 482 / 1.22 | .9004 / 469 / 2.38 | .9037 / 506 / 3.21 |
| Motion | .9797 / 501 / .56 | .9824 / 499 / 1.21 | .9812 / 524 / 1.44 (missed cap) |
| Moving text | .9994 / 367 / .36 | .9996 / 238 / .62 | 1.0000 (rounded) / 483 / .91 |

Run `bash tools/quality/make-fixtures.sh` and `python tools/quality/bench_480p.py` from a scratch directory by pointing to the files in your checkout. The fixture generator requires FFmpeg with drawtext and a DejaVu font or a supplied FONT_FILE.

### Decision

- Keep the fast encode as default. Slower presets do not win every scene at a fixed nominal rate, and two-pass mode alone is not a guarantee of file size. The **Fit under file size** preview uses a more conservative video budget, verifies the actual MP4 bytes, and retries at most once. If it still misses the cap, it reports failure instead of serving a too-large result. The preview is bounded to clips of at most five minutes and two encoder threads.
- Preserve the source resolution in compression mode for normal even-sized input. Do not upscale or sharpen to claim restored detail. For 480p conversion, compare scaling filters only when resizing is actually needed; for already-480p sources, focus on encoder settings, rate allocation, and preserving color. Try mild denoise only on noisy clips; broad sharpening can worsen ringing and text edges. [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html)
- Before marketing a quality advantage, gather authorized talking-head, sports, screen, dark/HDR and portrait clips. Compare actual output bytes, fixed resolution, source/reference alignment, perceptual quality, side-by-side blind preference, processing time and success rate. Add [VMAF](https://github.com/Netflix/vmaf) where the test FFmpeg has it. Keep HDR handling and codec compatibility as separate cases. The test here did not compare other websites directly.

## Ads

The prototype adds a substantive public compression guide and no ad scripts. Keep the workspace, uploads, queue, downloads, login, and checkout ad-free. After approval, use one clearly identified manual display placement below the useful content on the guide, away from controls. Auto Ads exclusions are a poor fit for the workspace's client-side states. [Ad placement](https://support.google.com/adsense/answer/1346295?hl=en) · [Publisher content](https://support.google.com/publisherpolicies/answer/11112688?hl=en) · [Auto Ads exclusions](https://support.google.com/adsense/answer/9262311?hl=en)

Before activation: confirm eligibility of the current domain and wait for the site to be approved, use only the owner-provided publisher account and exact root `ads.txt` entry, and update privacy disclosures and applicable consent. Don't add a placeholder seller entry or load ad scripts in advance. Reserve the slot's dimensions; compare layout stability, page speed, and completed conversions against the ad-free baseline. Don't estimate revenue until you have eligible page views and measured RPM. [Site review](https://support.google.com/adsense/answer/12131223?hl=en) · [ads.txt](https://support.google.com/adsense/answer/12171612?hl=en) · [Consent requirements](https://support.google.com/adsense/answer/13554116?hl=en) · [Layout stability](https://developers.google.com/publisher-tag/guides/minimize-layout-shift)
