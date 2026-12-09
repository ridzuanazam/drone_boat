"""Configuration settings for the Raspberry Pi 5 boat server."""

from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATASETS_DIR = Path(os.getenv("DATASETS_DIR", str(PROJECT_ROOT / "datasets" / "raw")))

EV3_HOST = os.getenv("EV3_HOST", "10.42.0.2")
EV3_PORT = int(os.getenv("EV3_PORT", "5005"))

OPERATOR_WATCHDOG_S = float(os.getenv("OPERATOR_WATCHDOG_S", "1.5"))
EV3_LINK_TIMEOUT_S = float(os.getenv("EV3_LINK_TIMEOUT_S", "1.0"))
CAPTURE_FPS = float(os.getenv("CAPTURE_FPS", "3.0"))
MIN_FREE_DISK_GB = float(os.getenv("MIN_FREE_DISK_GB", "2.0"))

FRAME_WIDTH = int(os.getenv("FRAME_WIDTH", "640"))
FRAME_HEIGHT = int(os.getenv("FRAME_HEIGHT", "480"))

CAMERA_MODEL = os.getenv("CAMERA_MODEL", "imx500")
_CAMERA_NUM_RAW = os.getenv("CAMERA_NUM", "").strip()
CAMERA_NUM = int(_CAMERA_NUM_RAW) if _CAMERA_NUM_RAW else None
CAMERA_FPS = float(os.getenv("CAMERA_FPS", "15.0"))
IMX500_RPK_PATH = os.getenv("IMX500_RPK_PATH", "").strip() or None
