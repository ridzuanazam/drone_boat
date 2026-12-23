"""Consume only synchronized Picamera2 IMX500 tensors and upright RGB."""

import math, threading, time
from collections import deque
from io import BytesIO
import cv2
import numpy as np
from PIL import Image
from pool_vision.engine import Mapping, Water


def detections(outputs, project, metadata, rotate, size):
    # Ultralytics IMX export: XYXY in network pixels, not SSD YXYX.
    width, height = size
    if width != height or width not in (320, 640):
        raise ValueError("Wrong RPK input")
    if outputs is None or len(outputs) != 4:
        raise ValueError("Missing IMX500 tensors")
    boxes, scores, labels, count = (np.asarray(t) for t in outputs)
    if boxes.ndim == 3 and boxes.shape[0] == 1:
        boxes = boxes[0]
    scores, labels = scores.ravel(), labels.ravel()
    n = int(count.item())
    if (
        boxes.shape != (len(scores), 4)
        or len(labels) != len(scores)
        or not 0 <= n <= len(scores)
        or count.item() != n
    ):
        raise ValueError("Unexpected IMX tensor shape/count")
    result = []
    for i in range(n):
        x, y, r, b = map(float, boxes[i])
        score = float(scores[i])
        if (
            labels[i] != 0
            or not 0 <= score <= 1
            or not all(map(math.isfinite, (x, y, r, b)))
        ):
            raise ValueError("Invalid class or tensor")
        if score < 0.45:
            continue
        if not (x < r and y < b and r > 1 and b > 1):
            raise ValueError("Check IMX scale/order")
        rect = np.clip(
            np.array([y, x, b, r]) / [height, width, height, width], 0.0, 1.0
        )
        l, t, w, h = map(int, project(rect, metadata))
        if rotate:
            l, t = 640 - l - w, 480 - t - h
        if not (0 <= l < l + w <= 640 and 0 <= t < t + h <= 480):
            raise ValueError("Out-of-frame box")
        result.append((l, t, l + w, t + h, score))
    return result


class Perception:
    def __init__(self, camera, path, profile):
        self.cam = camera
        self.mapping = Mapping(profile)
        self.p = self.mapping.p
        if type(self.p["camera_boxes_rotate_180"]) is not bool:
            raise ValueError("Choose box orientation for bench inspection first")
        self.net = Water(path)
        self.detector = cv2.aruco.ArucoDetector(
            cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
        )
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.latest = None
        self.error = "Waiting for camera"
        self.times = deque(maxlen=100)
        self.stats = {}

    def tag(self, image):
        corners, ids, _ = self.detector.detectMarkers(np.asarray(image.convert("L")))
        if ids is not None and self.p["fx_px"] and self.p["tag_edge_m"]:
            for points, idx in zip(corners, ids.ravel()):
                if idx == 0:
                    pts = points.reshape(4, 2)
                    width = max(
                        np.linalg.norm(pts[1] - pts[0]), np.linalg.norm(pts[3] - pts[2])
                    )
                    if width >= 4:
                        return float(pts[:, 0].mean() / 320 - 1), float(
                            self.p["fx_px"] * self.p["tag_edge_m"] / width
                        )
        return None

    def run(self):
        previous = 0
        last_sensor = 0
        while not self.stop.wait(0.002):
            sample = self.cam.ai_sample()
            if sample is None or sample[3] == previous:
                continue
            jpeg, outputs, metadata, previous = sample
            try:
                sensor = metadata["SensorTimestamp"] / 1e9
                age = time.clock_gettime(time.CLOCK_BOOTTIME) - sensor
                if not 0 <= age <= 0.25 or sensor <= last_sensor:
                    raise ValueError("Stale camera request")
                last_sensor = sensor
                stamp = time.monotonic() - age
                boxes = detections(
                    outputs,
                    self.cam.project_detection,
                    metadata,
                    self.p["camera_boxes_rotate_180"],
                    self.cam.ai_input_size(),
                )
                image = Image.open(BytesIO(jpeg)).convert("RGB")
                start = time.monotonic()
                mask = self.net(image)
                water_ms = 1000 * (time.monotonic() - start)
                m = self.mapping.measure(mask, boxes)
                m["tag"] = self.tag(image)
                m["image"] = image
                end = time.monotonic()
                self.times.append((end, water_ms, 1000 * (end - stamp)))
                times = np.asarray(self.times)
                self.stats = dict(
                    frames=len(times),
                    hz=round(
                        float((len(times) - 1) / max(0.001, end - times[0, 0])), 2
                    ),
                    water_p95_ms=round(float(np.percentile(times[:, 1], 95)), 2),
                    age_max_ms=round(float(times[:, 2].max()), 2),
                    boxes=boxes,
                    zones=m["zones"],
                    tag=m["tag"],
                )
                self.latest = (sensor, stamp, m)
                self.error = None
            except Exception as exc:
                self.latest = None
                self.times.clear()
                self.stats = {}
                self.error = str(exc)
