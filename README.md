# MediaTranscode2

MediaTranscode2 is an open-source video converter and compressor. Guests can convert MP4, MOV, and MKV files, preview the result, and download an MP4 at 1080p, 720p, or 480p. Supported conversions run on your device using WebCodecs. Server conversions use Flask and FFmpeg.

[Try the live converter](https://mediatranscode.vercel.app/) · [Find a first contribution](https://github.com/AdityaShintre-lab/MediaTranscode2/contribute)

[MediaTranscode](https://github.com/AdityaShintre-lab/MediaTranscode) contains the original team project, a separate FastAPI and React app for managing video assets and transcoding jobs.

## Contributing

Start with a [good first issue](https://github.com/AdityaShintre-lab/MediaTranscode2/labels/good%20first%20issue). Current starter tasks cover [keyboard accessibility testing](https://github.com/AdityaShintre-lab/MediaTranscode2/issues/29), [Windows startup troubleshooting](https://github.com/AdityaShintre-lab/MediaTranscode2/issues/28), and [verifying the macOS quickstart](https://github.com/AdityaShintre-lab/MediaTranscode2/issues/27). The [contribution guide](CONTRIBUTING.md) covers local setup, tests, and pull requests.

## Windows quickstart

Install Git, Python 3 and FFmpeg. Make sure `ffmpeg` and `ffprobe` are available in PowerShell. Then clone the repo and start the local server.

```powershell
git clone https://github.com/AdityaShintre-lab/MediaTranscode2.git
cd MediaTranscode2
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe backend/app.py
```

Keep the server running. To make a two-second sample clip, run this in a second PowerShell window.

```powershell
ffmpeg -f lavfi -i 'testsrc2=size=1920x1080:rate=24' -t 2 -c:v libx264 -pix_fmt yuv420p sample-input.mp4
```

1. Open [the local app](http://127.0.0.1:8000) (append `?intro=1` or click **Play cinematic intro** to view the scroll story first).
2. Open **Upload Clip**, choose `sample-input.mp4`, leave **720p** selected, and click **Start conversion**.
3. When the job is **Done**, click **Download MP4** in **Video Library**. The result is a two-second, 1280 × 720 MP4.

## macOS quickstart

Install Git, Python 3, and FFmpeg. With Homebrew, run `brew install python ffmpeg`; if you already have them, check the commands below instead. FFmpeg must include `ffprobe`.

```sh
python3 --version
ffmpeg -version
ffprobe -version
git clone https://github.com/AdityaShintre-lab/MediaTranscode2.git
cd MediaTranscode2
python3 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
./.venv/bin/python backend/app.py
```

Keep the server running. In a second Terminal window, change to the repo directory and generate a short sample clip:

```sh
ffmpeg -f lavfi -i 'testsrc2=size=1920x1080:rate=24' -t 2 -c:v libx264 -pix_fmt yuv420p sample-input.mp4
```

Open [the local app](http://127.0.0.1:8000), choose **Upload Clip**, select `sample-input.mp4`, leave **720p** selected, and start the conversion. When the job is **Done**, download the MP4 from **Video Library**. The expected output is about two seconds at 1280 × 720.

### Windows startup troubleshooting

In PowerShell, check that both FFmpeg tools are on `PATH`:

```powershell
Get-Command ffmpeg, ffprobe
ffmpeg -version
ffprobe -version
```

If either command is missing, install FFmpeg (including `ffprobe`), add its `bin` directory to your Windows `PATH`, and open a new PowerShell window before checking again.

If the server says port 8000 is already in use, find the process listening there:

```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen | Select-Object LocalAddress, LocalPort, OwningProcess
```

Use the reported `OwningProcess` ID to identify the listener (replace `1234` with that number):

```powershell
Get-Process -Id 1234
```

If it is an old local server you started, stop that server and restart the app. If another application owns the port, free port 8000 before starting this app; the local development server uses port 8000. To check whether the app is already running, open `http://127.0.0.1:8000` or run:

```powershell
Invoke-WebRequest http://127.0.0.1:8000/api/health
```

## Features

- MP4, MOV and MKV upload (maximum 750 MB)
- Convert to 1080p, 720p and 480p MP4 (select more than one quality in a single upload)
- Video compression profiles (Light, Balanced, Strong) and a [verified file-size limit](https://mediatranscode.vercel.app/compress-video-to-size.html)
- Source/output file-size comparison
- FFmpeg conversion with progress updates
- Optional enhanced upscaling: Lanczos scaling, temporal denoising, controlled edge sharpening and subtle contrast/colour recovery
- Native Windows Intel Quick Sync H.264 attempt with automatic libx264 CPU fallback; libx264 CRF 18 on other systems
- Queue status, cancellation, retry for temporary failures, and browser-session-owned job listing/download/delete controls
- Temporary source cleanup and configurable finished-job retention
- Responsive layout

## The scroll story

The workspace opens directly by default for fast access; add `?intro=1` (or click **Play cinematic intro** in the sidebar) to launch the scroll story: a wall of ivory and obsidian slabs is played like a phrase, then parts onto a single star. From there scrolling drives everything: the star swells, explodes, its debris scatters and settles into a galaxy, and the camera dives into it and arrives at the workspace.

- **Film:** `frontend/media/cosmos-1080.mp4` (phones get `cosmos-720.mp4`). Scrolling sets its `currentTime`; the browser streams it directly instead of buffering the entire file into a Blob. It is an original render.
- **Lettering:** every line is assembled from particles that share the page's 3D perspective, on the same clock as the film.
- **Sound:** off by default. *Enter with sound* or the **Sound** button turns it on; all notes are synthesized in the browser.
- **Fallbacks:** stills replace the film when video cannot play, when the browser asks to save data, and for visitors who prefer reduced motion. Without WebGL the slabs are drawn in CSS and the particles are skipped. The workspace works in every case.
- Three.js, GSAP and the Mona Sans font are in `frontend/vendor/` and `frontend/fonts/`, so the page works offline.

### Change the story

Text is in `frontend/index.html` (look for `data-line`). When each line appears is in `frontend/js/story.js` (`LINES`), and which moment of the film plays at which scroll position is in `frontend/js/director.js` (`CUES`).

### Use your own video

```powershell
cd tools/film
node encode.mjs --in myvideo.mp4
```

This stretches the video to the 24 seconds the story is cued to, and writes both film sizes and the fallback stills. It needs Node.js and FFmpeg. Re-encoding matters: a normal MP4 has too few keyframes to scrub smoothly.

### Render the film again

```powershell
cd tools/film
npm install
node render.mjs      # about 40 minutes on a recent GPU; stop and restart any time
node encode.mjs
```

`node render.mjs --stills 0,6.2,8.4,19 --w 960` renders single moments to check a change first. Needs Google Chrome or Microsoft Edge, which it finds on its own; set `CHROME` to the browser's path if it doesn't. On Windows, run these in PowerShell the same way.

## Run the tests

From the repo folder, with the quickstart dependencies installed, run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

See [the release checklist](RELEASE_CHECKLIST.md) for browser, hosting and release review.

## Simple project structure

- `backend/app.py` — Flask routes, upload checks and FFmpeg conversion
- `frontend/config.js` — backend address for hosted deployments (empty = same origin, used locally)
- `frontend/index.html` — page structure and all copy
- `frontend/style.css` — base styles and the workspace
- `frontend/cinema.css` — film stage, entrance and story scenes
- `frontend/script.js` — workspace: navigation, upload, queue and progress
- `frontend/js/main.js` — starts the cinematic layers and their fallbacks
- `frontend/js/director.js` — turns scroll into one smoothed timeline
- `frontend/js/film.js` — streams and scrubs the video
- `frontend/js/story.js` — text choreography
- `frontend/js/cosmos.js` — WebGL dust, glow and particle lettering
- `frontend/js/overture.js` — the entrance
- `frontend/js/sound.js` — synthesized sound
- `tools/film/` — renders and encodes the film
- `Dockerfile`, `render.yaml`, `.dockerignore` — backend deployment on Render (FFmpeg + gunicorn)
- `DEPLOYMENT.md` — how to host the frontend on Vercel and the backend on Render

Uploaded and converted files are created automatically in `uploads/` and `converted/`.
Jobs are kept in memory, so the queue clears when the server restarts.

## Hosting it online

The frontend can be hosted on Vercel and the backend (Flask + FFmpeg) on Render. Vercel's static hosting cannot run the backend. See [DEPLOYMENT.md](DEPLOYMENT.md) for the steps, environment variables and Render's limitations. Running locally as described above is unchanged.


## Creator and app integrations

MediaTranscode is being prepared for future use as a processing service that creator tools and other apps can call. The current public website API is **not yet a supported third-party developer API**: it uses browser-session ownership and in-memory jobs, so it is not suitable for external integrations or commercial workloads.

The proposed API contract, integration phases, competitor categories, security requirements and release boundaries are documented in [API_INTEGRATION_ROADMAP.md](API_INTEGRATION_ROADMAP.md). The next production prerequisites are proper API-key authentication and tenant isolation, a durable database and object storage, and reliable worker processing. Webhooks and cloud/publishing integrations follow those foundations.

## License

MediaTranscode2’s original code is available under the [MIT License](LICENSE). Third-party libraries, fonts, and assets retain their respective licenses.
