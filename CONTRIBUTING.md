# Contributing to MediaTranscode2

Start with an issue that describes the change you want to make. If you found a bug, include the steps to reproduce it, what you expected, and your operating system and browser. For conversion bugs, include your FFmpeg version and the input format.

## Set up and test locally

Fork the repository, clone your fork, and follow the [README quickstart](README.md#windows-quickstart). The converter needs Python, Flask, `ffmpeg`, and `ffprobe`. The README also shows how to generate a short sample clip and try a 720p conversion without uploading a personal video.

- `backend/app.py` handles uploads, conversion, and job status.
- `frontend/` contains the browser interface.
- `tests/` contains the Python tests.

Run the test suite from the repository root with the virtual environment active.

```bash
python -m unittest discover -s tests -v
```

## Open a pull request

1. Create a branch in your fork for the issue.
2. Make the change and run the checks relevant to it. For a setup-docs change, try the commands on the platform you documented.
3. Push the branch to your fork and open a pull request against `AdityaShintre-lab/MediaTranscode2:main`.
4. In the description, link the issue, explain the change in a sentence or two, and report what you tested. If a check could not run, say which one and why.

Keep credentials, local configuration, uploaded videos, and generated conversions out of commits. Use a generated sample clip for examples.
