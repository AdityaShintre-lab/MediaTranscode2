const PART_BYTES = 4 * 1024 * 1024;
const MAX_FILE_BYTES = 1024 * 1024 * 1024;
const MAX_STORAGE_BYTES = 2 * 1024 * 1024 * 1024;
const MAX_FILES = 256;
const MAX_JOBS = 160;
const KEY = /^(src|out)_[a-f0-9]{64}$/;
const SHA = /^[a-f0-9]{64}$/;
const EPOCH = /^[a-f0-9]{32}$/;
const JOB = /^[a-f0-9]{10}$/;
const GUARD = "EXISTS (SELECT 1 FROM processor WHERE id=1 AND epoch=?)";
const json = (data, status = 200) => Response.json(data, {status, headers: {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}});
class Rejected extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
function requireThat(ok, status, message) { if (!ok) throw new Rejected(status, message); }
function authorized(actual, expected) {
  if (typeof expected !== "string" || expected.length < 48 || !actual || actual.length !== expected.length) return false;
  let difference = 0;
  for (let i = 0; i < expected.length; i++) difference |= actual.charCodeAt(i) ^ expected.charCodeAt(i);
  return difference === 0;
}
const hex = bytes => Array.from(new Uint8Array(bytes), n => n.toString(16).padStart(2, "0")).join("");
const now = () => Math.floor(Date.now() / 1000);
async function boundedBody(request, max) {
  const length = request.headers.get("content-length");
  requireThat(length === null || (/^\d+$/.test(length) && Number(length) <= max), 413, "Request is too large.");
  if (!request.body) return new Uint8Array();
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > max) {
        await reader.cancel();
        throw new Rejected(413, "Request is too large.");
      }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const result = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) { result.set(chunk, offset); offset += chunk.byteLength; }
  return result;
}
async function bodyJson(request, max = 1024 * 1024) {
  const bytes = await boundedBody(request, max);
  let data;
  try { data = JSON.parse(new TextDecoder().decode(bytes)); }
  catch { throw new Rejected(400, "Invalid JSON."); }
  requireThat(data && typeof data === "object" && !Array.isArray(data), 400, "Invalid JSON object.");
  return data;
}
async function currentEpoch(db) {
  return (await db.prepare("SELECT epoch FROM processor WHERE id=1").first())?.epoch;
}
async function requireEpoch(db, epoch) {
  requireThat(EPOCH.test(epoch || "") && await currentEpoch(db) === epoch, 409, "Processor generation is no longer current.");
}
async function file(db, key) {
  requireThat(KEY.test(key || ""), 400, "Invalid file key.");
  return db.prepare("SELECT * FROM files WHERE key=?").bind(key).first();
}
async function info(db, key) {
  const row = await file(db, key);
  if (!row || row.state === "deleting") throw new Rejected(404, "File not found.");
  const result = await db.prepare("SELECT idx,sha,bytes FROM parts WHERE key=? AND ready=1 ORDER BY idx").bind(key).all();
  return {key, size: row.size, metadata: JSON.parse(row.metadata), ready: row.state === "ready", part_bytes: PART_BYTES, parts: result.results};
}
function objectKey(row, index, sha) { return `files/${row.version}/${index}/${sha}`; }
async function guardedChanges(db, epoch, statements) {
  const result = await db.batch([...statements, db.prepare("SELECT epoch FROM processor WHERE id=1")]);
  requireThat(result.at(-1).results[0]?.epoch === epoch, 409, "Processor generation is no longer current.");
  return result;
}
async function deleteFile(env, epoch, key, {version, cutoff} = {}) {
  const db = env.DB;
  const row = await file(db, key);
  if (!row || (version && row.version !== version)) return false;
  const [marked] = await guardedChanges(db, epoch, [
    db.prepare(`UPDATE files SET state='deleting' WHERE key=? AND version=? AND ${GUARD}
      AND (? IS NULL OR state='deleting' OR updated_at<?)`).bind(key, row.version, epoch, cutoff ?? null, cutoff ?? null)
  ]);
  if (!marked.meta.changes) return false;
  let cursor;
  do {
    await requireEpoch(db, epoch);
    const page = await env.MEDIA.list({prefix: `files/${row.version}/`, limit: 1000, ...(cursor ? {cursor} : {})});
    if (page.objects.length) await env.MEDIA.delete(page.objects.map(o => o.key));
    cursor = page.truncated ? page.cursor : undefined;
  } while (cursor);
  await guardedChanges(db, epoch, [
    db.prepare(`DELETE FROM parts WHERE key=? AND ${GUARD} AND EXISTS
      (SELECT 1 FROM files WHERE key=? AND version=? AND state='deleting')`).bind(key, epoch, key, row.version),
    db.prepare(`DELETE FROM files WHERE key=? AND version=? AND state='deleting' AND ${GUARD}`).bind(key, row.version, epoch),
  ]);
  return true;
}

async function dispatch(request, env) {
  const url = new URL(request.url);
  const path = url.pathname;
  const method = request.method;
  if (path === "/" && method === "GET") return json({service: "MediaTranscode staging persistence"});
  requireThat(path.startsWith("/internal/"), 404, "Not found.");
  requireThat(authorized(request.headers.get("X-Storage-Secret"), env.STORAGE_SECRET), 403, "Access denied.");
  const db = env.DB;
  if (path === "/internal/claim" && method === "POST") {
    const {epoch} = await bodyJson(request, 4096);
    requireThat(EPOCH.test(epoch || ""), 400, "Invalid processor generation.");
    await db.prepare("UPDATE processor SET epoch=? WHERE id=1").bind(epoch).run();
    return json({epoch});
  }
  const epoch = request.headers.get("X-Processor-Epoch");
  await requireEpoch(db, epoch);
  if (path === "/internal/health" && method === "GET") {
    return json({ok:true, part_bytes: PART_BYTES, max_storage: MAX_STORAGE_BYTES});
  }
  if (path === "/internal/jobs" && method === "GET") {
    const {results} = await db.prepare("SELECT record FROM jobs ORDER BY id").all();
    return json({records: results.map(row => JSON.parse(row.record))});
  }
  if (path === "/internal/jobs" && method === "POST") {
    const {records, deleted} = await bodyJson(request);
    requireThat(Array.isArray(records) && Array.isArray(deleted) && records.length <= MAX_JOBS && deleted.length <= MAX_JOBS, 400, "Invalid ledger update.");
    let statements = [];
    for (const id of deleted) {
      requireThat(JOB.test(id), 400, "Invalid job ID.");
      statements.push(db.prepare(`DELETE FROM jobs WHERE id=? AND ${GUARD}`).bind(id, epoch));
    }
    const ids = new Set();
    for (const record of records) {
      const id = record?.job?.id;
      const value = JSON.stringify(record);
      requireThat(JOB.test(id) && !ids.has(id) && Number.isFinite(record.created_at) && value.length <= 16000, 400, "Invalid job record.");
      ids.add(id);
      statements.push(db.prepare(`INSERT INTO jobs (id, record) SELECT ?,? WHERE ${GUARD} ON CONFLICT(id) DO UPDATE SET record=excluded.record`).bind(id, value, epoch));
    }
    // A single processor submits serialized updates. Fail closed if its generation changed.
    requireThat(statements.length <= 200, 400, "Ledger update too large.");
    await guardedChanges(db, epoch, statements);
    return json({ok: true});
  }
  if (path === "/internal/files" && method === "POST") {
    const {key, size, metadata = {}} = await bodyJson(request, 20000);
    requireThat(KEY.test(key || "") && Number.isSafeInteger(size) && size > 0 && size <= MAX_FILE_BYTES && metadata && typeof metadata === "object" && !Array.isArray(metadata), 400, "Invalid file reservation.");
    const payload = JSON.stringify(metadata);
    requireThat(payload.length < 12000, 400, "File metadata is too large.");
    const existing = await file(db, key);
    if (!existing) {
      const result = await guardedChanges(db, epoch, [
        db.prepare(`INSERT INTO files (key,version,size,metadata,state,updated_at)
          SELECT ?,?,?,?,'uploading',? WHERE ${GUARD}
          AND (SELECT COALESCE(SUM(size),0) FROM files)+?<=?
          AND (SELECT COUNT(*) FROM files)<? ON CONFLICT(key) DO NOTHING`)
          .bind(key, crypto.randomUUID(), size, payload, now(), epoch, size, MAX_STORAGE_BYTES, MAX_FILES)
      ]);
      if (!result[0].meta.changes && !await file(db, key)) throw new Rejected(507, "Staging storage is full. Delete old videos or try later.");
    }
    const row = await file(db, key);
    requireThat(row && row.size === size && row.metadata === payload && row.state !== "deleting", 409, "File reservation does not match.");
    const [touched] = await guardedChanges(db, epoch, [
      db.prepare(`UPDATE files SET updated_at=? WHERE key=? AND version=? AND state!='deleting' AND ${GUARD}`).bind(now(), key, row.version, epoch)
    ]);
    requireThat(touched.meta.changes > 0, 409, "File reservation was replaced.");
    return json(await info(db, key));
  }
  const key = url.searchParams.get("key");
  if (path === "/internal/files" && method === "GET") return json(await info(db, key));
  if (path === "/internal/files" && method === "DELETE") {
    await deleteFile(env, epoch, key);
    return json({ok: true});
  }
  if (path === "/internal/part") {
    const row = await file(db, key);
    requireThat(row, 404, "File not found.");
    const index = Number(url.searchParams.get("index"));
    const size = Math.min(PART_BYTES, row.size - index * PART_BYTES);
    requireThat(url.searchParams.has("index") && Number.isSafeInteger(index) && index >= 0 && size > 0, 400, "Invalid part number.");
    const part = await db.prepare("SELECT sha,bytes,ready FROM parts WHERE key=? AND idx=?").bind(key, index).first();
    if (method === "GET") {
      requireThat(row.state === "ready" && part?.ready, 404, "Part not found.");
      const object = await env.MEDIA.get(objectKey(row, index, part.sha));
      requireThat(object && object.size === size, 503, "Stored part unavailable.");
      return new Response(object.body, {headers: {"Content-Type":"application/octet-stream", "Content-Length": String(size), "X-Part-SHA256": part.sha, "Cache-Control":"no-store"}});
    }
    if (method === "PUT") {
      const sha = url.searchParams.get("sha");
      requireThat(SHA.test(sha || "") && row.state !== "deleting", 400, "Invalid part.");
      if (part) {
        requireThat(part.sha === sha && part.bytes === size, 409, "Part differs from the saved upload.");
        if (part.ready) return json({ok: true, sha});
      }
      requireThat(row.state === "uploading", 409, "Upload is already complete.");
      const length = request.headers.get("content-length");
      if (length !== null) requireThat(Number(length) === size, 400, "Unexpected part length.");
      const bytes = await boundedBody(request, size);
      requireThat(bytes.byteLength === size, 400, "Unexpected part length.");
      requireThat(hex(await crypto.subtle.digest("SHA-256", bytes)) === sha, 400, "Part checksum mismatch.");
      // Reserve the checksum before storing bytes. A competing request cannot create
      // a second object for the same part; an interrupted reservation is resumable.
      await guardedChanges(db, epoch, [
        db.prepare(`INSERT INTO parts (key,idx,sha,bytes,ready)
          SELECT ?,?,?,?,0 WHERE ${GUARD} AND EXISTS (SELECT 1 FROM files WHERE key=? AND version=? AND state='uploading')
          ON CONFLICT(key,idx) DO NOTHING`).bind(key, index, sha, size, epoch, key, row.version),
      ]);
      const recorded = await db.prepare(`SELECT p.sha,p.bytes,p.ready FROM parts p JOIN files f ON p.key=f.key
        WHERE p.key=? AND p.idx=? AND f.version=? AND f.state!='deleting' AND ${GUARD}`).bind(key,index,row.version,epoch).first();
      requireThat(recorded?.sha === sha && recorded?.bytes === size, 409, "The part was not accepted.");
      if (recorded.ready) return json({ok:true,sha});
      const object = objectKey(row, index, sha);
      await env.MEDIA.put(object, bytes);
      try {
        const [marked] = await guardedChanges(db, epoch, [
          db.prepare(`UPDATE parts SET ready=1 WHERE key=? AND idx=? AND sha=? AND ${GUARD} AND EXISTS (SELECT 1 FROM files WHERE key=? AND version=? AND state='uploading')`)
            .bind(key, index, sha, epoch, key, row.version),
          db.prepare(`UPDATE files SET updated_at=? WHERE key=? AND version=? AND ${GUARD}`).bind(now(), key, row.version, epoch)
        ]);
        if (!marked.meta.changes) {
          // A concurrent identical retry can finish the part and complete this file
          // while this request writes the same bytes. It is still an acknowledged part.
          const saved = await db.prepare(`SELECT p.idx FROM parts p JOIN files f ON p.key=f.key
            WHERE p.key=? AND p.idx=? AND p.sha=? AND p.bytes=? AND p.ready=1
            AND f.version=? AND f.state!='deleting' AND ${GUARD}`).bind(key,index,sha,size,row.version,epoch).first();
          requireThat(saved, 409, "The upload was replaced or cancelled.");
        }
      } catch (error) {
        const current = await file(db,key);
        if (!current || current.version !== row.version || current.state === "deleting") await env.MEDIA.delete(object);
        throw error;
      }
      return json({ok: true, sha});
    }
  }
  if (path === "/internal/complete" && method === "POST") {
    const row = await file(db, key);
    requireThat(row && row.state !== 'deleting', 404, "File not found.");
    const result = await db.prepare("SELECT COUNT(*) AS n,COALESCE(SUM(bytes),0) AS bytes FROM parts WHERE key=? AND ready=1").bind(key).first();
    requireThat(result.n === Math.ceil(row.size/PART_BYTES) && result.bytes === row.size, 409, "Not all parts have been uploaded.");
    const [completed] = await guardedChanges(db, epoch, [
      db.prepare(`UPDATE files SET state='ready',updated_at=? WHERE key=? AND version=? AND state!='deleting' AND ${GUARD}`).bind(now(), key, row.version, epoch)
    ]);
    requireThat(completed.meta.changes > 0, 409, "File reservation was replaced.");
    return json(await info(db, key));
  }
  if (path === "/internal/collect" && method === "POST") {
    const {protected_keys} = await bodyJson(request, 100000);
    requireThat(Array.isArray(protected_keys) && protected_keys.every(key => KEY.test(key)) && protected_keys.length <= 500, 400, "Invalid retained file list.");
    const keep = new Set(protected_keys);
    const cutoff = now()-24*3600;
    const {results} = await db.prepare("SELECT key, version, state, updated_at FROM files ORDER BY updated_at").all();
    let removed = 0;
    for (const row of results) {
      if (removed >= 20) break;
      if (!keep.has(row.key) && (row.state === "deleting" || row.updated_at < cutoff)) {
        if (await deleteFile(env, epoch, row.key, {version: row.version, cutoff})) removed++;
      }
    }
    return json({removed});
  }
  return json({error:"Not found."}, 404);
}

export default {
  async fetch(request, env) {
    try { return await dispatch(request, env); }
    catch (error) {
      if (error instanceof Rejected) return json({error:error.message}, error.status);
      console.error("Storage request failed", error?.name || "Error");
      return json({error: "Private storage is temporarily unavailable."}, 503);
    }
  }
};
