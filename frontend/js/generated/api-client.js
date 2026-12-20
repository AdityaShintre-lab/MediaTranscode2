const DEFAULT_TIMEOUT_MS = 90_000;
export class ApiRequestError extends Error {
    status;
    retryable;
    retryAfterMs;
    constructor(message, status, retryable = false, retryAfterMs) {
        super(message);
        this.status = status;
        this.retryable = retryable;
        this.retryAfterMs = retryAfterMs;
        this.name = "ApiRequestError";
    }
}
function retryAfter(value) {
    if (!value)
        return undefined;
    const delay = /^\d+$/.test(value) ? Number(value) * 1000 : Date.parse(value) - Date.now();
    return Number.isFinite(delay) ? Math.max(0, delay) : undefined;
}
export async function requestJson(base, path, options = {}, timeoutMs = DEFAULT_TIMEOUT_MS) {
    const controller = new AbortController();
    const abort = () => controller.abort(options.signal?.reason);
    if (options.signal?.aborted)
        abort();
    else
        options.signal?.addEventListener("abort", abort, { once: true });
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
        const response = await fetch(`${base}${path}`, { ...options, signal: controller.signal });
        const retryAfterMs = retryAfter(response.headers.get("retry-after"));
        if (!(response.headers.get("content-type") || "").includes("application/json")) {
            if ([429, 502, 503, 504].includes(response.status)) {
                throw new ApiRequestError(`The conversion server is starting up or busy (HTTP ${response.status}). Wait a minute and try again.`, response.status, true, retryAfterMs);
            }
            throw new Error(`The server did not answer with JSON (HTTP ${response.status}). ` +
                (base ? "Check the backend URL in frontend/config.js." : "No backend URL is set in frontend/config.js."));
        }
        const data = await response.json();
        if (!response.ok) {
            const error = data && typeof data === "object" && "error" in data ? data.error : undefined;
            throw new ApiRequestError(typeof error === "string" ? error : `Request failed (HTTP ${response.status}).`, response.status, [502, 503, 504].includes(response.status), retryAfterMs);
        }
        return data;
    }
    catch (error) {
        if (options.signal?.aborted)
            throw error;
        if (controller.signal.aborted)
            throw new ApiRequestError("The conversion server took too long to respond. Please try again.", undefined, true);
        if (error instanceof TypeError) {
            throw new ApiRequestError("Could not reach the conversion server. It may be starting up, so wait a minute and try again.", undefined, true);
        }
        if (error instanceof SyntaxError)
            throw new Error("The server returned an unreadable response. Please try again.");
        throw error;
    }
    finally {
        clearTimeout(timer);
        options.signal?.removeEventListener("abort", abort);
    }
}
