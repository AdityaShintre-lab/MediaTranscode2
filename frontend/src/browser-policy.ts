const MIB = 1024 * 1024;
const STANDARD_INPUT = 100 * MIB;
const LARGER_INPUT = 250 * MIB;

// BlobSource reads bounded slices instead of copying entire input files into
// JavaScript memory. Expand automatic AVC eligibility on capable devices,
// retaining the existing output, resolution/duration, AV1 and worker limits.
export function browserInputLimit(
  encoder: string, deviceMemory?: number, hardwareConcurrency?: number
): number {
  return encoder === "auto" && (deviceMemory ?? 0) >= 4 && (hardwareConcurrency ?? 0) >= 4
    ? LARGER_INPUT : STANDARD_INPUT;
}

export function needsServerForEntireSource(message: string): boolean {
  return message === "This video needs server processing." ||
    message === "WebCodecs is unavailable." ||
    message === "No video track found.";
}
