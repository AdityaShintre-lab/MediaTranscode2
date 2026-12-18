import { Miniflare, convertV4MiniflareOptions, Log, LogLevel } from "miniflare";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { readFile } from "node:fs/promises";

const directory = fileURLToPath(new URL("../../frontend/dist/", import.meta.url));
const mf = new Miniflare(convertV4MiniflareOptions({
  name:"preview", modules:true, modulesRoot:fileURLToPath(new URL("..",import.meta.url)), scriptPath:fileURLToPath(new URL("../preview-gateway.mjs",import.meta.url)),
  compatibilityDate:"2026-12-01",host:"127.0.0.1",log:new Log(LogLevel.ERROR),
  assets:{directory,binding:"ASSETS",routerConfig:{has_user_worker:true},run_worker_first:["/api/*"]},
}));
try {
  for (const [route,filename] of [["/","index.html"],["/assets/config.js","assets/config.js"],["/assets/style.css","assets/style.css"]]) {
    const r=await mf.dispatchFetch("http://preview.test"+route);
    assert.equal(r.status,200,route);
    assert.deepEqual(Buffer.from(await r.arrayBuffer()),await readFile(directory+"/"+filename),route);
  }
  const config=await readFile(directory+"/assets/config.js","utf8");
  assert.ok(config.includes('MEDIATRANSCODE_BROWSER_ONLY = false'));
  assert.ok(config.includes('MEDIATRANSCODE_RESUMABLE = true'));
  assert.ok(config.includes('MEDIATRANSCODE_API_BASE = ""'));
  const r=await mf.dispatchFetch("http://preview.test/api/jobs");
  assert.equal(r.status,503,await r.clone().text());
  assert.equal((await r.json()).error,"Preview gateway unavailable.");
  console.log("Same-origin Worker asset packaging and fail-closed API routing verified.");
} finally { await mf.dispose(); }
