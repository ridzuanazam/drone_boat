"""Raspberry Pi AI Camera (IMX500 via Picamera2) capture service and 3 FPS Clip Recorder."""

from __future__ import annotations

import io
import json
import logging
import re
import shutil
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PIL import Image

from . import config

logger = logging.getLogger("camera_recorder")

CLIP_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
VALID_DOMAINS = {"LAKE", "POOL"}
VALID_SCENARIOS = {"TRASH", "SHORE", "EMPTY"}
VALID_CAMERA_ROTATIONS = {0, 180}


def validate_camera_rotation(rotation: int) -> int:
    """Validate supported sensor orientation angles (0 upright or 180 upside down)."""
    norm = int(rotation) % 360
    if norm not in VALID_CAMERA_ROTATIONS:
        raise ValueError(
            f"Unsupported CAMERA_ROTATION: {rotation}. Supported values are 0 or 180."
        )
    return norm


def build_libcamera_transform(rotation: int) -> Any:
    """Build libcamera.Transform for 0 or 180 deg mount, or None if libcamera is unavailable."""
    norm = validate_camera_rotation(rotation)
    try:
        from libcamera import Transform  # type: ignore
    except ImportError:
        return None
    if norm == 180:
        return Transform(hflip=1, vflip=1)
    return Transform(hflip=0, vflip=0)


def validate_clip_id(clip_id: str) -> str:
    """Reject empty or path-traversal clip identifiers."""
    if not CLIP_ID_RE.match(clip_id):
        raise ValueError(f"Invalid clip_id: {clip_id!r}")
    return clip_id


def resolve_imx500_camera_num(
    camera_info: List[Dict[str, Any]],
    target_model: str = "imx500",
    explicit_num: Optional[int] = None,
) -> Tuple[int, str]:
    """Select the Raspberry Pi AI Camera (IMX500) index and refuse USB webcam fallbacks."""
    if not camera_info:
        raise RuntimeError(
            "No Picamera2/libcamera CSI camera detected. Verify the Raspberry Pi AI Camera "
            "(IMX500) CSI-2 ribbon cable and run 'rpicam-hello --list-cameras'."
        )

    if explicit_num is not None:
        for idx, entry in enumerate(camera_info):
            num = int(entry.get("Num", idx))
            if num == explicit_num:
                model = str(entry.get("Model", target_model))
                return num, model
        if 0 <= explicit_num < len(camera_info):
            entry = camera_info[explicit_num]
            return int(entry.get("Num", explicit_num)), str(entry.get("Model", target_model))
        raise RuntimeError(
            f"Requested CAMERA_NUM={explicit_num} not found in detected cameras: {camera_info}"
        )

    needle = target_model.strip().lower()
    # Prefer exact model match first, then substring match (e.g. 'imx500').
    for exact in (True, False):
        for idx, entry in enumerate(camera_info):
            model = str(entry.get("Model", ""))
            model_l = model.lower()
            matched = (model_l == needle) if exact else (needle in model_l)
            if matched:
                return int(entry.get("Num", idx)), model

    detected = [str(entry.get("Model", "unknown")) for entry in camera_info]
    raise RuntimeError(
        f"Raspberry Pi AI Camera ({target_model}) not found. Detected cameras: {detected}. "
        "Refusing to fall back to a USB/laptop webcam. Check the CSI-2 ribbon cable and "
        "install 'sudo apt-get install -y python3-picamera2 imx500-all'."
    )


def encode_rgb_frame_to_jpeg(arr: Any, quality: int = 85, rotate_180: bool = False) -> bytes:
    """Validate an (H, W, 3) RGB uint8 frame array and encode it as JPEG bytes."""
    assert arr.ndim == 3 and arr.shape[2] == 3, f"Expected (H, W, 3) RGB frame, got shape {arr.shape}"
    img = Image.fromarray(arr, mode="RGB")
    if rotate_180:
        img = img.transpose(getattr(Image, "Transpose", Image).ROTATE_180)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


class CameraService:
    """Captures 640x480 RGB frames (and optional IMX500 tensors) from the Pi AI Camera."""

    def __init__(
        self,
        *,
        width: int = config.FRAME_WIDTH,
        height: int = config.FRAME_HEIGHT,
        fps: float = config.CAMERA_FPS,
        target_model: str = config.CAMERA_MODEL,
        camera_num: Optional[int] = config.CAMERA_NUM,
        rpk_path: Optional[str] = config.IMX500_RPK_PATH,
        rotation: int = config.CAMERA_ROTATION,
    ) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self.target_model = target_model
        self.requested_camera_num = camera_num
        self.rpk_path = rpk_path
        self.rotation = validate_camera_rotation(rotation)

        self._imx500: Any = None
        self._picam2: Any = None
        self._camera_num: Optional[int] = None
        self._camera_model: str = target_model
        self._rpk_loaded: bool = False
        self._hw_transform_applied: bool = False
        self._last_error: Optional[str] = None

        self._lock = threading.Lock()
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self._latest_jpeg: bytes = b""
        self._latest_metadata: Dict[str, Any] = {}
        self._latest_outputs: Any = None
        self._latest_frame_time: float = 0.0

    def start(self) -> None:
        if self._running:
            return
        try:
            from picamera2 import Picamera2  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "picamera2 is required on Raspberry Pi 5 to capture from the Raspberry Pi AI "
                "Camera (IMX500). Create .venv with --system-site-packages and install "
                "python3-picamera2 and imx500-all."
            ) from exc

        if self.rpk_path:
            rpk_file = Path(self.rpk_path)
            if not rpk_file.is_file():
                raise FileNotFoundError(f"IMX500 RPK model not found: {self.rpk_path}")
            try:
                from picamera2.devices import IMX500  # type: ignore
            except ImportError as exc:
                raise RuntimeError(
                    "picamera2.devices.IMX500 is required when IMX500_RPK_PATH is set. "
                    "Install 'sudo apt-get install -y python3-picamera2 imx500-all'."
                ) from exc

            # Official Picamera2 order: initialize IMX500 before Picamera2(imx500.camera_num).
            self._imx500 = IMX500(str(rpk_file))
            cam_num = int(self._imx500.camera_num)
            self._camera_num = cam_num
            self._camera_model = "imx500"
            self._rpk_loaded = True
        else:
            camera_info = Picamera2.global_camera_info()
            cam_num, model_name = resolve_imx500_camera_num(
                camera_info,
                target_model=self.target_model,
                explicit_num=self.requested_camera_num,
            )
            self._camera_num = cam_num
            self._camera_model = model_name
            self._rpk_loaded = False

        self._picam2 = Picamera2(cam_num)
        try:
            # In libcamera/Picamera2, 'BGR888' delivers [R, G, B] byte order in memory
            # for Pillow Image.fromarray(..., mode="RGB") and TensorFlow RGB tensors.
            transform = build_libcamera_transform(self.rotation)
            video_cfg_kwargs: Dict[str, Any] = {
                "main": {"size": (self.width, self.height), "format": "BGR888"},
                "buffer_count": 4,
            }
            if transform is not None:
                video_cfg_kwargs["transform"] = transform
                self._hw_transform_applied = True
            else:
                self._hw_transform_applied = False
            cfg = self._picam2.create_video_configuration(**video_cfg_kwargs)
            self._picam2.configure(cfg)
            self._picam2.start()
        except Exception:
            try:
                self._picam2.close()
            except Exception:
                pass
            self._picam2 = None
            self._imx500 = None
            self._hw_transform_applied = False
            raise

        with self._lock:
            self._last_error = None
        self._running = True
        self._thread = threading.Thread(target=self._capture_loop, name="camera-imx500", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None
        if self._picam2 is not None:
            try:
                self._picam2.stop()
            except Exception:
                pass
            try:
                self._picam2.close()
            except Exception:
                pass
            self._picam2 = None
        self._imx500 = None
        self._hw_transform_applied = False

    def get_latest_jpeg(self) -> bytes:
        with self._lock:
            return self._latest_jpeg

    def ai_sample(self):
        """Read matching JPEG and IMX results from one capture request."""
        with self._lock:
            if self._last_error or not self._latest_jpeg:
                return None
            return (self._latest_jpeg, self._latest_outputs, self._latest_metadata,
                    self._latest_frame_time)

    def project_detection(self, coords, metadata):
        return self._imx500.convert_inference_coords(coords, metadata, self._picam2)

    def ai_input_size(self):
        return self._imx500.get_input_size()

    def get_latest_metadata(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._latest_metadata)

    def get_latest_outputs(self) -> Any:
        with self._lock:
            return self._latest_outputs

    def get_frame_age_s(self) -> float:
        with self._lock:
            if self._latest_frame_time <= 0.0:
                return 999.0
            return max(0.0, time.monotonic() - self._latest_frame_time)

    def get_info(self) -> Dict[str, Any]:
        with self._lock:
            age = (
                max(0.0, time.monotonic() - self._latest_frame_time)
                if self._latest_frame_time > 0.0
                else 999.0
            )
            return {
                "source": "raspberry_pi_ai_camera",
                "backend": "picamera2-imx500",
                "model": self._camera_model,
                "camera_num": self._camera_num,
                "rpk_loaded": self._rpk_loaded,
                "rpk_name": Path(self.rpk_path).name if self.rpk_path else None,
                "width": self.width,
                "height": self.height,
                "rotation": self.rotation,
                "hw_transform": self._hw_transform_applied,
                "ready": bool(self._latest_jpeg) and age <= 1.0,
                "error": self._last_error,
            }

    def _capture_loop(self) -> None:
        period = 1.0 / max(1.0, self.fps)
        while self._running:
            now = time.monotonic()
            try:
                request = self._picam2.capture_request()
                try:
                    arr = request.make_array("main")
                    metadata = request.get_metadata() or {}
                finally:
                    request.release()

                outputs = None
                if self._imx500 is not None and metadata:
                    try:
                        outputs = self._imx500.get_outputs(metadata)
                    except Exception:
                        outputs = None

                jpeg = encode_rgb_frame_to_jpeg(
                    arr,
                    quality=85,
                    rotate_180=(self.rotation == 180 and not self._hw_transform_applied),
                )

                with self._lock:
                    self._latest_jpeg = jpeg
                    self._latest_metadata = dict(metadata)
                    self._latest_outputs = outputs
                    self._latest_frame_time = time.monotonic()
                    self._last_error = None
            except Exception as exc:
                logger.warning("IMX500 capture error: %s", exc)
                with self._lock:
                    self._last_error = str(exc)
                time.sleep(0.1)
                continue

            elapsed = time.monotonic() - now
            if elapsed < period:
                time.sleep(period - elapsed)


class ClipRecorder:
    """Background 3 FPS clip recorder saving clean raw JPEGs + metadata.json."""

    def __init__(
        self,
        camera: CameraService,
        datasets_dir: Path = config.DATASETS_DIR,
        capture_fps: float = config.CAPTURE_FPS,
        min_free_gb: float = config.MIN_FREE_DISK_GB,
    ) -> None:
        self.camera = camera
        self.datasets_dir = Path(datasets_dir)
        self.datasets_dir.mkdir(parents=True, exist_ok=True)
        self.capture_fps = capture_fps
        self.min_free_gb = min_free_gb

        self._lock = threading.Lock()
        self._recording = False
        self._active_clip_id: Optional[str] = None
        self._active_dir: Optional[Path] = None
        self._frame_count = 0
        self._started_at: Optional[float] = None
        self._metadata: Dict[str, Any] = {}
        self._last_warning: Optional[str] = None
        self._state_provider: Callable[[], Dict[str, Any]] = lambda: {}
        self._thread: Optional[threading.Thread] = None

    def set_state_provider(self, provider: Callable[[], Dict[str, Any]]) -> None:
        self._state_provider = provider

    def get_disk_info(self) -> Dict[str, Any]:
        usage = shutil.disk_usage(self.datasets_dir)
        free_gb = usage.free / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
        return {
            "free_gb": round(free_gb, 2),
            "total_gb": round(total_gb, 2),
            "low_disk": free_gb < self.min_free_gb,
            "min_free_gb": self.min_free_gb,
        }

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            elapsed = (time.monotonic() - self._started_at) if (self._recording and self._started_at) else 0.0
            return {
                "recording": self._recording,
                "clip_id": self._active_clip_id,
                "frame_count": self._frame_count,
                "elapsed_s": round(elapsed, 1),
                "capture_fps": self.capture_fps,
                "warning": self._last_warning,
            }

    def start_clip(self, domain: str, scenario: str) -> Dict[str, Any]:
        dom = domain.upper().strip()
        scen = scenario.upper().strip()
        if dom not in VALID_DOMAINS:
            raise ValueError(f"Unsupported domain: {domain}")
        if scen not in VALID_SCENARIOS:
            raise ValueError(f"Unsupported scenario: {scenario}")

        disk = self.get_disk_info()
        if disk["low_disk"]:
            raise OSError(
                f"Low disk space ({disk['free_gb']} GB free < {self.min_free_gb} GB minimum). Delete old clips first."
            )

        with self._lock:
            if self._recording:
                return self.get_status()

            stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H-%M-%S")
            base_id = f"{stamp}_{dom.lower()}_{scen.lower()}"
            clip_id = base_id
            suffix = 1
            while (self.datasets_dir / clip_id).exists():
                suffix += 1
                clip_id = f"{base_id}_{suffix}"

            clip_dir = self.datasets_dir / clip_id
            clip_dir.mkdir(parents=True, exist_ok=True)

            self._recording = True
            self._active_clip_id = clip_id
            self._active_dir = clip_dir
            self._frame_count = 0
            self._started_at = time.monotonic()
            self._last_warning = None
            self._metadata = {
                "clip_id": clip_id,
                "domain": dom,
                "scenario": scen,
                "capture_fps": self.capture_fps,
                "started_utc": datetime.now(timezone.utc).isoformat(),
                "frames": [],
            }

            self._thread = threading.Thread(target=self._record_loop, name="clip-rec", daemon=True)
            self._thread.start()

        return self.get_status()

    def stop_clip(self) -> Optional[Dict[str, Any]]:
        thread_to_join: Optional[threading.Thread] = None
        with self._lock:
            if not self._recording:
                return None
            self._recording = False
            thread_to_join = self._thread

        if thread_to_join is not None and thread_to_join is not threading.current_thread():
            thread_to_join.join(timeout=2.0)

        with self._lock:
            return self._finalize_locked()

    def _finalize_locked(self) -> Optional[Dict[str, Any]]:
        if self._active_dir is None or self._active_clip_id is None:
            return None
        self._metadata["stopped_utc"] = datetime.now(timezone.utc).isoformat()
        self._metadata["frame_count"] = self._frame_count
        meta_path = self._active_dir / "metadata.json"
        meta_path.write_text(json.dumps(self._metadata, indent=2), encoding="utf-8")
        summary = {
            "clip_id": self._active_clip_id,
            "domain": self._metadata.get("domain"),
            "scenario": self._metadata.get("scenario"),
            "frame_count": self._frame_count,
        }
        self._active_clip_id = None
        self._active_dir = None
        self._started_at = None
        self._thread = None
        return summary

    def _record_loop(self) -> None:
        period = 1.0 / max(0.5, self.capture_fps)
        while True:
            tick = time.monotonic()
            with self._lock:
                if not self._recording or self._active_dir is None:
                    break

            disk = self.get_disk_info()
            if disk["low_disk"]:
                with self._lock:
                    self._recording = False
                    self._last_warning = (
                        f"Recording auto-stopped: free disk {disk['free_gb']} GB < {self.min_free_gb} GB"
                    )
                    self._finalize_locked()
                break

            jpeg = self.camera.get_latest_jpeg()
            if jpeg:
                st = self._state_provider()
                with self._lock:
                    if not self._recording or self._active_dir is None:
                        break
                    self._frame_count += 1
                    fname = f"frame_{self._frame_count:04d}.jpg"
                    (self._active_dir / fname).write_bytes(jpeg)
                    self._metadata["frames"].append(
                        {
                            "file": fname,
                            "utc": datetime.now(timezone.utc).isoformat(),
                            "gyro_yaw_deg": round(float(st.get("gyro_yaw_deg", 0.0)), 2),
                            "throttle": round(float(st.get("throttle", 0.0)), 2),
                        }
                    )
                    if self._frame_count % 5 == 0:
                        (self._active_dir / "metadata.json").write_text(
                            json.dumps(self._metadata, indent=2), encoding="utf-8"
                        )

            elapsed = time.monotonic() - tick
            if elapsed < period:
                time.sleep(period - elapsed)

    def list_clips(self) -> List[Dict[str, Any]]:
        clips: List[Dict[str, Any]] = []
        if not self.datasets_dir.exists():
            return clips
        for entry in sorted(self.datasets_dir.iterdir(), reverse=True):
            if not entry.is_dir():
                continue
            meta_file = entry / "metadata.json"
            domain = "LAKE"
            scenario = "TRASH"
            started_utc = ""
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    domain = meta.get("domain", domain)
                    scenario = meta.get("scenario", scenario)
                    started_utc = meta.get("started_utc", "")
                except Exception:
                    pass
            frames = list(entry.glob("frame_*.jpg"))
            total_bytes = sum(p.stat().st_size for p in entry.iterdir() if p.is_file())
            clips.append(
                {
                    "clip_id": entry.name,
                    "domain": domain,
                    "scenario": scenario,
                    "frame_count": len(frames),
                    "size_mb": round(total_bytes / (1024 * 1024), 2),
                    "started_utc": started_utc,
                    "active": entry.name == self._active_clip_id,
                }
            )
        return clips

    def build_zip_bytes(self, clip_id: Optional[str] = None) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if clip_id is not None:
                safe_id = validate_clip_id(clip_id)
                target = self.datasets_dir / safe_id
                if not target.is_dir():
                    raise FileNotFoundError(f"Clip not found: {safe_id}")
                for file_path in sorted(target.iterdir()):
                    if file_path.is_file():
                        zf.write(file_path, arcname=f"{safe_id}/{file_path.name}")
            else:
                for clip_dir in sorted(self.datasets_dir.iterdir()):
                    if not clip_dir.is_dir():
                        continue
                    for file_path in sorted(clip_dir.iterdir()):
                        if file_path.is_file():
                            zf.write(file_path, arcname=f"{clip_dir.name}/{file_path.name}")
        return buf.getvalue()

    def delete_clip(self, clip_id: str) -> None:
        safe_id = validate_clip_id(clip_id)
        with self._lock:
            if safe_id == self._active_clip_id and self._recording:
                raise RuntimeError("Cannot delete a clip while it is actively recording.")
        target = self.datasets_dir / safe_id
        if not target.is_dir():
            raise FileNotFoundError(f"Clip not found: {safe_id}")
        shutil.rmtree(target)
