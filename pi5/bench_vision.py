"""On the Pi only. No server, EV3 client or actuator outputs."""

import json, os, time
from pathlib import Path
from PIL import ImageDraw
from .camera_recorder import CameraService
from .vision import Perception

if __name__ == "__main__":
    camera = CameraService()
    if not camera.rpk_path:
        raise SystemExit("Set IMX500_RPK_PATH")
    v = Perception(camera, os.environ["WATER_ONNX"], os.environ["BOAT_PROFILE"])
    folder = Path("pool_vision/runs") / time.strftime("bench_%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    camera.start()
    v.thread.start()
    try:
        deadline = time.monotonic() + 90
        while (
            v.latest is None or v.stats.get("frames", 0) < 30
        ) and time.monotonic() < deadline:
            time.sleep(0.5)
        if v.latest is None:
            raise SystemExit(v.error or "No camera observation")
        last = 0
        start = time.monotonic()
        samples = errors = 0
        peak = gap = 0.0
        tick = start
        while time.monotonic() - start < 30:
            sample = v.latest
            now = time.monotonic()
            if sample is None or v.error or sample[0] <= last:
                errors += 1
            else:
                last, stamp, m = sample
                peak = max(peak, 1000 * (now - stamp))
                gap = max(gap, 1000 * (now - tick))
                tick = now
                samples += 1
                if samples % 10 == 1:
                    print(v.stats, flush=True)
                    if samples <= 51 or m["checks"]:
                        overlay = m["image"].copy()
                        draw = ImageDraw.Draw(overlay)
                        for box, why, _ in m["checks"]:
                            draw.rectangle(
                                box[:4],
                                outline="lime" if why == "ok" else "orange",
                                width=2,
                            )
                        overlay.save(folder / f"{samples}.jpg")
            time.sleep(max(0, now + 0.1 - time.monotonic()))
        hz = samples / (time.monotonic() - start)
        result = dict(
            consumed_hz=hz,
            max_age_ms=peak,
            max_gap_ms=gap,
            missed=errors,
            perception_only_pass=bool(
                hz >= 8 and max(peak, gap) <= 125 and not errors and not v.error
            ),
            last_window=v.stats,
            error=v.error,
        )
        print(json.dumps(result, indent=2))
        (folder / "timing.json").write_text(json.dumps(result, indent=2))
        if not result["perception_only_pass"]:
            raise SystemExit("Timing/data check failed")
    finally:
        v.stop.set()
        v.thread.join(timeout=1)
        camera.stop()
