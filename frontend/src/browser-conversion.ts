export interface ConversionOptions {
  preset: string;
  codec: "avc" | "av1";
  compression: string | null;
  cap: number | null;
  maxBytes: number;
}

export interface ConversionResult {
  buffer: ArrayBuffer;
  duration: number;
  width: number;
  height: number;
}

type WorkerMessage = ConversionResult | { progress: number } | { error: string };

export interface ConversionTask {
  result: Promise<ConversionResult>;
  abort: () => void;
}

export function startConversion(
  worker: Worker,
  file: File,
  options: ConversionOptions,
  onProgress: (progress: number) => void,
  idleMs = 60_000,
  totalMs = options.codec === "av1" ? 600_000 : 300_000,
): ConversionTask {
  let abort: () => void = () => {};
  const result = new Promise<ConversionResult>((resolve, reject) => {
    let settled = false;
    let lastProgress = -1;
    let idleTimer: ReturnType<typeof setTimeout>;
    const finish = (error?: Error, value?: ConversionResult) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      clearTimeout(idleTimer);
      worker.terminate();
      worker.onmessage = null;
      worker.onerror = null;
      worker.onmessageerror = null;
      if (error) reject(error);
      else if (value) resolve(value);
      else reject(new Error("Browser conversion failed."));
    };
    const slow = () => finish(new Error("Browser conversion took too long."));
    const timeout = setTimeout(slow, totalMs);
    idleTimer = setTimeout(slow, idleMs);
    abort = () => finish(new DOMException("Conversion cancelled.", "AbortError"));
    worker.onerror = () => finish(new Error("Browser conversion failed."));
    worker.onmessageerror = () => finish(new Error("Browser conversion failed."));
    worker.onmessage = ({ data }: MessageEvent<WorkerMessage>) => {
      if (settled) return;
      if (!data || typeof data !== "object") {
        finish(new Error("Browser conversion returned an invalid response."));
      } else if ("error" in data) finish(new Error(String(data.error)));
      else if ("buffer" in data) {
        if (!(data.buffer instanceof ArrayBuffer) || !data.buffer.byteLength ||
            data.buffer.byteLength > options.maxBytes || (options.cap !== null && data.buffer.byteLength > options.cap) ||
            !Number.isFinite(data.duration) || data.duration <= 0 ||
            !Number.isSafeInteger(data.width) || data.width <= 0 ||
            !Number.isSafeInteger(data.height) || data.height <= 0) {
          finish(new Error("Browser conversion returned an invalid video."));
        } else finish(undefined, data);
      }
      else if (Number.isFinite(data.progress) && data.progress >= 0 && data.progress <= 100 && data.progress > lastProgress) {
        lastProgress = data.progress;
        clearTimeout(idleTimer);
        idleTimer = setTimeout(slow, idleMs);
        onProgress(data.progress);
      }
    };
    try {
      worker.postMessage({ file, ...options });
    } catch {
      finish(new Error("Browser conversion failed."));
    }
  });
  return { result, abort: () => abort() };
}
