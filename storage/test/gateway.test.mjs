import { test } from "node:test";
import assert from "node:assert/strict";
import { proxyApi } from "../preview-gateway.mjs";

const site = "https://preview.example", secret = "a".repeat(64);
const env = {PREVIEW_GATEWAY_SECRET: secret};
const id = "e".repeat(10), key = "b".repeat(32);
const part = "/api/chunked-uploads/" + key + "/mp4/0";

test("the private gateway forwards only approved routes and headers, not browser credentials", async () => {
  const r = await proxyApi(new Request(site + part, {method: "PUT", headers: {
    "X-Owner-Key": "c".repeat(64), "X-Part-SHA256": "d".repeat(64), "Content-Type": "application/octet-stream",
    Cookie: "session=secret", Authorization: "Bearer visitor", "OAI-Sites-Authorization": "Bearer token",
    "X-Preview-Gateway": "forged", "Origin": site,
  }, body: new Uint8Array([1,2,3])}), env, async (url, options) => {
    assert.equal(url.origin, "https://mediatranscode2-v3-staging.onrender.com");
    assert.equal(url.pathname, part);
    assert.equal(options.headers.get("x-preview-gateway"), secret);
    assert.equal(options.headers.get("origin"), site);
    assert.equal(options.headers.get("x-owner-key"), "c".repeat(64));
    for (const h of ["cookie", "authorization", "oai-sites-authorization"]) assert.equal(options.headers.get(h), null);
    assert.deepEqual([...options.body], [1,2,3]);
    assert.equal(options.redirect, "manual");
    return Response.json({ok:true}, {headers: {"Set-Cookie":"bad=1","X-Preview-Gateway":secret}});
  });
  assert.equal(r.status, 200);
  assert.equal(r.headers.get("set-cookie"), null);
  assert.equal(r.headers.get("x-preview-gateway"), null);
  assert.deepEqual(await r.json(), {ok:true});
});

test("gateway blocks forged origins, unknown routes, oversized bodies, and missing configuration", async () => {
  const never = () => assert.fail("unexpected upstream request");
  for (const [request, config, status] of [
    [new Request(site+"/api/jobs",{headers:{Origin:"https://evil.example"}}),env,403],
    [new Request(site+"/api/jobs",{headers:{"Sec-Fetch-Site":"same-site"}}),env,403],
    [new Request(site+"/api/upload",{method:"POST"}),env,404],
    [new Request(site+"/api/jobs"),{},503],
    [new Request(site+part,{method:"PUT",body:new Uint8Array(4*1024*1024+1)}),env,413],
  ]) assert.equal((await proxyApi(request,config,never)).status,status);
});
test("media byte ranges stream without redirects or cross-origin credentials", async () => {
  const r = await proxyApi(new Request(site+"/api/download/"+id+"?token=123",{headers:{Range:"bytes=0-3"}}),env,
    async (url,options) => {
      assert.equal(url.search,"?token=123");
      assert.equal(options.headers.get("range"),"bytes=0-3");
      return new Response("abcd",{status:206,headers:{"content-type":"video/mp4","content-range":"bytes 0-3/9","content-length":"4"}});
    });
  assert.equal(r.status,206);
  assert.equal(r.headers.get("content-range"),"bytes 0-3/9");
  assert.equal(await r.text(),"abcd");
  const redirect=await proxyApi(new Request(site+"/api/jobs"),env,async()=>Response.redirect("https://example.com"));
  assert.equal(redirect.status,502);
});

test("provider throttles are retryable availability errors but application limits are preserved", async () => {
  const request = new Request(site+"/api/jobs");
  const provider = await proxyApi(request, env, async () =>
    new Response("provider busy", {status:429,headers:{"Retry-After":"15"}}));
  assert.equal(provider.status,503);
  assert.equal(provider.headers.get("retry-after"),"15");
  assert.match((await provider.json()).error,/starting up or busy/);
  const limited = await proxyApi(request, env, async () =>
    Response.json({error:"Queue full"}, {status:429}));
  assert.equal(limited.status,429);
  assert.deepEqual(await limited.json(),{error:"Queue full"});
});
