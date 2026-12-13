// Where the Flask backend lives. Loaded as a plain script before the app scripts (see index.html).
//
//  - "" (empty) means same origin: the page and /api/... come from one server. This is how local
//    development works: run `python backend/app.py` and open http://127.0.0.1:8000.
//  - On Vercel the page and the backend are different sites, so set PRODUCTION_API_BASE to your
//    Render service URL below, e.g. "https://mediatranscode2-api.onrender.com" (no trailing slash).
(function () {
    var PRODUCTION_API_BASE = "https://mediatranscode2-api.onrender.com";



  var host = location.hostname;
  var isLocal = host === "localhost" || host === "127.0.0.1" || host === "[::1]";
  window.MEDIATRANSCODE_API_BASE = isLocal ? "" : PRODUCTION_API_BASE;

  var production = host === "mediatranscode.vercel.app" || host === "mediatranscode2.vercel.app";
  var internal = new URLSearchParams(location.search).get("internal") === "1";
  try {
    if (internal) localStorage.setItem("mediatranscode-analytics-opt-out", "1");
    internal = internal || localStorage.getItem("mediatranscode-analytics-opt-out") === "1";
  } catch {
    // Keep honoring the URL for this visit when browser storage is blocked.
  }
  window.MEDIATRANSCODE_ANALYTICS_ALLOWED = production && !internal && !navigator.webdriver;
  // Set this to the project's GoatCounter site code to enable usage events.
  window.MEDIATRANSCODE_GOATCOUNTER_SITE = "";
})();
