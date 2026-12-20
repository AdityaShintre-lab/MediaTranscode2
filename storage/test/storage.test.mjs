import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { startStorage, secret } from "./fixtures.mjs";

const key = "src_" + "a".repeat(64), epoch1 = "1".repeat(32), epoch2 = "2".repeat(32);
const digest = bytes => createHash("sha256").update(bytes).digest("hex");

test("private D1 ledger, checksummed R2 parts, quota, cleanup and processor fencing", async t => {
  const mf = await startStorage();
  t.after(() => mf.dispose());
  let epoch = epoch1;
  async function request(path, method = "GET", body, code = 200, authorized = true) {
    const headers = authorized ? {"X-Storage-Secret": secret, "X-Processor-Epoch": epoch} : {};
    if (body && !Buffer.isBuffer(body)) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }
    const response = await mf.dispatchFetch("http://storage.test/internal" + path, {method, headers, body});
    assert.equal(response.status, code, await response.clone().text().catch(() => ""));
    return response;
  }
  await request("/health", "GET", undefined, 403, false);
  await request("/health", "GET", undefined, 409);
  await request("/claim", "POST", {epoch});
  const record = {job:{id:"a".repeat(10),status:"Queued"},created_at:1,retry:null};
  await request("/jobs", "POST", {records:[record],deleted:[]});
  assert.deepEqual((await (await request("/jobs")).json()).records, [record]);
  const partBytes = 4 * 1024 * 1024;
  const large = Buffer.alloc(partBytes, 23);
  const tail = Buffer.from("end of file");
  const first = await (await request("/files","POST",{key,size:large.length+tail.length,metadata:{kind:"synthetic"}})).json();
  assert.equal(first.part_bytes, partBytes);
  await request("/complete?key="+key,"POST",undefined,409);
  await request(`/part?key=${key}&index=0&sha=${"0".repeat(64)}`,"PUT",large,400);
  await request(`/part?key=${key}&index=0&sha=${digest(large)}`,"PUT",large);
  await request(`/part?key=${key}&index=0&sha=${digest(large)}`,"PUT",large);
  await request(`/part?key=${key}&index=0&sha=${"f".repeat(64)}`,"PUT",large,409);
  assert.equal((await (await request("/files?key="+key)).json()).parts.length,1);
  epoch = epoch2;
  await request("/claim","POST",{epoch});
  epoch=epoch1;
  await request("/jobs","POST",{records:[],deleted:[record.job.id]},409);
  await request("/files?key="+key,"DELETE",undefined,409);
  epoch=epoch2;
  assert.deepEqual((await (await request("/jobs")).json()).records,[record]);
  await request(`/part?key=${key}&index=1&sha=${digest(tail)}`,"PUT",tail);
  assert.equal((await (await request("/complete?key="+key,"POST")).json()).ready,true);
  const got = await request("/part?key="+key+"&index=0");
  assert.equal(digest(Buffer.from(await got.arrayBuffer())),digest(large));
  const last = await request("/part?key="+key+"&index=1");
  assert.deepEqual(Buffer.from(await last.arrayBuffer()),tail);
  const bigKey = "out_"+"b".repeat(64), tooMuch = "out_"+"c".repeat(64);
  await request("/files","POST",{key:bigKey,size:1024**3});
  await request("/files","POST",{key:tooMuch,size:1024**3},507);
  await request("/files?key="+bigKey,"DELETE");
  await request("/files?key="+key,"DELETE");
  await request("/files?key="+key,"GET",undefined,404);
  await request("/jobs","POST",{records:[],deleted:[record.job.id]});
  assert.deepEqual((await (await request("/jobs")).json()).records,[]);
});

test("a resumed reservation refreshes its cleanup lease", async t => {
  const mf = await startStorage();
  t.after(() => mf.dispose());
  const db = await mf.getD1Database("DB");
  const headers = {"X-Storage-Secret":secret,"X-Processor-Epoch":epoch1,"Content-Type":"application/json"};
  async function call(path, method, data) {
    const res = await mf.dispatchFetch("http://storage.test/internal"+path,{method,headers,body:data ? JSON.stringify(data):undefined});
    assert.equal(res.status,200);
    return await res.json();
  }
  await call("/claim","POST",{epoch:epoch1});
  const stale="src_"+"9".repeat(64);
  await call("/files","POST",{key,size:10});
  await call("/files","POST",{key:stale,size:10});
  await db.prepare("UPDATE files SET updated_at=0").run();
  await call("/files","POST",{key,size:10});
  const result = await call("/collect","POST",{protected_keys:[]});
  assert.equal(result.removed,1);
  assert.ok(await db.prepare("SELECT key FROM files WHERE key=?").bind(key).first());
  assert.equal(await db.prepare("SELECT key FROM files WHERE key=?").bind(stale).first(),null);
});

test("late concurrent deletion cannot erase a replacement file's part records", async t => {
  const mf = await startStorage();
  t.after(() => mf.dispose());
  const db = await mf.getD1Database("DB");
  const media = await mf.getR2Bucket("MEDIA");
  const {default:worker} = await import("../worker.mjs");
  const base = {DB:db,MEDIA:media,STORAGE_SECRET:secret};
  const headers = {"X-Storage-Secret":secret,"X-Processor-Epoch":epoch1};
  async function call(path,method,body,env=base) {
    const request = new Request("http://storage.test/internal"+path,{method,headers,body});
    const result = await worker.fetch(request,env);
    assert.equal(result.status,200,await result.clone().text());
    return result;
  }
  await call("/claim","POST",JSON.stringify({epoch:epoch1}));
  await call("/files","POST",JSON.stringify({key,size:3}));
  let resume, paused;
  const pause = new Promise(resolve => {resume=resolve;});
  const ready = new Promise(resolve => {paused=resolve;});
  const delayed = { ...base, MEDIA: {async list(options) {paused(); await pause; return media.list(options);}, delete: (...args)=>media.delete(...args)} };
  const oldDelete=call("/files?key="+key,"DELETE",undefined,delayed);
  await ready;
  await call("/files?key="+key,"DELETE");
  await call("/files","POST",JSON.stringify({key,size:3}));
  const data=Buffer.from("new");
  await call("/part?key="+key+"&index=0&sha="+digest(data),"PUT",data);
  await call("/complete?key="+key,"POST");
  resume();
  await oldDelete;
  const got=await call("/part?key="+key+"&index=0","GET");
  assert.equal(await got.text(),"new");
});

test("an identical late part write remains successful after another request completes the upload", async t => {
  const mf = await startStorage();
  t.after(() => mf.dispose());
  const db = await mf.getD1Database("DB");
  const media = await mf.getR2Bucket("MEDIA");
  const {default:worker} = await import("../worker.mjs");
  const base = {DB:db,MEDIA:media,STORAGE_SECRET:secret};
  const headers = {"X-Storage-Secret":secret,"X-Processor-Epoch":epoch1};
  async function call(path,method,body,env=base,status=200) {
    const result = await worker.fetch(new Request("http://storage.test/internal"+path,{method,headers,body}),env);
    assert.equal(result.status,status,await result.clone().text());
    return result;
  }
  await call("/claim","POST",JSON.stringify({epoch:epoch1}));
  await call("/files","POST","null",base,400);
  await call("/files","POST",JSON.stringify({key,size:3}));
  await call("/files","POST",JSON.stringify({key,size:3,metadata:"x".repeat(21000)}),base,413);
  let resume, paused;
  const pause = new Promise(resolve => {resume=resolve;});
  const ready = new Promise(resolve => {paused=resolve;});
  const delayed = {...base,MEDIA:{async put(...args) {paused(); await pause; return media.put(...args);},delete:(...args)=>media.delete(...args)}};
  const data=Buffer.from("new"), route="/part?key="+key+"&index=0&sha="+digest(data);
  await call(route,"PUT",Buffer.from("oversized"),base,413);
  const first=call(route,"PUT",data,delayed);
  try {
    await ready;
    await call(route,"PUT",data);
    await call("/complete?key="+key,"POST");
  } finally { resume(); }
  await first;
  assert.equal(await (await call("/part?key="+key+"&index=0","GET")).text(),"new");
});
