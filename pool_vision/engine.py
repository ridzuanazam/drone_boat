"""One upright 640x480 frame, one mask, one matching set of boxes. Perception only."""

from io import BytesIO
from pathlib import Path
import json
import cv2
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageDraw

DEFAULT = Path(__file__).with_name("pool.json")
CENTRE_MIN = 0.82
CORRIDOR_MIN = 0.75


class Water:
    def __init__(self, path):
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(
            str(path), opts, providers=["CPUExecutionProvider"]
        )

    def __call__(self, image):
        if image.size != (640, 480) or image.mode != "RGB":
            raise ValueError("Needs upright RGB 640x480")
        x = image.resize((256, 256), Image.Resampling.BILINEAR)
        x = np.asarray(x, dtype=np.float32).transpose(2, 0, 1)[None] / 255
        y = self.session.run(["logits"], {"rgb": x})[0]
        if y.shape != (1, 1, 256, 256) or not np.isfinite(y).all():
            raise ValueError("Invalid WaterNet logits")
        return np.asarray(
            Image.fromarray(y[0, 0] >= 0).resize(image.size, Image.Resampling.NEAREST)
        )


class Mapping:
    def __init__(self, profile=DEFAULT):
        p = self.p = json.loads(Path(profile).read_text(encoding="utf-8-sig"))
        if p["domain"] not in ("POOL", "LAKE"):
            raise ValueError("Invalid domain")
        layer = Image.new("1", (640, 480))
        draw = ImageDraw.Draw(layer)
        for poly, fill in [(p["roi"], 1)] + [(h, 0) for h in p["exclude"]]:
            if len(poly) < 3 or not all(0 <= x < 640 and 0 <= y < 480 for x, y in poly):
                raise ValueError("Invalid polygon")
            draw.polygon(list(map(tuple, poly)), fill)
        self.roi = np.asarray(layer)
        self.intake = tuple(p["intake"])
        self.half = int(p["corridor_half_px"])
        self.width = np.asarray(p["width_by_row"], float)
        u, v = self.intake
        if (
            not (
                0 <= u < 640
                and 0 <= v < 480
                and self.roi[v, u]
                and 1 <= self.half <= 150
            )
            or not np.isfinite(self.width).all()
            or not (np.diff(self.width[:, 0]) > 0).all()
            or not (self.width[:, 1] > 0).all()
        ):
            raise ValueError("Invalid intake calibration")
        y, x = np.indices(self.roi.shape)
        self.sectors = [self.roi & (x * 3 // 640 == i) for i in range(3)]
        self.bottom = self.roi & (y > 408)
        if not all(s.any() for s in self.sectors + [self.bottom]):
            raise ValueError("Empty sector or emergency band")
        self.min_blob = 0.04 * self.roi.sum()

    def contact(self, mask, b):
        l, t, r, bottom, conf = b
        if not (0 <= l < r <= 640 and 0 <= t < bottom < 480 and 0.45 <= conf <= 1):
            return "invalid", 0.0
        x, y = int((l + r) / 2), int(bottom)
        if not self.roi[y, x] or y > self.intake[1] or not mask[y, x]:
            return "contact", 0.0
        if r - l > np.interp(bottom, self.width[:, 0], self.width[:, 1]):
            return "oversize", 0.0
        # Excluded hull and out-of-frame pixels count against clearance.
        rows = np.arange(y, self.intake[1] + 1)
        centres = np.linspace(x, self.intake[0], len(rows)).round().astype(int)
        cols = centres[:, None] + np.arange(-self.half, self.half + 1)
        valid = (cols >= 0) & (cols < 640)
        ix = rows[:, None], cols.clip(0, 639)
        ratio = float((valid & self.roi[ix] & mask[ix]).mean())
        return ("ok" if ratio >= CORRIDOR_MIN else "corridor"), ratio

    def measure(self, mask, boxes):
        if mask.shape != (480, 640) or mask.dtype != bool:
            raise ValueError("Invalid mask")
        blocked = cv2.morphologyEx(
            (self.roi & ~mask).astype(np.uint8),
            cv2.MORPH_OPEN,
            np.ones((3, 3), np.uint8),
        )
        stats = cv2.connectedComponentsWithStats(blocked)[2][1:]
        checks = [(b, *self.contact(mask, b)) for b in boxes]
        return dict(
            zones=tuple(float(mask[s].mean()) for s in self.sectors),
            emergency=float(mask[self.bottom].mean()),
            canopy=float(1 - mask[96:216, 192:448].mean()),
            blob=any(
                w > 0.12 * 640 or area > self.min_blob for _, _, w, h, area in stats
            ),
            checks=checks,
            valid=[b for b, k, _ in checks if k == "ok"],
            bow=any(b[3] >= 360 and b[0] < 390 and b[2] > 250 for b in boxes),
        )


def overlap(a, b):
    x, y, r, d, _ = a
    l, t, u, v, _ = b
    area = (r - x) * (d - y) + (u - l) * (v - t)
    inter = max(0, min(r, u) - max(x, l)) * max(0, min(d, v) - max(y, t))
    return (
        inter / (area - inter)
        if abs((x + r - l - u) / 2) < 77 and abs(d - v) < 58
        else 0.0
    )


class Tracker:
    def __init__(self):
        self.box, self.count = None, 0

    def update(self, boxes):
        if not boxes:
            self.box, self.count = None, 0
        else:
            iou, b = max((overlap(b, self.box) if self.box else 0.0, b) for b in boxes)
            if iou >= 0.15:
                self.box, self.count = b, self.count + 1
            else:
                self.box = min(boxes, key=lambda b: (abs(b[0] + b[2] - 640), -b[4]))
                self.count = 1
        return self.box


class Vision:
    """Optional laptop diagnostics. The Pi imports neither YOLO nor torch."""

    def __init__(self, water, trash, cpu, profile):
        self.water, self.mapping = Water(water), Mapping(profile)
        self.device = "ONNX CPU"
        self.detector = None
        self.cpu = cpu
        if trash:
            from ultralytics import YOLO

            self.detector = YOLO(str(trash))
            if self.detector.names != {0: "trash"}:
                raise ValueError("Expected class 0: trash")
        self.reset()

    def reset(self):
        self.tracker = Tracker()

    def analyse(self, jpeg, saved=None):
        import base64, time

        start = time.perf_counter()
        image = Image.open(BytesIO(jpeg)).convert("RGB")
        mask = self.water(image)
        if self.detector:
            result = self.detector.predict(
                image,
                device="cpu" if self.cpu else None,
                conf=0.45,
                imgsz=640,
                verbose=False,
            )[0]
            boxes = [row[:5] for row in result.boxes.data.tolist()]
        else:
            b = saved["target_xyxy_conf"]
            boxes = [b] if b else []
        m = self.mapping.measure(mask, boxes)
        box = self.tracker.update(m["valid"])
        checks = m["checks"]
        _, kind, ratio = next(
            (c for c in checks if c[0] == box),
            checks[0] if checks else (None, "none", 0),
        )
        buf = BytesIO()
        Image.fromarray(mask & self.mapping.roi).save(buf, format="PNG")
        return dict(
            action="TARGET" if self.tracker.count >= 3 else "OBSERVE",
            reason="Perception only; no steering prediction",
            contact=kind,
            corridor=round(100 * ratio, 1),
            box=box,
            zones=[round(100 * v, 2) for v in m["zones"]],
            emergency=100 * m["emergency"],
            canopy=100 * m["canopy"],
            streak=self.tracker.count,
            rejected=len(boxes) - len(m["valid"]),
            mask=base64.b64encode(buf.getvalue()).decode("ascii"),
            ms=round((time.perf_counter() - start) * 1000, 2),
        )
