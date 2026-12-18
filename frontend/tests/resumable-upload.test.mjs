import { test } from "node:test";
import assert from "node:assert/strict";
import { startResumableUpload } from "../js/generated/resumable-upload.js";

const originalFetch = globalThis.fetch;
const json = (value, status = 200) => Response.json(value, {status});
function memoryStorage() {
  const data = new Map();
  return {data, getItem: key => data.get(key) ?? null, setItem: (k,v) => data.set(k,v), removeItem: key => data.delete(key)};
}
function sampleForm() {
  const form = new FormData();
  form.append("video", new File(["abcdefghij"], "sample.mp4", {lastModified: 123}));
  form.append("preset", "480p");
  return form;
}

test("resumes verified saved parts after an interrupted upload, and completes once", async t => {
  const storage = memoryStorage(), saved = new Map(), sent = [], progress = [];
  let fail = true, path, finalCalls = 0;
  t.after(() => {globalThis.fetch = originalFetch;});
  globalThis.fetch = async (url, options) => {
    const route = new URL(url).pathname;
    if (options.method === "POST" && !route.endsWith("/finish")) {
      if (path) assert.equal(route, path);
      path = route;
      return json({part_bytes: 4, parts: [...saved].map(([idx,sha])=>({idx,sha,bytes: idx===2 ? 2:4})), ready:false});
    }
    if (options.method === "PUT") {
      const idx = Number(route.split("/").at(-1));
      sent.push(idx);
      if (idx === 1 && fail) return json({error:"temporarily unavailable"},503);
      saved.set(idx, options.headers["X-Part-SHA256"]);
      return json({ok:true});
    }
    if (route.endsWith("/finish")) {
      finalCalls++;
      return json({id:"job", jobs:[{id:"job"}]});
    }
    throw new Error("Unexpected request.");
  };
  const start = () => startResumableUpload("https://example.test", sampleForm(),"a".repeat(64), (n)=>progress.push(n),storage);
  await assert.rejects(start().result, /temporarily unavailable/);
  assert.equal(storage.data.size,1);
  assert.deepEqual(sent,[0,1,1]);
  fail=false;
  sent.length=0;
  assert.equal((await start().result).id,"job");
  assert.deepEqual(sent,[1,2]);
  assert.equal(finalCalls,1);
  assert.equal(storage.data.size,0);
  assert.equal(progress.at(-1),10);
});

test("a conflicting saved part never proceeds to admission", async t => {
  const storage=memoryStorage();
  let deleted=false;
  t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async (url, options)=>{
    if(options.method==="POST") return json({part_bytes:4,parts:[{idx:0,sha:"0".repeat(64),bytes:4}],ready:false});
    if(options.method==="DELETE"){deleted=true;return json({ok:true});}
    throw new Error("Unexpected upload.");
  };
  await assert.rejects(startResumableUpload("https://example.test",sampleForm(),"a".repeat(64),()=>{},storage).result,/differs from the saved upload/);
  assert.equal(deleted,true);
  assert.equal(storage.data.size,0);
});

test("a cancelled reservation clears its obsolete browser resume ID", async t => {
  const storage = memoryStorage();
  t.after(() => { globalThis.fetch = originalFetch; });
  let previous;
  globalThis.fetch = async (url, options) => {
    if (!previous) {
      previous = url;
      return json({error:"Upload cancelled. Start a new upload."},409);
    }
    if (options.method === "POST" && !url.endsWith("/finish")) {
      assert.notEqual(previous,url);
      return json({admitted:true,jobs:[{id:"new"}]});
    }
    throw new Error("unexpected request");
  };
  const start = () => startResumableUpload("https://example.test",sampleForm(),"a".repeat(64),()=>{},storage);
  await assert.rejects(start().result,/Upload cancelled/);
  assert.equal(storage.data.size,0);
  assert.deepEqual(await start().result,{jobs:[{id:"new"}]});
});
