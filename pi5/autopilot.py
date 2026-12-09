"""Phase 2/3-ready autonomous AI controller interface for Waste Drone Boat.

Subclasses implement :meth:`AutopilotController.step` using camera frames and EV3
telemetry to emit drive, conveyor, and 0/180 deg camera commands when the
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
    pan_deg: float = 0.0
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
            pan_deg=0.0,
            fsm_state="STANDBY",
            status_text="Awaiting AI model",
        )
