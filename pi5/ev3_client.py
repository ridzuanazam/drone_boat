"""Non-blocking UDP client communicating with the LEGO EV3 50 Hz daemon."""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from typing import Any, Dict

from . import config

logger = logging.getLogger("ev3_client")


class EV3Client:
    """Thread-safe UDP bridge sending 15 Hz control packets and receiving EV3 telemetry."""

    def __init__(self, host: str = config.EV3_HOST, port: int = config.EV3_PORT) -> None:
        self.host = host
        self.port = port
        self._lock = threading.Lock()
        self._wakeup = threading.Event()
        self._seq = 0
        self._running = False
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None

        self._cmd: Dict[str, Any] = {
            "mode": "MANUAL",
            "throttle": 0.0,
            "yaw_rate": 0.0,
            "conveyor": 0,
            "conveyor_speed": 0.85,
            "gyro_reset": False,
        }
        self._auto_until = None
        self._last_rx_time: float = 0.0
        self._telemetry: Dict[str, Any] = {
            "seq_ack": 0,
            "gyro_yaw_deg": 0.0,
            "gyro_rate_dps": 0.0,
            "gyro_drift_ok": False,
            "left_rpm": 0.0,
            "right_rpm": 0.0,
            "conveyor_rpm": 0.0,
            "conveyor_jam": False,
            "prop_stall": False,
            "battery_v": 0.0,
            "watchdog_tripped": True,
            "ev3_link_ok": False,
        }

    def start(self) -> None:
        if self._running:
            return
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.settimeout(0.02)
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="ev3-udp", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        self.set_command(throttle=0.0, yaw_rate=0.0, conveyor=0)
        self._wakeup.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass

    def set_command(
        self,
        *,
        mode: str | None = None,
        throttle: float | None = None,
        yaw_rate: float | None = None,
        conveyor: int | None = None,
        conveyor_speed: float | None = None,
        gyro_reset: bool | None = None,
    ) -> None:
        changed = False
        with self._lock:
            if mode is not None and self._cmd["mode"] != mode:
                self._cmd["mode"] = mode
                changed = True
            if throttle is not None:
                val = max(-1.0, min(1.0, float(throttle)))
                if val != self._cmd["throttle"]:
                    self._cmd["throttle"] = val
                    changed = True
            if yaw_rate is not None:
                val = max(-1.0, min(1.0, float(yaw_rate)))
                if val != self._cmd["yaw_rate"]:
                    self._cmd["yaw_rate"] = val
                    changed = True
            if conveyor is not None:
                val_i = max(-1, min(1, int(conveyor)))
                if val_i != self._cmd["conveyor"]:
                    self._cmd["conveyor"] = val_i
                    changed = True
            if conveyor_speed is not None:
                val = max(0.20, min(1.0, float(conveyor_speed)))
                if val != self._cmd["conveyor_speed"]:
                    self._cmd["conveyor_speed"] = val
                    changed = True
            if gyro_reset is not None:
                flag = bool(gyro_reset)
                if flag or flag != self._cmd["gyro_reset"]:
                    self._cmd["gyro_reset"] = flag
                    changed = True
        if changed:
            self._wakeup.set()

    def renew_autonomy(self):
        # Only a successful control tick can renew motion.
        with self._lock:
            self._auto_until = time.monotonic() + .125

    def get_telemetry(self) -> Dict[str, Any]:
        with self._lock:
            snap = dict(self._telemetry)
            age = time.monotonic() - self._last_rx_time if self._last_rx_time > 0 else 999.0
            snap["ev3_link_ok"] = age <= config.EV3_LINK_TIMEOUT_S
            snap["ev3_usb_age_s"] = round(age, 2)
            return snap

    def _loop(self) -> None:
        period = 1.0 / 15.0  # 15 Hz control cadence
        while self._running:
            tick_start = time.monotonic()
            with self._lock:
                self._wakeup.clear()
                self._seq += 1
                pkt = {
                    "seq": self._seq,
                    **self._cmd,
                }
                if pkt["mode"] == "AUTO" and self._auto_until is not None and tick_start > self._auto_until:
                    pkt.update(mode="HALT", throttle=0., yaw_rate=0., conveyor=0)
                self._cmd["gyro_reset"] = False

            if self._sock is not None:
                try:
                    self._sock.sendto(json.dumps(pkt).encode("utf-8"), (self.host, self.port))
                    data, _ = self._sock.recvfrom(4096)
                    rx = json.loads(data.decode("utf-8"))
                    with self._lock:
                        self._last_rx_time = time.monotonic()
                        self._telemetry.update(rx)
                except (socket.timeout, OSError, json.JSONDecodeError):
                    pass

            elapsed = time.monotonic() - tick_start
            if elapsed < period:
                self._wakeup.wait(timeout=period - elapsed)
