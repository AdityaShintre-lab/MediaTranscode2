import { ApiRequestError, requestJson } from "./api-client.js";
const MAX_PART = 8 * 1024 * 1024;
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
    async function call(route, options, timeout) {
        for (let attempt = 0;; attempt++) {
            controller.signal.throwIfAborted();
            try {
                return await requestJson(base, route, { ...options, signal: controller.signal }, timeout);
            }
            catch (error) {
                if (controller.signal.aborted || !(error instanceof ApiRequestError) || !error.retryable || attempt >= 1)
                    throw error;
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
        const saved = new Map(reservation.parts.map(part => [part.idx, part.sha]));
        for (let index = 0, offset = 0; offset < selectedFile.size; index++, offset += reservation.part_bytes) {
            controller.signal.throwIfAborted();
            const bytes = await selectedFile.slice(offset, offset + reservation.part_bytes).arrayBuffer();
            const sha = await sha256(bytes);
            if (saved.has(index) && saved.get(index) !== sha) {
                await cancel();
                throw new Error("The selected file differs from the saved upload. Start again with the correct video.");
            }
            if (!saved.has(index)) {
                try {
                    await call(path + "/" + index, { method: "PUT", headers: { ...headers, "Content-Type": "application/octet-stream", "X-Part-SHA256": sha }, body: bytes });
                }
                catch (error) {
                    if (error instanceof ApiRequestError && error.status === 409 && !controller.signal.aborted) {
                        await cancel();
                        throw new Error("The selected file differs from the saved upload. Start again with the correct video.");
                    }
                    throw error;
                }
            }
            progress(offset + bytes.byteLength, selectedFile.size);
        }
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
                await new Promise(resolve => setTimeout(resolve, 1000 * attempt));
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
