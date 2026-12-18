import {
  BlobSource, BufferTarget, Conversion, Input, MATROSKA, MP4, Mp4OutputFormat,
  Output, QTFF, QUALITY_HIGH,
} from "../vendor/mediabunny-1.66.7.min.mjs";

const PRESET_BOXES = {
  "1080p": [1920, 1080],
  "720p": [1280, 720],
  "480p": [854, 480],
};

self.onmessage = async ({ data: { file, preset, codec, compression, cap, maxBytes } }) => {
  // Keep the input cache bounded even for the larger automatic AVC file limit.
  const input = new Input({ source: new BlobSource(file, {maxCacheSize: 8 * 1024 * 1024}), formats: [MP4, QTFF, MATROSKA] });
  try {
    if (!self.VideoEncoder || !self.VideoDecoder) throw new Error("WebCodecs is unavailable.");
    const track = await input.getPrimaryVideoTrack();
    if (!track) throw new Error("No video track found.");
    const [width, height, duration, color, audio, inputCodec] = await Promise.all([
      track.getDisplayWidth(), track.getDisplayHeight(), input.computeDuration(),
      track.getColorSpace(), input.getPrimaryAudioTrack(), track.getCodec(),
    ]);
    if (duration <= 0 || duration > 600 || Math.max(width, height) > 1920 ||
        Math.min(width, height) > 1080 || ["pq", "hlg"].includes(color.transfer)) {
      throw new Error("This video needs server processing.");
    }

    const video = {
      codec, fit: "contain",
      hardwareAcceleration: codec === "av1" ? "no-preference" : "prefer-hardware",
    };
    const audioOptions = { codec: "aac" };
    const keepOriginalStreams = cap && file.size <= cap * 0.95 && inputCodec === codec &&
      (!audio || await audio.getCodec() === "aac");
    const largerSource = file.size > 100 * 1024 * 1024;
    // Larger automatic AVC sources are eligible for the lossless packet-copy
    // fast path only. Leave any newly eligible lossy encoding to the established
    // server settings until cross-device rate/distortion benchmarks approve it.
    if (largerSource && (compression || (cap && !keepOriginalStreams) ||
        inputCodec !== "avc" || codec !== "avc" || (audio && await audio.getCodec() !== "aac"))) {
      throw new Error("This video needs server processing.");
    }
    if (compression) {
      // Budget from the whole clip so a complex opening scene cannot inflate the estimate.
      const fraction = { light: 0.78, balanced: 0.55, strong: 0.32 }[compression];
      const rate = Math.floor(file.size * 8 / duration * fraction);
      let audioRate = 0;
      if (audio) {
        const stats = await audio.computePacketStats(200);
        const budget = Math.min(128000, Math.max(16000, Math.floor(rate / 5)));
        if (await audio.getCodec() === "aac" && stats.averageBitrate > 0 && stats.averageBitrate <= budget) {
          audioRate = Math.ceil(stats.averageBitrate);
        } else {
          audioRate = budget;
          audioOptions.bitrate = budget;
          audioOptions.forceTranscode = true;
        }
      }
      if (rate - audioRate < 10000) throw new Error("This bitrate needs server compression.");
      video.bitrate = rate - audioRate;
      video.forceTranscode = true;
    } else if (cap && !keepOriginalStreams) {
      const rate = Math.floor((cap * 0.90 - 24576) * 8 / duration);
      const sourceAudioRate = audio && await audio.getCodec() === "aac"
        ? Math.ceil((await audio.computePacketStats(200)).averageBitrate * 1.1) : 0;
      const copyAudio = sourceAudioRate > 0 && sourceAudioRate <= rate * 0.5;
      const audioRate = copyAudio ? sourceAudioRate :
        audio ? Math.min(128000, Math.max(16000, Math.floor(rate / 5))) : 0;
      const videoRate = rate - audioRate;
      if (videoRate < 10000) throw new Error("This file size needs server processing.");
      video.bitrate = Math.min(videoRate, 8000000);
      video.forceTranscode = true;
      if (audioRate && !copyAudio) {
        audioOptions.bitrate = audioRate;
        audioOptions.forceTranscode = true;
        if (audioRate < 48000) {
          audioOptions.numberOfChannels = 1;
          audioOptions.sampleRate = audioRate < 24000 ? 16000 : 24000;
        }
      }
      const limits = [[30000, 256, 144, 8], [65000, 426, 240, 12], [150000, 640, 360, 15], [300000, 854, 480, 24]];
      const limit = limits.find(([threshold]) => videoRate < threshold);
      if (limit) {
        const [, longEdge, shortEdge, fps] = limit;
        const scale = Math.min(1, longEdge / Math.max(width, height), shortEdge / Math.min(width, height));
        video.width = Math.max(2, Math.round(width * scale / 2) * 2);
        video.height = Math.max(2, Math.round(height * scale / 2) * 2);
        if ((await track.computePacketStats(200)).averagePacketRate > fps) video.frameRate = fps;
      }
    } else if (!cap) {
      const [longSide, shortSide] = PRESET_BOXES[preset] || [1280, 720];
      const [maxW, maxH] = height > width ? [shortSide, longSide] : [longSide, shortSide];
      const factor = Math.min(1, maxW / width, maxH / height);
      const outputWidth = Math.max(2, Math.floor(width * factor / 2) * 2);
      const outputHeight = Math.max(2, Math.floor(height * factor / 2) * 2);
      if (outputHeight !== height || outputWidth !== width || inputCodec !== codec) {
        if (largerSource) throw new Error("This output needs server processing.");
        video.width = outputWidth;
        video.height = outputHeight;
        video.bitrate = QUALITY_HIGH;
      }
    }

    const target = new BufferTarget();
    target.on("write", ({ end }) => {
      if (end > maxBytes) throw new Error("This output exceeds the browser size limit.");
    });
    const output = new Output({ format: new Mp4OutputFormat({ fastStart: false }), target });
    const conversion = await Conversion.init({
      input, output, tracks: "primary", video, audio: audioOptions,
    });
    const discarded = conversion.discardedTracks.find(item => item.track === track || item.track === audio);
    if (!conversion.isValid || discarded) {
      throw new Error(discarded?.reason || "This browser cannot convert all the required tracks.");
    }
    let lastProgress = 0;
    conversion.onProgress = value => {
      const progress = Math.min(99, Math.round(value * 100));
      if (progress > lastProgress) {
        lastProgress = progress;
        self.postMessage({ progress });
      }
    };
    await conversion.execute();
    const buffer = target.buffer;
    if (compression && buffer?.byteLength >= file.size) throw new Error("Device compression did not reduce the file size.");
    if (!buffer?.byteLength || buffer.byteLength > maxBytes || (cap && buffer.byteLength > cap)) {
      throw new Error("Browser output could not meet the requested file size.");
    }
    self.postMessage({
      buffer, duration, width: video.width ?? width, height: video.height ?? height,
    }, [buffer]);
  } catch (error) {
    self.postMessage({ error: error.message });
  } finally {
    input.dispose();
  }
};
