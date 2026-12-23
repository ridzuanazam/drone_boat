"""Read selected clips, measure inference and write a portable review."""

import argparse
import csv
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import shutil
from zipfile import ZipFile
import numpy as np
from engine import Vision, DEFAULT

APP = Path(__file__).resolve().parent
ROOT = APP
WEIGHTS = ROOT.parent / "weights"
FIELDS = "clip frame action contact corridor streak left centre right emergency canopy rejected ms reason".split()


def logrow(d):
    return {**d, "left": d["zones"][0], "centre": d["zones"][1], "right": d["zones"][2]}


def run(args):
    for path in (args.raw, args.water, args.saved or args.trash):
        if not path.is_file():
            raise SystemExit(
                f"Missing input: {path}\nSee pool_vision/README.md for the folder layout."
            )
    saved = (
        json.loads(args.saved.read_text(encoding="utf-8-sig")) if args.saved else None
    )
    engine = Vision(
        args.water, None if saved is not None else args.trash, args.cpu, args.profile
    )
    mode = (
        "Saved candidates only + ONNX water"
        if saved is not None
        else "Desktop detector + ONNX water"
    )
    out = ROOT / "runs" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    frames = out / "frames"
    frames.mkdir(parents=True)
    print(mode, "|", engine.device, "|", out, flush=True)
    rows = []
    with (
        ZipFile(args.raw) as archive,
        (out / "decisions.csv").open("w", encoding="utf-8", newline="") as log,
    ):
        writer = csv.DictWriter(log, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        names = sorted(n for n in archive.namelist() if n.endswith("/metadata.json"))
        clips = [json.loads(archive.read(n)) for n in names]
        if not clips or any(
            m["domain"] != engine.mapping.p["domain"] or not m["frames"] for m in clips
        ):
            raise ValueError("Expected non-empty clips matching the profile domain")
        total = sum(len(m["frames"]) for m in clips)
        fps = float(clips[0]["capture_fps"])
        if not 0 < fps <= 120 or any(m["capture_fps"] != fps for m in clips):
            raise ValueError("Provide recordings with one frame rate")
        if saved is not None and len(saved) != total:
            raise ValueError("Saved candidate count mismatch")
        for i, (name, meta) in enumerate(zip(names, clips), 1):
            engine.reset()
            for j, entry in enumerate(meta["frames"], 1):
                file = f"frame_{j:04d}.jpg"
                if entry["file"] != file:
                    raise ValueError("Invalid frame order.")
                jpeg = archive.read(name.rsplit("/", 1)[0] + "/" + file)
                track = saved[len(rows)] if saved is not None else None
                if track is not None and (track["clip"], track["frame"]) != (i, j):
                    raise ValueError("Wrong track order.")
                d = engine.analyse(jpeg, track)
                d.update(clip=i, frame=j, src=f"frames/{len(rows):04d}.jpg")
                (out / d["src"]).write_bytes(jpeg)
                writer.writerow(logrow(d))
                rows.append(d)
                if len(rows) % 100 == 0:
                    print(len(rows), "/", total, flush=True)
    times = [d["ms"] for d in rows[5:] or rows]
    summary = dict(
        mode=mode,
        device=str(engine.device),
        frames=len(rows),
        observations=dict(Counter(d["action"] for d in rows)),
        fps=fps,
        rejected=sum(d["rejected"] for d in rows),
        median_processing_ms=round(float(np.median(times)), 2),
        p95_processing_ms=round(float(np.percentile(times, 95)), 2),
    )
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out / "review.js").write_text(
        "window.recording="
        + json.dumps(
            dict(summary=summary, rows=rows), separators=(",", ":"), allow_nan=False
        )
        + ";",
        encoding="utf-8",
    )
    shutil.copyfile(APP / "dashboard.html", out / "index.html")
    print(json.dumps(summary, indent=2))
    print("Open:", out / "index.html")
    if args.open:
        import webbrowser

        webbrowser.open((out / "index.html").as_uri())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--water", type=Path, default=WEIGHTS / "water_best.onnx")
    p.add_argument("--trash", type=Path, default=WEIGHTS / "trash_detector.pt")
    p.add_argument("--raw", type=Path, required=True)
    p.add_argument("--profile", type=Path, default=DEFAULT)
    p.add_argument(
        "--saved", type=Path, help="Part 16B alignment.json instead of fresh detection"
    )
    p.add_argument("--cpu", action="store_true")
    p.add_argument("--open", action="store_true")
    run(p.parse_args())
