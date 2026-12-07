# MediaTranscode2 subscription proposal

## What visitors see

- **Free (current):** No account for uploads up to 500 MB per file. Keep conversion and compression available.
- **Pro (proposal):** Sign-in and a paid allowance for larger compression jobs. Start with a 1 GB input ceiling and a capped allowance, not unlimited processing. A possible test offer is ₹199/month for five large jobs; validate compute, storage, payment costs, and willingness to pay before setting any live price.

If someone chooses a video over 500 MB, show the applicable limit and the larger-file option before transmitting any file. Do not charge or collect sign-ins for an unavailable service.

## Prepared here

The workspace shows Free and planned Pro tiers. The upload form stops a file above the free limit without sending it. Flask enforces the same file limit on direct requests. A Google sign-in preview is available only when the backend has a public OAuth web client ID in `LARGE_UPLOAD_PREVIEW_GOOGLE_CLIENT_ID`; it verifies the ID token on the server and does not grant an upload or log or retain the token. Leave the preview off on the public site until ready. Use a test OAuth client and an authorized staging origin when verifying the Google flow. Do not use a client secret in the browser.

## Before enabling Pro

1. Keep large uploads out of the Flask multipart route. Issue short-lived, single-object multipart upload authorizations to authenticated, entitled users. Check declared size up front, then verify actual object size before handing it to FFmpeg. Apply per-account byte and job quotas, limit worker concurrency/time, and delete temporary objects with a lifecycle rule.
2. Store account ID, plan, entitlement, remaining allowance and job ownership durably. Check the entitlement on the API, not on a client flag. Start with account and per-job limits enforced before accepting file bytes.
3. Use hosted checkout with a provider that supports the user’s market. Verify payment webhooks, deduplicate deliveries, and handle renewals, cancellation and failed payments. Add clear billing, refund, retention and privacy information. Do not activate payments until the price, quotas and provider are approved.
4. Measure representative 500 MB and 1 GB jobs before committing to the proposed tier, and test storage cleanup, quota exhaustion, retries, and cancellation in staging.

## Competitive scan (December 7, 2026)

| Product | Commercial model | What the user controls |
| --- | --- | --- |
| [FreeConvert](https://www.freeconvert.com/video-compressor) | [Free conversion minutes, monthly plans and add-ons](https://www.freeconvert.com/pricing); compressor advertises 1 GB and an upgrade for more. | Target size as a percentage, CRF quality, maximum bitrate, codec, and compatibility. |
| [CloudConvert](https://cloudconvert.com/pricing) | A free daily credit allowance, one-time credits, or a monthly subscription. Pricing lists 1 GB free and charges primarily by successful processing time. | [Conversion API](https://cloudconvert.com/docs/operations/convert-files) supports engine selection where available; strong automation and job workflows. |
| [Convertio](https://convertio.co/pricing/) | Monthly credits, with paid limits that vary by tier; complex media consumes more credits. | [Its converter](https://convertio.co/video-converter/) exposes codec, bitrate, resolution, and aspect ratio. |
| [VEED](https://www.veed.io/tools/video-compressor) | Advertises up to 1 GB for its free compressor; paid tiers bundle larger files and editing features. | Compression slider, changing size estimates, resolution or bitrate settings. |
| [HandBrake](https://handbrake.fr/docs/en/latest/technical/video-cq-vs-abr.html) | Desktop alternative, not a hosted conversion subscription. | Constant quality versus average bitrate; shoppers can avoid uploading source files. |

These describe published controls and commercial plans, not an independent quality or speed comparison. They do not establish the private encoding pipelines of the hosted tools.

## Where MediaTranscode2 can win

- Lead with a specific outcome: **fit this clip under a chosen MB limit with the best quality the time and size budget allow**. Make the target a number in MB, show an understandable quality warning before upload, and show the measured output size after processing. If an export misses the strict target, don't silently return it as a success.
- The current FFmpeg H.264 profiles support quality-based CRF compression; the current target-size mode uses a one-pass bitrate estimate and is approximate. Benchmark a budgeted second pass or one bounded retry against it. Where compatible, keep H.264/AAC MP4 as the default and consider newer codecs only as explicit choices. Do not advertise higher quality without a measured benchmark.
- Start with test clips covering talking heads, screen recordings, motion, portrait clips, and silent video. Track percentage under the chosen limit, objective quality and visual review, median/p95 time, failure rate, and cost per successful job. Compare speed and quality at the same output-size budget.
- Offer direct resumable upload, one-click retry from the same source, and clear automatic deletion. Count only successful larger jobs toward paid allowance. Test a monthly plan for repeat users and optionally sell a one-time pack after validating demand; do not commit to unlimited CPU work.
