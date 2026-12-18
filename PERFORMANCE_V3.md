# Architecture V3 — performance and quality review

This round changes the existing review branch only; the original UI, public routes, compression settings, enhancement filter chain, and deployment plan remain unchanged. No new paid service, dependency, or AI model is required.

## Implemented

- **Warm resumable uploads:** two bounded browser upload lanes overlap latency. Saved part lengths and SHA-256 digests are verified before sending new data, progress measures acknowledged bytes, and completion waits for every lane. Failed writes remain resumable; cancellation/conflict cannot admit the upload.
- **No redundant source download:** the processor opportunistically retains Worker-acknowledged chunks in a private sparse cache. At finish, the durable manifest controls exact part length and checksum validation. The validated cache becomes the source by atomic rename. Missing/corrupt ranges are downloaded and verified; a cold instance can restore all parts. The cache is not an authority, is not served, and is removed on cancellation/admission. Existing temporary-disk headroom and retention checks remain.
- **Durable I/O:** two network operations overlap within one globally bounded file-transfer slot. A failed batch waits for its other lane before cleanup. Ordered assembly, checksums, processor fencing, and quota enforcement remain intact. No additional FFmpeg processes are started.
- **Encoder:** validated source details are reused across newly admitted sibling jobs; retries and restored sources still probe. Compatible AAC-LC audio is copied during ordinary conversion, preserving original packets. The old AAC encoder is a fallback for incompatible/mux-rejected streams. Compression and target-size audio budgets are unchanged. Video encoding profile, CRF, pixel format, scaling/filter chain, and checkpoint boundaries are unchanged.
- **On-device:** automatic AVC on capable browsers (reported 4+ GiB memory and 4+ logical cores) may consider inputs up to 250 MiB, compared to 100 MiB before. Newly eligible files can take the existing lossless AVC/AAC remux path only; resizing, lossy compression, incompatible media, and enhancement still fall back to the server. Keep the 128 MiB browser-output cap, 10-minute and 1080p SDR input limits, original AV1 limit, and sequential encoders. The source reader retains its bounded 8 MiB cache. No persistent client-side media cache is added.

## Reproducible quality and speed checks

Use the same FFmpeg version on one machine to avoid encoder-build differences. The benchmark creates synthetic clips only; it does not make network requests, send any user media, or use a configured database.

```bash
# From a checkout of the performance branch; the baseline is the last validated review commit.
git worktree add --detach ../mediatranscode-perf-baseline d3b310362c96a9ca3d5ef0a0d548367b33c6b724
python tools/benchmark_transcode.py --baseline ../mediatranscode-perf-baseline --rounds 4 --one-cpu
python tools/benchmark_transcode.py --baseline ../mediatranscode-perf-baseline --rounds 2 --one-cpu --enhance
```

The quality gate compares a SHA-256 hash of the encoded video stream, a decoded-frame checksum, and the output audio packets against source audio. It fails on a mismatch. The 480p synthetic clip is 8 seconds at 960×540, 24 fps; the enhancement case is 2 seconds at 320×180, 24 fps to 1080p. Local pre-deploy measurements on one Linux CPU (four 480p samples per revision): median conversion 2.688 s → 2.223 s (17.3% less time); admission probe plus conversion 2.802 s → 2.338 s (16.6% less time). Video stream and decoded-frame hashes matched exactly; new AAC stream matched the source. The two-run enhancement comparison was approximately unchanged (4.546 s → 4.525 s conversion median) and retained identical video packets and decoded frames. These are synthetic results, not promises for every input, hardware or network condition.

For the live private preview, warm `/api/health`, create a fresh synthetic guest owner, reserve a valid MP4 padded to 12.25 MiB with an MP4 `free` box, time reservation/chunk PUTs/finish/processing separately, download and verify 192 video frames at 480p and audio, then remove the job/reservation. Compare one lane on the baseline with two lanes on the candidate. Network and free-instance latency vary; repeat trials and report the range as well as the median. Before deployment the two baseline end-to-end trials took 98.935 s and 73.805 s (conversion + durable persistence: 24.611 s and 27.144 s; source admission: 42.679 s and 11.262 s).

## Open source and free AI enhancement - evaluated, not enabled by default

The existing [FFmpeg](https://ffmpeg.org/), [Mediabunny](https://github.com/Vanilagy/mediabunny), WebCodecs pipeline and preserved x264 encoder already provide open-source processing and compatible stream copying. Avoid swapping in another wrapper just to change the technology stack.

| Project | Appropriate use | Integration decision |
| --- | --- | --- |
| [Real-ESRGAN ncnn Vulkan](https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan) | Image/frame super-resolution on existing Intel/AMD/NVIDIA Vulkan GPUs; MIT code license | Strong native GPU enhancement candidate. Inspect model-weight terms separately. Benchmark temporal flicker, fine details, memory, color fidelity and speed first. Not suitable as a default CPU-only 512 MB service. |
| [ONNX Runtime Web](https://onnxruntime.ai/docs/tutorials/web/ep-webgpu.html) | GPU inference in compatible browsers via WebGPU | Most promising no-server-cost route for a separately validated ONNX super-resolution model. Require capability checks, verified model hashes/license, local memory/time limits and original enhancement fallback. |
| [RIFE ncnn Vulkan](https://github.com/nihui/rife-ncnn-vulkan) | Frame interpolation | Optional future smoothing feature; it deliberately creates frames and does not improve all footage. Keep separate from resolution conversion. |
| [Video2X](https://github.com/k4yt3x/video2x) | Reference implementation for GPU video enhancement | AGPL-3.0; review distribution/network-use and component/model licenses before adopting code. Do not silently incorporate this dependency. |

AI enhancement can hallucinate details, flicker across frames, alter faces/text, or be slower than the current filters. Open-source model software does not supply free hosted GPU capacity. Never send uploaded videos to an external demo, notebook, or shared inference endpoint without explicit permission. Use synthetic/public licensed test inputs with high-resolution reference frames; compare PSNR/SSIM, temporal consistency, playback, audio sync, and resource usage. Retain the current deterministic enhancement implementation until a candidate passes those gates on supported hardware. The current environment lacks an approved dedicated GPU/model runtime. No model binary or new third-party license was introduced.

## Hosting comparison (checked 18 December 2026)

- [Render free compute](https://render.com/docs/compute-plans): 0.1 CPU, 512 MB; existing secure staging service, suitable for preview, remains the no-new-account option. Free-instance resource and cold-start constraints remain.
- [Oracle Cloud Always Free A1](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm): documentation currently lists 2 Arm OCPUs and 12 GB memory equivalent allowance. Promising faster free VM **if** region capacity and account eligibility permit. Idle resources can be reclaimed. ARM image/FFmpeg and recovery tests, TLS, ingress configuration, quota/billing controls, and a separate staging deployment are required before migration. Never evade free-tier policies.
- [Koyeb free instance](https://www.koyeb.com/docs/reference/instances): 0.1 vCPU / 512 MB, not an obvious compute improvement.
- [Hugging Face Spaces](https://huggingface.co/docs/hub/en/spaces-overview): CPU Basic allocation has 2 vCPU / 16 GB, but the current docs require a paid plan to create Docker/Gradio compute Spaces. Static Sites remain free. Not a guaranteed zero-cost replacement for FFmpeg hosting.
- [Google Cloud Run](https://cloud.google.com/run/pricing): usage-based free allowance, not unlimited free CPU; a long-running async conversion processor needs the appropriate billing/execution model and durable queue. Avoid automatic cost exposure.

Recommendation: retain the tested private Site plus Render staging while optimizing free client processing. Evaluate an eligible OCI A1 VM as an isolated future staging processor, then run the same quality, security, recovery and speed suite before any switch. No new provider account, VM, paid SKU, or public endpoint has been provisioned in this round.
