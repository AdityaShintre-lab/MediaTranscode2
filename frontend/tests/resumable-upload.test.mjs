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
  assert.equal(sent.filter(i=>i===1).length,2);
  assert.equal(saved.get(1),undefined);
  const missing=[0,1,2].filter(i=>!saved.has(i));
  fail=false;
  sent.length=0;
  assert.equal((await start().result).id,"job");
  assert.deepEqual(sent.sort(),missing);
  assert.equal(finalCalls,1);
  assert.equal(storage.data.size,0);
  assert.equal(progress.at(-1),10);
});

test("two bounded lanes acknowledge out-of-order parts monotonically before finishing", async t => {
  const storage=memoryStorage(), progress=[], finished=[];
  let active=0, peak=0, finishedCount=0;
  t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async (url,options)=>{
    if(options.method==="POST" && !url.endsWith("/finish")) return json({part_bytes:4,parts:[],ready:false});
    if(options.method==="PUT"){
      const index=Number(url.split("/").at(-1));
      active++;peak=Math.max(peak,active);
      await new Promise(r=>setTimeout(r,index===0?45:5));
      active--;finished.push(index);
      return json({ok:true});
    }
    if(url.endsWith("/finish")){
      assert.equal(active,0);assert.equal(finished.length,3);finishedCount++;
      return json({id:"job"});
    }
    throw new Error("unexpected request");
  };
  assert.equal((await startResumableUpload("https://example.test",sampleForm(),"a".repeat(64),
    (n,total)=>{assert.equal(total,10);progress.push(n);},storage).result).id,"job");
  assert.equal(peak,2);
  assert.equal(finished[0],1);
  assert.ok(progress.every((n,i)=>i===0||n>=progress[i-1]));
  assert.equal(progress.at(-1),10);assert.equal(finishedCount,1);
});

test("parallel conflict waits for outstanding writes before cancelling; never admits", async t => {
  const storage=memoryStorage();
  let active=0,cancelled=false;
  t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async(url,options)=>{
    if(options.method==="POST"&&!url.endsWith("/finish"))return json({part_bytes:4,parts:[],ready:false});
    if(options.method==="PUT"){
      const index=Number(url.split("/").at(-1));
      active++;
      await new Promise(r=>setTimeout(r,index===0?40:5));
      active--;
      return index===1?json({error:"mismatch"},409):json({ok:true});
    }
    if(options.method==="DELETE"){assert.equal(active,0);cancelled=true;return json({ok:true});}
    throw new Error("finish must not happen");
  };
  await assert.rejects(startResumableUpload("https://example.test",sampleForm(),"a".repeat(64),()=>{},storage).result,/differs from the saved upload/);
  assert.equal(cancelled,true);assert.equal(storage.data.size,0);
});

test("cancellation stops both transfer lanes without admitting a group", async t => {
  const storage=memoryStorage();
  let active=0, deleted=0, task;
  t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async (url,options)=>{
    if(options.method==="POST"&&!url.endsWith("/finish"))return json({part_bytes:4,parts:[],ready:false});
    if(options.method==="PUT"){
      active++;
      if(active===2) setTimeout(()=>task.abort(),0);
      await new Promise((resolve,reject)=>options.signal.addEventListener("abort",()=>reject(new DOMException("Aborted","AbortError")),{once:true}));
      return json({ok:true});
    }
    if(options.method==="DELETE"){deleted++;return json({ok:true});}
    throw new Error("finish must not happen");
  };
  task=startResumableUpload("https://example.test",sampleForm(),"a".repeat(64),()=>{},storage);
  await assert.rejects(task.result,/Upload cancelled/);
  assert.equal(active,2);assert.equal(deleted,1);assert.equal(storage.data.size,0);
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

test("provider retry-after beyond the automatic retry budget preserves the upload", async t => {
  const storage=memoryStorage();
  let attempts=0;
  t.after(()=>{globalThis.fetch=originalFetch;});
  globalThis.fetch=async ()=>{
    attempts++;
    return new Response("provider busy",{status:429,headers:{"Retry-After":"120"}});
  };
  await assert.rejects(startResumableUpload("https://example.test",sampleForm(),"a".repeat(64),()=>{},storage).result,
    {status:429,retryable:true,retryAfterMs:120000});
  assert.equal(attempts,1);
  assert.equal(storage.data.size,1);
});
