export function startConversion(worker, file, options, onProgress, idleMs = 60_000, totalMs = options.codec === "av1" ? 600_000 : 300_000) {
    let abort = () => { };
    const result = new Promise((resolve, reject) => {
        let settled = false;
        let idleTimer;
        const finish = (error, value) => {
            if (settled)
                return;
            settled = true;
            clearTimeout(timeout);
            clearTimeout(idleTimer);
            worker.terminate();
            worker.onmessage = null;
            worker.onerror = null;
            if (error)
                reject(error);
            else if (value)
                resolve(value);
            else
                reject(new Error("Browser conversion failed."));
        };
        const slow = () => finish(new Error("Browser conversion took too long."));
        const timeout = setTimeout(slow, totalMs);
        idleTimer = setTimeout(slow, idleMs);
        abort = () => finish(new DOMException("Conversion cancelled.", "AbortError"));
        worker.onerror = () => finish(new Error("Browser conversion failed."));
        worker.onmessage = ({ data }) => {
            if (settled)
                return;
            if ("error" in data)
                finish(new Error(data.error));
            else if ("buffer" in data)
                finish(undefined, data);
            else if (Number.isFinite(data.progress)) {
                clearTimeout(idleTimer);
                idleTimer = setTimeout(slow, idleMs);
                onProgress(data.progress);
            }
        };
        try {
            worker.postMessage({ file, ...options });
        }
        catch {
            finish(new Error("Browser conversion failed."));
        }
    });
    return { result, abort: () => abort() };
}
