# Deploying MediaTranscode2 (Vercel frontend + Render backend)

```
 Browser ──► Vercel (frontend/: HTML, CSS, JS)          static files only
    │
    └──────► Render (Dockerfile: Flask + FFmpeg)        /api/upload  /api/jobs  /api/download/<id>
```

Vercel static hosting cannot run Flask or FFmpeg. The frontend lives on Vercel; the Python backend
and FFmpeg run on Render as a Docker web service. The two are different websites, so the browser
needs two things this repository now provides: the frontend must know the backend's address
(`frontend/config.js`) and the backend must allow the frontend's address (`CORS_ORIGINS`).

## What to know about Render before you start

| Topic | What it means for this app |
| --- | --- |
| **Temporary disk** | A Render web service's disk is wiped on every deploy, restart and spin-down. Uploads and converted files are scratch data, and a finished download can disappear. A persistent disk exists only on paid services. |
| **Free instances sleep** | A free web service spins down after 15 minutes without traffic and takes about a minute to wake. The first request after a quiet period can be slow or fail; the frontend shows a "starting up" message and keeps polling. |
| **Restarts kill running work** | A deploy or restart stops any conversion in progress and empties the in-memory job list. The frontend marks such jobs as failed so they don't spin forever. |
| **FFmpeg** | Not installed by default on Render's Python runtime, which is why this project deploys with a `Dockerfile` that installs it. |
| **CPU and memory** | Transcoding is heavy. Small and free instances are slow and can run out of memory on large 1080p files. Watch the service's Metrics tab and move to a bigger plan if conversions fail or crawl. |
| **Large uploads** | The upload limit is 750 MB. While receiving a large file, the server may need about twice the input size in scratch space for the multipart buffer and saved copy, plus space for queued uploads and converted outputs. |
| **One worker** | Job progress lives in the memory of one process. The Dockerfile therefore runs a single gunicorn worker with 8 threads. Do not raise `--workers` or scale to several instances without moving job state to a database or queue. |

### Production health monitoring

The GitHub Actions **Production health** workflow checks the public Vercel upload page
and the Render `/api/health` endpoint hourly (and on manual dispatch). It is separate
from **Draft code checks**, which tests the repository itself. GitHub scheduled runs
can be delayed, so the monitor is not an uptime guarantee or a keep-alive mechanism.

Render Free can return HTTP 502 (`no-deploy`) or 429
(`hibernate-rate-limited`) before requests reach the app. The monitor retries transient
responses with backoff, respects `Retry-After`, and gives the API up to 210 seconds to
recover. A successful check still requires a working upload form and healthy FFmpeg
and FFprobe JSON. A persistent outage or invalid health response fails the workflow
and opens or retains an incident issue; the next healthy run closes it.

If repeated runs still fail, inspect the HTTP status, routing header and request ID
printed by the monitor, then check the Render service's Events, Deploys, and Logs.
A live deployment can still be asleep or rate-limited on the Free plan. Do not
repeatedly redeploy a healthy commit to wake it. Always-on production availability
requires suitable hosting; this monitor cannot remove the Free plan's limitations.

## 1. Deploy the backend on Render

1. Push this repository to GitHub (it must contain `Dockerfile` and `render.yaml` at the root).
2. In Render: **New → Blueprint**, select the repository, and approve `render.yaml`.
3. When asked for `CORS_ORIGINS`, enter your Vercel address, for example `https://mediatranscode2.vercel.app`.
   (You can type a placeholder now and fix it in step 3.)
4. Wait for the first build (it installs FFmpeg, so allow a few minutes).
5. Copy the service URL from the Render dashboard, e.g. `https://mediatranscode2-api.onrender.com`.
6. Check it: open `https://<your-service>.onrender.com/api/health`. You should see JSON with
   `"status": "ok"`, `"ffmpeg": true` and `"ffprobe": true`.

The region in `render.yaml` is `singapore`; Render does not allow changing a service's region later,
so edit it before creating the service if you want a different one.

Manual alternative to the Blueprint: **New → Web Service**, connect the repo, choose **Docker** as the
language, set **Health Check Path** to `/api/health`, and add the environment variables below.

### Render environment variables

| Variable | Value | Required | Purpose |
| --- | --- | --- | --- |
| `CORS_ORIGINS` | `https://your-project.vercel.app` | **Yes** | Websites allowed to call the API. Comma-separate several, e.g. a custom domain too. Scheme and host only, no path. |
| `SERVE_FRONTEND` | `0` | Set by `render.yaml` | API only; the frontend is on Vercel. |
| `MAX_CONCURRENT_JOBS` | `1` | Set by `render.yaml` | How many FFmpeg conversions run at once. Others wait as "Queued". |
| `COMPRESSION_MEMORY_PROFILE` | `1` | Low-memory source-resolution compression up to 1920×1080 (either orientation). Set `0` only after testing a higher-memory instance. |
| `CONVERSION_MEMORY_PROFILE` | `1` | Limit FFmpeg conversion threads and encoder buffering. Accepts inputs up to 4K in either orientation. Set `0` only after testing a higher-memory instance. |
| `MAX_ACTIVE_JOBS` | `20` | Default | Maximum queued + processing jobs across all visitors. |
| `MAX_VIDEO_DURATION_SECONDS` | `3600` | Default | Maximum accepted video duration (one hour). |
| `TRUST_PROXY` | `1` | Set by `render.yaml` | Trust one reverse-proxy hop so per-IP upload limits use the client IP on Render. |
| `CLEANUP_AFTER_HOURS` | `6` | Set by `render.yaml` | Deletes finished files and jobs after this many hours. Source uploads are deleted once their last processing attempt and any short retry window finish. `0` disables expiry cleanup. |
| `DATA_DIR` | e.g. `/data` | Optional | Only if you attach a persistent disk; set it to the disk's mount path. |
| `PORT` | (leave alone) | Provided by Render | The Docker command binds to it automatically. |

Vercel needs **no** environment variables.

## 2. Point the frontend at the backend

Open `frontend/config.js` and put your Render URL into `PRODUCTION_API_BASE`:

```js
var PRODUCTION_API_BASE = "https://mediatranscode2-api.onrender.com";
```

No trailing slash. This value is used on every address except `localhost` and `127.0.0.1`, which keep
using the local server. Commit and push.

## 3. Deploy the frontend on Vercel

1. Import the repository in Vercel.
2. Under **Settings → General → Root Directory**, choose `frontend` (that is where `vercel.json` lives).
3. Framework preset **Other**, no build command, no output directory.
4. Every push to the connected branch redeploys. After step 2's push, Vercel picks up the new `config.js`.
5. Make sure the exact address people open (including any custom domain) is listed in Render's `CORS_ORIGINS`.

### Vercel preview deployments

Each preview gets its own address, which `CORS_ORIGINS` would otherwise block. You can allow them with a
wildcard that matches one hostname label, e.g. `https://mediatranscode2-*.vercel.app`. Use your own project
prefix; allowing all of `*.vercel.app` would let anyone's Vercel site call your backend. A bare `*` allows
every website and is not recommended.

## 4. Session privacy and storage limits

Each browser creates a random owner key and sends it with upload, list, download, cancel and delete requests.
The server stores only a SHA-256 hash of that key in the in-memory job record. A different browser session
cannot list or operate on that job. Clearing browser site data or using a different browser profile means
the original session key is lost, so its jobs cannot be recovered by that browser.

This is session-level isolation, not a full user-account system. There is no email login, password reset,
cross-device history, permanent database, or durable cloud object storage in this draft. Render restarts,
deploys and free-instance spin-down can remove active jobs and files. Do not promise permanent storage.

## 5. Check that it works

1. Open your Vercel site, go to **Upload Clip**, choose a small MP4, pick a preset and press **Start conversion**.
2. On a sleeping free instance the first attempt may show "starting up". Wait a minute and retry.
3. Open DevTools → Network: the requests should go to your `onrender.com` address and return JSON.

## 6. Troubleshooting

| What you see | Cause and fix |
| --- | --- |
| `Unexpected token 'T', "The page c"... is not valid JSON` | The old behaviour: the frontend called `/api/...` on Vercel. Make sure the new `script.js` and `config.js` are deployed. |
| "No backend URL is set in frontend/config.js" | `PRODUCTION_API_BASE` is still empty. Set it and redeploy the frontend. |
| "Check the backend URL in frontend/config.js" | The URL is wrong, or points at something that is not this backend. Open `<url>/api/health` in the browser. |
| "Could not reach the conversion server" | The service is asleep or down, or the browser blocked the request. In DevTools → Console, a message about CORS means the Vercel address is missing from `CORS_ORIGINS` (no trailing path; `http` vs `https` and `www.` matter). |
| "The conversion server is starting up or busy (HTTP 502/503/504)" | Render is waking or restarting the service. Wait and retry. |
| Job fails with "FFmpeg could not convert this video." | Check the Render logs: the last FFmpeg error lines are printed there. |
| Job fails with "The server restarted and lost this job" | The instance restarted or redeployed during conversion. Upload again. |
| "This converted video is no longer on the server" | The file was cleaned up or the instance restarted. Convert again and download promptly. |

## Local development (unchanged)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python backend/app.py
```

Open http://127.0.0.1:8000. Flask serves the frontend and the API from one address, so `config.js`
leaves the API address empty and no CORS is involved. `gunicorn` in `requirements.txt` is skipped on
Windows automatically.

## Optional Google sign-in

The public workspace works without an account. Google sign-in only identifies the visitor in
Profile. The upload queue and downloads are still owned by the browser tab.

1. In Google Auth Platform, create or reuse a Web application OAuth client and authorize
   `https://mediatranscode.vercel.app` under JavaScript origins. Configure the consent screen
   for the intended audience. The app only needs basic Google identity.
2. In the Render service environment, set `GOOGLE_SIGN_IN_CLIENT_ID` to the public Web client ID
   and `AUTH_SESSION_SECRET` to a random value of at least 32 characters. Store the secret only
   in Render. The Google OAuth client secret is not used.
3. Deploy the backend and frontend. Vercel proxies only `/api/auth/*` to Render so the
   profile session cookie is scoped to the website. `AUTH_ORIGIN` defaults to the public
   Vercel origin and can be set to an exact HTTPS origin for a different deployment.
4. Verify that a guest can convert without signing in, that Google sign-in displays a name
   in Profile, and that signing out leaves the current tab's guest jobs accessible.

When either required environment value is missing, Profile stays in guest mode.

## Browser conversion

Single-resolution conversion and target-size compression can run in a WebCodecs worker
for supported files up to 100 MB and 10 minutes. Automatic H.264 falls back to the server.
AV1 is an experimental browser-only MP4 export and needs browser playback and encoding
support. Browser output is held in the tab and should be downloaded before reloading.

The lazy-loaded browser bundle uses unmodified Mediabunny 1.66.7 modules. The upstream
source is in the [pinned package](https://www.npmjs.com/package/mediabunny/v/1.66.7),
and the license is shipped beside the bundle at `frontend/vendor/MEDIABUNNY-LICENSE.txt`.

## Security boundaries and remaining limitations

- **Processing jobs use browser-tab ownership.** The browser creates a random session capability and sends it
  in the `X-Owner-Key` header. The backend stores only its SHA-256 hash with each in-memory job and checks
  it for listing, cancellation, deletion and download. This is basic per-browser-session isolation, not
  identity verification, account recovery, or a substitute for third-party API authentication.
- **Protect the browser session.** Anyone who obtains the session key can act as that browser for its jobs.
  Do not expose it in URLs, screenshots, logs, analytics, or shared devices. Clearing session storage or
  closing the tab may lose access to those jobs.
- **The public service is not abuse-proof.** CORS only controls browser access; it is not authentication.
  Direct HTTP clients can still reach the API. Before broad public or commercial use, add account/API-key
  authentication, quotas, abuse monitoring, and a support/abuse process.
- **No durable job database or object storage.** Jobs live in process memory and files live on temporary
  disk unless a persistent disk is deliberately configured. Restarts, deploys, and free-instance sleep can
  lose jobs and outputs.
- **Jobs are in memory.** They do not survive restarts (by design, see the Render notes above).

### Retrying a temporary processing failure

The job owner can retry once without uploading again when the worker reports a temporary processing error and the input is still available. The API retains those original uploads for up to ten minutes on the same instance, without copying them. At most eight failed jobs are eligible and their unique retained files share a 500 MiB cap. Cancelled jobs, invalid files, unsupported resolutions, and failures to fit the target are not retried. Delete removes a retained source when nothing else needs it. A Render restart or another worker host can lose the job and its source; this is not cross-host recovery.
# Usage analytics

Vercel Analytics counts visits and page views. To enable conversion and download counts under GoatCounter's free hosted plan, set `MEDIATRANSCODE_GOATCOUNTER_SITE` in `frontend/config.js` to the project's GoatCounter site code and redeploy. Only the public site code belongs in this file.

Open `https://mediatranscode.vercel.app/?internal=1` in each owner or manual QA browser profile before using the app. This excludes the current site in that profile from analytics. The setting is browser-local and lasts until site data is cleared. Local development, deployment previews, and browsers reporting WebDriver are also excluded.

The GoatCounter dashboard can show `video-processed` for successful conversions and compressions observed by the browser, and `video-download-started` for initiated downloads. Download completion on the user's device is not observable. Browser blocking and closed tabs can cause undercounts.
