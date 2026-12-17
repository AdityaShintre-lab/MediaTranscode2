const DEFAULT_TIMEOUT_MS = 90_000;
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
        if (!(response.headers.get("content-type") || "").includes("application/json")) {
            if ([502, 503, 504].includes(response.status)) {
                throw new Error(`The conversion server is starting up or busy (HTTP ${response.status}). Wait a minute and try again.`);
            }
            throw new Error(`The server did not answer with JSON (HTTP ${response.status}). ` +
                (base ? "Check the backend URL in frontend/config.js." : "No backend URL is set in frontend/config.js."));
        }
        const data = await response.json();
        if (!response.ok) {
            const error = data && typeof data === "object" && "error" in data ? data.error : undefined;
            throw new Error(typeof error === "string" ? error : `Request failed (HTTP ${response.status}).`);
        }
        return data;
    }
    catch (error) {
        if (options.signal?.aborted)
            throw error;
        if (controller.signal.aborted)
            throw new Error("The conversion server took too long to respond. Please try again.");
        if (error instanceof TypeError) {
            throw new Error("Could not reach the conversion server. It may be starting up, so wait a minute and try again.");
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
