"""Phase 2/3-ready autonomous AI controller interface for Waste Drone Boat.

Subclasses implement :meth:`AutopilotController.step` using camera frames and EV3
telemetry to emit drive and conveyor commands when the
operator toggles the HUD mode from MANUAL to AUTO.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass
class AutoCommand:
    """Single 10 Hz control output produced by an autonomous controller."""

    throttle: float = 0.0
    yaw_rate: float = 0.0
    conveyor: int = 0
    conveyor_speed: float = 0.85
    fsm_state: str = "STANDBY"
    status_text: str = "No AI model loaded"


class AutopilotController(ABC):
    """Base interface for autonomous vision/FSM controllers running on Pi 5."""

    model_loaded: bool = False
    model_name: Optional[str] = None
    fsm_state: str = "STANDBY"
    status_text: str = "No AI model loaded"

    def on_enter_auto(self) -> None:
        """Reset transient tracker/FSM state when entering AUTO mode."""

    def on_exit_auto(self) -> None:
        """Clean up transient state when returning to MANUAL or E-STOP."""

    @abstractmethod
    def step(
        self,
        frame_jpeg: Optional[bytes],
        telemetry: Dict[str, Any],
        dt: float,
    ) -> AutoCommand:
        """Compute the next boat command from camera JPEG bytes and EV3 telemetry."""

    def get_status(self) -> Dict[str, Any]:
        """Expose AI model & FSM status for WebSocket telemetry."""
        return {
            "model_loaded": self.model_loaded,
            "model_name": self.model_name,
            "fsm_state": self.fsm_state,
            "status_text": self.status_text,
        }


class StandbyAutopilot(AutopilotController):
    """Safe Phase 1 placeholder holding motors stopped until an AI model is attached."""

    model_loaded: bool = False
    model_name: Optional[str] = None
    fsm_state: str = "STANDBY"
    status_text: str = "Awaiting AI model"

    def on_enter_auto(self) -> None:
        self.fsm_state = "STANDBY"
        self.status_text = "Awaiting AI model"

    def step(
        self,
        frame_jpeg: Optional[bytes],
        telemetry: Dict[str, Any],
        dt: float,
    ) -> AutoCommand:
        return AutoCommand(
            throttle=0.0,
            yaw_rate=0.0,
            conveyor=0,
            fsm_state="STANDBY",
            status_text="Awaiting AI model",
        )


class PoolAutopilot(AutopilotController):
    """Only explicit, calibrated drive mode can emit autonomous motion."""
    model_loaded = True
    model_name = "IMX500 + WaterNet ONNX"

    def __init__(self, vision, mode):
        import math
        from .navigation import Mission
        self.vision = vision
        self.drive = mode == "drive"
        if mode not in ("drive","shadow"):
            raise ValueError("Unknown deployment mode")
        p = vision.p
        numeric = ("ref_500ml_px","capacity_units","max_items","fx_px","tag_edge_m")
        if (not all(type(p[k]) in (float,int) and math.isfinite(p[k]) and p[k]>0 for k in numeric)
                or p["home_deg"] is None or not 0<=p["home_deg"]<360 or not 5<=p["collect_s"]<=7):
            raise ValueError("Calibrate bottle, tag, home bearing and bin before using the FSM")
        if self.drive and (p["calibrated"] is not True or p["domain"] not in ("POOL", "LAKE")):
            raise ValueError("Drive requires a commissioned POOL or LAKE profile")
        self.mission = Mission(p)
        self.status_text = self.fsm_state = "MANUAL"
        self.request_home = False
        self.hz = self.max_age = 0.

    def on_enter_auto(self):
        self.mission.reset()
        self.previous = self.last_tick = None
        self.request_home = False
        self.max_age = self.hz = 0.
        self.steps = 0

    def on_exit_auto(self):
        self.fsm_state = self.status_text = "MANUAL"
        self.request_home = False

    def get_status(self):
        return dict(super().get_status(),item_count=self.mission.items,
                    fill_pct=round(self.mission.fill,1),event=self.mission.last_event,
                    deployment="drive" if self.drive else "shadow",
                    vision=self.vision.stats,vision_error=self.vision.error,
                    loop_hz=self.hz,worst_sample_ms=self.max_age)

    def step(self, frame_jpeg, telemetry, dt):
        import math
        import time
        ev = telemetry
        if (ev.get("ev3_link_ok") is not True or ev.get("gyro_drift_ok") is not True
                or ev.get("watchdog_tripped") is not False or ev.get("prop_stall") is not False
                or ev.get("conveyor_jam") is not False or ev.get("conveyor_fault")
                or not 0 <= ev["ev3_usb_age_s"] <= .25 or ev["battery_v"] < 6.3
                or not all(math.isfinite(ev[k]) for k in ("gyro_yaw_deg","battery_v","conveyor_rpm"))):
            raise RuntimeError("EV3 link, gyro, battery or motor fault")
        sample = self.vision.latest
        now = time.monotonic()
        if self.vision.error or sample is None:
            raise RuntimeError(self.vision.error or "No observation")
        sensor, stamp, m = sample
        stats = self.vision.stats
        if (not 0 <= now-stamp <= .125 or (self.previous is not None and sensor<=self.previous)
                or stats.get("frames",0)<30 or stats["hz"]<8 or stats["age_max_ms"]>125
                or (self.last_tick is not None and now-self.last_tick>.125)):
            raise RuntimeError("Wait for fresh, steady >=8 Hz vision and control")
        if self.previous is None:
            self.first = now
        self.previous, self.last_tick = sensor, now
        cmd = self.mission.step(m,ev,now,self.request_home)
        self.steps += 1
        self.hz = round((self.steps-1)/max(.001,now-self.first),2)
        self.max_age = max(self.max_age,1000*(time.monotonic()-stamp))
        if self.max_age>125:
            raise RuntimeError("Control budget exceeded")
        if self.drive:
            return cmd
        return AutoCommand(fsm_state=cmd.fsm_state,status_text="SHADOW: "+cmd.status_text)
