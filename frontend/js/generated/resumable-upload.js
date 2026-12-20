import { ApiRequestError, requestJson } from "./api-client.js";
const MAX_PART = 8 * 1024 * 1024;
// Two requests overlap network/Worker latency without flooding the free
// processor or buffering the complete upload in the browser.
const PARALLEL_PARTS = 2;
const hex = (bytes) => Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, "0")).join("");
const sha256 = async (bytes) => hex(await crypto.subtle.digest("SHA-256", bytes));
export function startResumableUpload(base, form, ownerKey, progress, storage = localStorage) {
    const controller = new AbortController();
    const headers = { "X-Owner-Key": ownerKey };
    let path = "";
    let storageKey = "";
    let cancellation;
    const remove = () => { try {
        storage.removeItem(storageKey);
    }
    catch { /* Resume is optional when storage is disabled. */ } };
    const cancel = async () => {
        if (!path)
            return;
        await requestJson(base, path, { method: "DELETE", headers });
        remove();
    };
    function wait(delay) {
        return new Promise((resolve, reject) => {
            controller.signal.throwIfAborted();
            const abort = () => {
                clearTimeout(timer);
                reject(controller.signal.reason);
            };
            const timer = setTimeout(() => {
                controller.signal.removeEventListener("abort", abort);
                resolve();
            }, delay);
            controller.signal.addEventListener("abort", abort, { once: true });
        });
    }
    async function call(route, options, timeout) {
        for (let attempt = 0;; attempt++) {
            controller.signal.throwIfAborted();
            try {
                return await requestJson(base, route, { ...options, signal: controller.signal }, timeout);
            }
            catch (error) {
                if (controller.signal.aborted || !(error instanceof ApiRequestError) || !error.retryable || attempt >= 1)
                    throw error;
                const delay = Math.max(1000, error.retryAfterMs ?? 0);
                // Do not retry sooner than requested by the provider or hang the upload indefinitely.
                if (delay > 30_000)
                    throw error;
                await wait(delay);
            }
        }
    }
    const result = (async () => {
        const file = form.get("video");
        if (!(file instanceof Blob) || !("name" in file))
            throw new Error("Choose a video first.");
        const selectedFile = file;
        const extension = selectedFile.name.split(".").at(-1)?.toLowerCase();
        if (!extension || !["mp4", "mov", "mkv"].includes(extension))
            throw new Error("Only MP4, MOV and MKV files are supported.");
        const fields = {};
        for (const key of ["preset", "presets", "operation", "compression", "target_size_mb", "enhance"]) {
            const value = form.get(key);
            if (typeof value === "string")
                fields[key] = value;
        }
        const signature = JSON.stringify([ownerKey, selectedFile.name, selectedFile.size, selectedFile.lastModified, fields]);
        storageKey = `mediatranscode-resume-${await sha256(new TextEncoder().encode(signature).buffer)}`;
        let uploadId = null;
        try {
            uploadId = storage.getItem(storageKey);
        }
        catch { /* Resume is optional when storage is disabled. */ }
        if (!uploadId || !/^[0-9a-f]{32}$/.test(uploadId)) {
            uploadId = crypto.randomUUID().replaceAll("-", "");
            try {
                storage.setItem(storageKey, uploadId);
            }
            catch { /* Continue without a stored resume ID. */ }
        }
        path = `/api/chunked-uploads/${uploadId}/${extension}`;
        controller.signal.throwIfAborted();
        let reservation;
        try {
            reservation = await call(path, {
                method: "POST", headers: { ...headers, "Content-Type": "application/json" },
                body: JSON.stringify({ size: selectedFile.size, filename: selectedFile.name, fields }),
            });
        }
        catch (error) {
            if (error instanceof ApiRequestError && error.status === 409 && error.message.includes("Upload cancelled"))
                remove();
            throw error;
        }
        if (reservation.admitted && reservation.jobs) {
            remove();
            progress(selectedFile.size, selectedFile.size);
            return { jobs: reservation.jobs };
        }
        if (!Number.isSafeInteger(reservation.part_bytes) || reservation.part_bytes <= 0 || reservation.part_bytes > MAX_PART || !Array.isArray(reservation.parts)) {
            throw new Error("The server returned invalid upload settings.");
        }
        const partBytes = reservation.part_bytes;
        const partCount = Math.ceil(selectedFile.size / partBytes);
        const readPart = (index) => selectedFile.slice(index * partBytes, (index + 1) * partBytes).arrayBuffer();
        const saved = new Map();
        let loaded = 0;
        // Validate every already-saved byte before sending any new part. A
        // reselection with the same name/size but different contents is rejected.
        for (const part of reservation.parts) {
            if (!Number.isSafeInteger(part.idx) || part.idx < 0 || part.idx >= partCount ||
                saved.has(part.idx) || !/^[0-9a-f]{64}$/.test(part.sha) ||
                part.bytes !== Math.min(partBytes, selectedFile.size - part.idx * partBytes)) {
                throw new Error("The server returned invalid saved upload parts.");
            }
            controller.signal.throwIfAborted();
            const bytes = await readPart(part.idx);
            if (await sha256(bytes) !== part.sha) {
                await cancel();
                throw new Error("The selected file differs from the saved upload. Start again with the correct video.");
            }
            saved.set(part.idx, part.sha);
            loaded += bytes.byteLength;
            progress(loaded, selectedFile.size);
        }
        let nextPart = 0;
        let failure;
        let conflict = false;
        async function sendParts() {
            while (!failure && !conflict && !controller.signal.aborted && nextPart < partCount) {
                const index = nextPart++;
                if (saved.has(index))
                    continue;
                try {
                    const bytes = await readPart(index);
                    const sha = await sha256(bytes);
                    controller.signal.throwIfAborted();
                    // On a transient sibling failure, let this already-selected part
                    // finish so the next attempt can resume it. A conflicting source or
                    // explicit cancellation still prevents further writes.
                    if (conflict)
                        return;
                    await call(path + "/" + index, { method: "PUT", headers: { ...headers, "Content-Type": "application/octet-stream", "X-Part-SHA256": sha }, body: bytes });
                    // Parts may finish out of order. Report acknowledged bytes, not the
                    // offset of the last part, so progress is monotonic and accurate.
                    loaded += bytes.byteLength;
                    progress(loaded, selectedFile.size);
                }
                catch (error) {
                    if (error instanceof ApiRequestError && error.status === 409 && !controller.signal.aborted) {
                        conflict = true;
                    }
                    failure ??= { error };
                }
            }
        }
        // Settle both lanes before cancellation/finish, including when one lane
        // fails. No request can recreate the reservation after cleanup.
        await Promise.all(Array.from({ length: PARALLEL_PARTS }, sendParts));
        controller.signal.throwIfAborted();
        if (conflict) {
            await cancel();
            throw new Error("The selected file differs from the saved upload. Start again with the correct video.");
        }
        if (failure)
            throw failure.error;
        // Completion is idempotent: the server can return the previously admitted job group.
        let attempt = 0;
        while (true) {
            try {
                const response = await call(path + "/finish", { method: "POST", headers }, 15 * 60 * 1000);
                remove();
                return response;
            }
            catch (error) {
                if (error instanceof ApiRequestError && [400, 413, 422].includes(error.status ?? 0))
                    remove();
                if (!(error instanceof ApiRequestError) || error.status !== 409 || !error.message.includes("already admitting") || attempt++ >= 3)
                    throw error;
                await wait(1000 * attempt);
                controller.signal.throwIfAborted();
            }
        }
    })().catch(async (error) => {
        if (controller.signal.aborted) {
            try {
                await (cancellation ?? cancel());
            }
            catch {
                throw new Error("Could not confirm cancellation. Check the queue for active jobs.");
            }
            throw new Error("Upload cancelled.");
        }
        throw error;
    });
    return { result, abort: () => {
            if (controller.signal.aborted)
                return;
            controller.abort();
            if (path) {
                cancellation = cancel();
                cancellation.catch(() => { });
            }
        } };
}
