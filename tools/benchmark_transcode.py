#!/usr/bin/env python3
"""Reproducible synthetic CPU and packet-quality comparison; no user media/network."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time


def ffmpeg_hash(path, stream, *, decoded=False):
    args = ["ffmpeg", "-v", "error", "-i", str(path), "-map", stream]
    args += ["-f", "framemd5", "-"] if decoded else ["-c", "copy", "-f", "streamhash", "-"]
    return hashlib.sha256(subprocess.check_output(args, timeout=120)).hexdigest()


def child(root, fixture, destination, rounds, candidate, preset, enhance):
    sys.path.insert(0, str(root.resolve()))
    os.environ["DATA_DIR"] = str(destination / "data")
    os.environ["MAX_CONCURRENT_JOBS"] = "1"
    # Benchmark locally; never contact a configured database or storage service.
    for key in ("SITE_STORAGE_URL", "JOB_DATABASE_URL", "STAGING_PREVIEW", "FLASK_DEBUG"):
        os.environ.pop(key, None)
    from backend import app
    results = []
    for index in range(rounds):
        output = destination / f"output-{index}.mp4"
        job = f"benchmark{index}"
        app.jobs[job] = {"id": job, "status": "Processing", "progress": 0, "preset": preset}
        started = time.perf_counter()
        info = app.video_info(fixture)
        probed = time.perf_counter()
        options = {"source_info": info} if candidate else {}
        app.convert(job, fixture, output, preset, enhance=enhance, **options)
        finished = time.perf_counter()
        if app.jobs[job]["status"] != "Done":
            raise RuntimeError(app.jobs[job])
        results.append({"total_seconds": finished-started, "conversion_seconds": finished-probed,
                        "output_bytes": output.stat().st_size})
    (destination / "metrics.json").write_text(json.dumps(results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True, help="Checkout of pre-optimization commit")
    parser.add_argument("--candidate", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--enhance", action="store_true", help="Compare existing 1080p enhancement instead")
    parser.add_argument("--one-cpu", action="store_true", help="Pin to one available core on Linux")
    parser.add_argument("--child", nargs=6, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        fixture, destination, rounds, candidate, preset, enhance = args.child
        child(args.baseline, Path(fixture), Path(destination), int(rounds), candidate == "1", preset, enhance == "1")
        return
    if args.rounds < 1 or args.rounds > 20:
        parser.error("--rounds must be 1–20")
    if args.one_cpu and hasattr(os,"sched_setaffinity"):
        os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    preset, size, duration = ("1080p","320x180","2") if args.enhance else ("480p","960x540","8")
    with tempfile.TemporaryDirectory(prefix="mediatranscode-benchmark-") as folder:
        workspace=Path(folder); fixture=workspace/"input.mp4"
        subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i",f"testsrc2=size={size}:rate=24",
                        "-f","lavfi","-i","sine=frequency=667:sample_rate=48000","-t",duration,
                        "-c:v","libx264","-preset","veryfast","-crf","16","-pix_fmt","yuv420p",
                        "-c:a","aac","-b:a","192k",str(fixture)],check=True,timeout=120)
        measured={}
        for label,root,candidate in (("baseline",args.baseline,"0"),("candidate",args.candidate,"1")):
            destination=workspace/label; destination.mkdir()
            subprocess.run([sys.executable,str(Path(__file__).resolve()),"--baseline",str(root.resolve()),
                            "--child",str(fixture),str(destination),str(args.rounds),candidate,preset,
                            "1" if args.enhance else "0"],check=True,timeout=120*args.rounds)
            measured[label]=json.loads((destination/"metrics.json").read_text())
        baseline,candidate=[workspace/label/"output-0.mp4" for label in ("baseline","candidate")]
        video_equal=ffmpeg_hash(baseline,"0:v:0")==ffmpeg_hash(candidate,"0:v:0")
        frames_equal=ffmpeg_hash(baseline,"0:v:0",decoded=True)==ffmpeg_hash(candidate,"0:v:0",decoded=True)
        audio_equal=ffmpeg_hash(fixture,"0:a:0")==ffmpeg_hash(candidate,"0:a:0")
        medians={label:{key:statistics.median(row[key] for row in rows) for key in ("total_seconds","conversion_seconds")}
                 for label,rows in measured.items()}
        print(json.dumps({"preset":preset,"rounds":args.rounds,"medians":medians,"samples":measured,
                          "identical_encoded_video":video_equal,"identical_decoded_frames":frames_equal,
                          "original_aac_preserved":audio_equal},indent=2))
        if not (video_equal and frames_equal and audio_equal):
            raise SystemExit("Quality gate did not pass; investigate before deployment.")


if __name__=="__main__":
    main()
