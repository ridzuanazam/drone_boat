"""Read the three pool clips, measure inference and write a portable review."""
import argparse
import csv
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import shutil
from zipfile import ZipFile
import numpy as np
from engine import Vision

APP = Path(__file__).resolve().parent
ROOT = APP
WORK = ROOT.parent.parent
WEIGHTS = ROOT.parent / "weights"
RAW = WORK / "WASTE_AI_Segmentation" / "raw.zip"
CLIPS = ["2026-12-16_08-48-09_pool_empty","2026-12-16_08-54-51_pool_trash","2026-12-16_08-58-51_pool_trash"]
FIELDS = "clip frame action original corrected base other_base side streak left centre right near far ms reason".split()


def logrow(d):
    return {**d,"left":d["zones"][0],"centre":d["zones"][1],"right":d["zones"][2]}


def run(args):
    for path in (args.raw, args.water, args.saved or args.trash):
        if not path.is_file():
            raise SystemExit(f"Missing input: {path}\nSee pool_vision/README.md for the folder layout.")
    saved = json.loads(args.saved.read_text(encoding="utf-8-sig")) if args.saved else None
    if saved is not None and len(saved)!=1410:
        raise ValueError("Expected 1,410 Part 16B tracks.")
    engine = Vision(args.water, None if saved is not None else args.trash, args.cpu)
    mode = "Saved Model A tracks + rerun Model B" if saved is not None else "Both models rerun"
    out = ROOT / "runs" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    frames = out / "frames"
    frames.mkdir(parents=True)
    print(mode, "|",engine.device,"|",out,flush=True)
    rows = []
    with ZipFile(args.raw) as archive, (out/"decisions.csv").open("w", encoding="utf-8",newline="") as log:
        writer = csv.DictWriter(log, fieldnames=FIELDS,extrasaction="ignore")
        writer.writeheader()
        names = sorted(n for n in archive.namelist() if n.endswith("/metadata.json"))
        if len(names)!=3:
            raise ValueError("Use the original pool raw.zip with three recordings.")
        for i,name in enumerate(names,1):
            meta = json.loads(archive.read(name))
            if (meta["clip_id"]!=CLIPS[i-1] or meta["capture_fps"]!=3 or meta["domain"]!="POOL"
                    or len(meta["frames"])!=(552,547,311)[i-1]):
                raise ValueError("Mismatched clip: "+name)
            engine.reset()
            for j,entry in enumerate(meta["frames"],1):
                file = f"frame_{j:04d}.jpg"
                if entry["file"]!=file:
                    raise ValueError("Invalid frame order.")
                jpeg=archive.read(name.rsplit("/",1)[0]+"/"+file)
                track=saved[len(rows)] if saved is not None else None
                if track is not None and (track["clip"],track["frame"])!=(i,j):
                    raise ValueError("Wrong track order.")
                d=engine.analyse(jpeg,track)
                d.update(clip=i,frame=j,src=f"frames/{len(rows):04d}.jpg")
                (out/d["src"]).write_bytes(jpeg)
                writer.writerow(logrow(d))
                rows.append(d)
                if len(rows)%100==0:
                    print(len(rows),"/ 1410",flush=True)
    times=[d["ms"] for d in rows[5:]]
    summary=dict(mode=mode, device=str(engine.device), frames=len(rows),
                 suggestions=dict(Counter(d["action"] for d in rows)),
                 disagreements=sum(d["original"]!=d["corrected"] for d in rows),
                 stop_bypasses=sum(d["action"]!="STOP" and
                      (d["original"] in ("STOP","REVIEW") or d["corrected"] in ("STOP","REVIEW")) for d in rows),
                 longest_alignment_streak=max(d["streak"] for d in rows),
                 median_processing_ms=round(float(np.median(times)),2),
                 p95_processing_ms=round(float(np.percentile(times,95)),2))
    (out/"summary.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    (out/"review.js").write_text("window.recording="+json.dumps(dict(summary=summary,rows=rows),
                  separators=(",",":"),allow_nan=False)+";",encoding="utf-8")
    shutil.copyfile(APP/"dashboard.html",out/"index.html")
    print(json.dumps(summary,indent=2))
    print("Open:",out/"index.html")
    if args.open:
        import webbrowser
        webbrowser.open((out/"index.html").as_uri())


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--water",type=Path,default=WEIGHTS/"water_best.pt")
    p.add_argument("--trash",type=Path,default=WEIGHTS/"trash_detector.pt")
    p.add_argument("--raw",type=Path,default=RAW)
    p.add_argument("--saved",type=Path,help="Part 16B alignment.json instead of fresh detection")
    p.add_argument("--cpu",action="store_true")
    p.add_argument("--open",action="store_true")
    run(p.parse_args())
