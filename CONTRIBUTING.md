# Contributing to MediaTranscode2

Browse the [good first issues](https://github.com/AdityaShintre-lab/MediaTranscode2/labels/good%20first%20issue) for small tasks with clear acceptance criteria or [help wanted](https://github.com/AdityaShintre-lab/MediaTranscode2/labels/help%20wanted) for larger changes. Check for an existing pull request or a comment from someone already working on the issue. If it’s available, leave a short comment about the part you’re taking on.

If you found a bug, [open an issue](https://github.com/AdityaShintre-lab/MediaTranscode2/issues/new/choose) with reproduction steps, expected behavior, and your environment. Use a generated clip or a publicly shareable sample for conversion bugs.

## Set up and test locally

Fork the repository, clone your fork, and follow the [README quickstart](README.md#windows-quickstart). The converter needs Python, Flask, `ffmpeg`, and `ffprobe`. The README also shows how to generate a short sample clip and try a 720p conversion without uploading a personal video.

- `backend/app.py` handles uploads, conversion, and job status.
- `frontend/` contains the browser interface. Edit TypeScript in `frontend/src/` and regenerate the checked-in JavaScript with `npm run compile` from `frontend/`.
- `tests/` contains the Python tests.

Run the test suite from the repository root with the virtual environment active.

```bash
python -m unittest discover -s tests -v
```

For TypeScript or browser logic changes, use Node.js 22.12 or later and run these commands from `frontend/`.

```bash
npm ci
npm run compile
npm run typecheck
npm test
```

Commit any corresponding changes in `frontend/js/generated/` with your TypeScript source. The [release checklist](RELEASE_CHECKLIST.md) covers manual browser checks.

## Open a pull request

1. Create a branch in your fork for the issue.
2. Make the change and run the checks relevant to it. For a setup-docs change, try the commands on the platform you documented.
3. Push the branch to your fork and open a pull request against `AdityaShintre-lab/MediaTranscode2:main`.
4. In the description, link the issue, explain the change in a sentence or two, and report what you tested. If a check could not run, say which one and why.

Keep credentials, local configuration, uploaded videos, and generated conversions out of commits. Use a generated sample clip for examples.
