// Same-origin gateway for the owner-private preview. Site dispatch authenticates
// visitors and service callers before this worker; the Render secret never reaches a browser.
const CHUNK_BYTES = 4 * 1024 * 1024;
const UPSTREAM = "https://mediatranscode2-v3-staging.onrender.com";
const ROUTES = [
  [/^\/api\/health$/, ["GET", "HEAD"]],
  [/^\/api\/jobs$/, ["GET"]],
  [/^\/api\/jobs\/[a-f0-9]{10}$/, ["DELETE"]],
  [/^\/api\/jobs\/[a-f0-9]{10}\/(?:cancel|retry|media-token)$/, ["POST"]],
  [/^\/api\/(?:preview|download)\/[a-f0-9]{10}$/, ["GET", "HEAD"]],
  [/^\/api\/chunked-uploads\/[a-f0-9]{32}\/(?:mp4|mov|mkv)$/, ["POST", "DELETE"]],
  [/^\/api\/chunked-uploads\/[a-f0-9]{32}\/(?:mp4|mov|mkv)\/finish$/, ["POST"]],
  [/^\/api\/chunked-uploads\/[a-f0-9]{32}\/(?:mp4|mov|mkv)\/[0-9]{1,3}$/, ["PUT"]],
];
const REQUEST_HEADERS = ["content-type", "x-owner-key", "x-part-sha256", "range", "if-range", "if-none-match", "if-modified-since"];
const RESPONSE_HEADERS = ["content-type", "content-length", "content-range", "content-disposition", "accept-ranges", "etag", "last-modified", "retry-after"];
const error = (status, message, retryAfter) => Response.json({error: message}, {status, headers: {
  "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", ...(retryAfter ? {"Retry-After": retryAfter} : {}),
}});

async function boundedBody(request, max) {
  const length = request.headers.get("content-length");
  if (length !== null && (!/^\d+$/.test(length) || Number(length) > max)) return null;
  if (!request.body) return new Uint8Array();
  const reader = request.body.getReader();
  const chunks = [];
  let bytes = 0;
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > max) { await reader.cancel(); return null; }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const result = new Uint8Array(bytes);
  let offset = 0;
  for (const chunk of chunks) { result.set(chunk, offset); offset += chunk.byteLength; }
  return result;
}

export async function proxyApi(request, env, fetcher = fetch) {
  const url = new URL(request.url);
  const method = request.method;
  if (!ROUTES.some(([route, methods]) => route.test(url.pathname) && methods.includes(method))) return error(404, "Endpoint not found.");
  if ((request.headers.has("origin") && request.headers.get("origin") !== url.origin) ||
      ["cross-site", "same-site"].includes(request.headers.get("sec-fetch-site"))) return error(403, "Use the private preview.");
  if (typeof env.PREVIEW_GATEWAY_SECRET !== "string" || !/^[a-f0-9]{64}$/.test(env.PREVIEW_GATEWAY_SECRET)) return error(503, "Preview gateway unavailable.");
  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  headers.set("X-Preview-Gateway", env.PREVIEW_GATEWAY_SECRET);
  headers.set("Origin", url.origin);
  let body;
  if (method === "POST" || method === "PUT") {
    body = await boundedBody(request, method === "PUT" ? CHUNK_BYTES : 16384);
    if (!body) return error(413, "Request is too large.");
  }
  // Never forward cookies, service authorization, user identity or arbitrary origin URLs.
  const target = new URL(url.pathname + url.search, UPSTREAM);
  let upstream;
  try {
    upstream = await fetcher(target, {method, headers, body, redirect: "manual", signal: request.signal});
  } catch {
    return error(503, "The conversion server is unavailable. Please try again.");
  }
  if (upstream.status >= 300 && upstream.status < 400 && upstream.status !== 304) return error(502, "Unexpected response from conversion server.");
  if ([429, 502, 503, 504].includes(upstream.status) && !(upstream.headers.get("content-type") || "").includes("application/json"))
    // Translate provider throttling to availability failure, but preserve real API JSON 429 responses.
    return error(upstream.status === 429 ? 503 : upstream.status,
      "The conversion server is starting up or busy. Please try again.", upstream.headers.get("retry-after"));
  const responseHeaders = new Headers({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"});
  for (const name of RESPONSE_HEADERS) {
    const value = upstream.headers.get(name);
    if (value !== null) responseHeaders.set(name, value);
  }
  return new Response(upstream.body, {status: upstream.status, headers: responseHeaders});
}

export default {
  async fetch(request, env) {
    const {pathname} = new URL(request.url);
    if (pathname.startsWith("/api/")) return proxyApi(request, env);
    if (env.ASSETS) return env.ASSETS.fetch(request);
    return error(503, "Preview assets unavailable.");
  },
};
