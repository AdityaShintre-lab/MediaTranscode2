export function trackUsage(event) {
  if (!window.MEDIATRANSCODE_ANALYTICS_ALLOWED) return;

  const site = window.MEDIATRANSCODE_GOATCOUNTER_SITE;
  if (!site || !/^[a-z0-9-]+$/.test(site)) return;

  const endpoint = new URL(`https://${site}.goatcounter.com/count`);
  endpoint.search = new URLSearchParams({p: event, e: "true", rnd: crypto.randomUUID()});
  // Analytics is best effort and must never block conversion or download.
  void fetch(endpoint, {
    mode: "no-cors",
    credentials: "omit",
    keepalive: true,
    referrerPolicy: "no-referrer",
  }).catch(() => {});
}
