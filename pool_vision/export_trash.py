"""Export your trusted pool YOLO11n on Linux. Package the resulting ZIP on Pi."""

import argparse
import json
from pathlib import Path
import platform
import shutil
import sys
import tempfile
from zipfile import ZipFile

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("weights", type=Path)
    p.add_argument(
        "calibration",
        type=Path,
        help="Representative training pool images, recursively",
    )
    p.add_argument("output", type=Path, help="New directory outside Git")
    a = p.parse_args()
    if platform.system() != "Linux" or not (3, 10) <= sys.version_info[:2] <= (3, 12):
        p.error("Use Linux Python 3.10-3.12")
    if not shutil.which("java") or not a.weights.is_file() or a.output.exists():
        p.error("Need Java 17+, trusted weights and a new output path")
    images = sorted(
        f
        for f in a.calibration.rglob("*")
        if f.is_file() and f.suffix.lower() in (".jpg", ".png", ".jpeg")
    )
    if not images:
        p.error("No calibration images")
    from ultralytics import YOLO

    with tempfile.TemporaryDirectory(prefix="pool-imx-") as tmp:
        root = Path(tmp)
        frames = root / "images"
        frames.mkdir()
        n = min(32, len(images))
        for i in range(n):
            path = images[i * len(images) // n]
            shutil.copyfile(path, frames / f"{i:04d}{path.suffix.lower()}")
        # Exporter may read val. Both keys are for calibration only, NOT evaluation.
        data = root / "pool.yaml"
        data.write_text(
            json.dumps(
                dict(path=str(root), train="images", val="images", names=["trash"])
            )
        )
        local = root / "trash_detector.pt"
        shutil.copyfile(a.weights, local)
        model = YOLO(str(local))
        if model.task != "detect" or model.names != {0: "trash"}:
            raise ValueError("Expected single trash-class detector")
        print(f"Calibration set: {n} images")
        result = Path(
            model.export(
                format="imx",
                data=str(data),
                imgsz=320,
                batch=1,
                int8=True,
                device="cpu",
            )
        )
        with ZipFile(result / "packerOut.zip") as z:
            if not z.namelist() or z.testzip() is not None:
                raise ValueError("Invalid packer output")
        shutil.copytree(result, a.output)
        print("Send to Pi:", a.output / "packerOut.zip")
