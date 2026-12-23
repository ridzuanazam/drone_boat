"""FastAPI server for waste-drone-boat Phase 1: WebSocket control, 1.5s watchdog, MJPEG stream, and Clip Manager."""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional, Set

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config
from .autopilot import AutopilotController, PoolAutopilot, StandbyAutopilot
from .camera_recorder import CameraService, ClipRecorder
from .ev3_client import EV3Client

STATIC_DIR = Path(__file__).resolve().parent / "static"


def _read_wifi_rssi_dbm(path: str = "/proc/net/wireless") -> Optional[float]:
    """Read the signal level (dBm) of the first interface in /proc/net/wireless.

    Handles both negative dBm values (e.g. ``-40.``) and positive unsigned-byte
    values > 110 (converted via ``val - 256``). Returns ``None`` cleanly when
    the file is absent (e.g. on Windows), unreadable, or malformed.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return None
    for line in lines[2:]:
        if ":" not in line:
            continue
        fields = line.split(":", 1)[1].split()
        if len(fields) < 3:
            continue
        try:
            val = float(fields[2].rstrip("."))
        except ValueError:
            return None
        if not math.isfinite(val):
            return None
        if val > 110:
            val -= 256.0
        return val
    return None


class StartClipRequest(BaseModel):
    domain: str = "LAKE"
    scenario: str = "TRASH"


class BoatRuntimeState:
    """In-memory operator control state, autopilot dispatch, and 1.5 s heartbeat watchdog."""

    def __init__(
        self,
        ev3_client: EV3Client,
        camera: CameraService,
        recorder: ClipRecorder,
        autopilot: Optional[AutopilotController] = None,
    ) -> None:
        self.ev3_client = ev3_client
        self.camera = camera
        self.recorder = recorder
        self.autopilot: AutopilotController = autopilot if autopilot is not None else StandbyAutopilot()

        self.mode = "MANUAL"
        self.estop_latched = False
        self.watchdog_halted = False
        self.last_operator_hb: float = 0.0
        self._last_auto_step: float = 0.0
        self.auto_error: Optional[str] = None

        self.throttle = 0.0
        self.yaw_rate = 0.0
        self.conveyor = 0
        self.conveyor_speed = 0.85

        self._cached_wifi_rssi: Optional[float] = None
        self._last_rssi_read: float = -1.0

    def _get_wifi_rssi(self, now: Optional[float] = None) -> Optional[float]:
        t = time.monotonic() if now is None else now
        if self._last_rssi_read < 0.0 or (t - self._last_rssi_read) >= 0.5:
            self._cached_wifi_rssi = _read_wifi_rssi_dbm()
            self._last_rssi_read = t
        return self._cached_wifi_rssi

    def register_heartbeat(self, now: Optional[float] = None) -> None:
        self.last_operator_hb = time.monotonic() if now is None else now
        self.watchdog_halted = False

    def _set_mode(self, new_mode: str, *, clear_actuators: bool = True) -> None:
        """Transition safely between MANUAL and AUTO following Priority 0/1 rules."""
        if new_mode == "AUTO":
            if self.estop_latched or self.watchdog_halted:
                self.mode = "MANUAL"
                return
            if self.mode != "AUTO":
                self.mode = "AUTO"
                self.auto_error = None
                self._last_auto_step = 0.0
                self.throttle = 0.0
                self.yaw_rate = 0.0
                self.conveyor = 0
                self.autopilot.on_enter_auto()
            return

        if new_mode == "MANUAL":
            was_auto = self.mode == "AUTO"
            self.mode = "MANUAL"
            if was_auto:
                self.autopilot.on_exit_auto()
            if clear_actuators:
                self.throttle = 0.0
                self.yaw_rate = 0.0
                self.conveyor = 0

    def apply_control(self, data: Dict[str, Any], now: Optional[float] = None) -> None:
        t = time.monotonic() if now is None else now
        self.register_heartbeat(t)
        action = data.get("action")

        if action == "estop":
            self.estop_latched = True
            self._set_mode("MANUAL", clear_actuators=True)
            self.throttle = 0.0
            self.yaw_rate = 0.0
            self.conveyor = 0
            self._push_to_ev3()
            return

        if action == "reset_estop":
            self.estop_latched = False
            self.auto_error = None
            self.watchdog_halted = False
            self._set_mode("MANUAL", clear_actuators=True)
            self._push_to_ev3()
            return

        if isinstance(self.autopilot, PoolAutopilot):
            if action == "empty_bin" and self.mode == "MANUAL" and not any(
                (self.throttle, self.yaw_rate, self.conveyor)
            ):
                self.autopilot.mission.empty()
                return
            if action == "return_home" and self.mode == "AUTO":
                self.autopilot.request_home = True
                return
            if action == "zero_gyro" and self.mode == "AUTO":
                return

        if action == "zero_gyro":
            self.ev3_client.set_command(gyro_reset=True)
            return

        requested_mode = data.get("mode")
        if requested_mode == "AUTO" and any(
            abs(float(data.get(key, 0))) > 0.01 for key in ("throttle", "yaw_rate", "conveyor")
        ):
            requested_mode = "MANUAL"
        if requested_mode == "AUTO":
            self._set_mode("AUTO")
            self._push_to_ev3()
            return
        if requested_mode == "MANUAL":
            self._set_mode("MANUAL", clear_actuators=True)

        # Priority 1 subsumption: non-trivial manual drive/actuator input overrides AUTO immediately.
        if self.mode == "AUTO":
            has_manual_override = (
                ("throttle" in data and abs(float(data["throttle"])) > 0.01)
                or ("yaw_rate" in data and abs(float(data["yaw_rate"])) > 0.01)
                or ("conveyor" in data and int(data["conveyor"]) != 0)
            )
            if has_manual_override:
                self._set_mode("MANUAL", clear_actuators=True)

        if self.mode == "MANUAL":
            if "conveyor" in data and not self.estop_latched:
                self.conveyor = max(-1, min(1, int(data["conveyor"])))

            if "conveyor_speed" in data:
                self.conveyor_speed = max(0.20, min(1.0, float(data["conveyor_speed"])))

            if "throttle" in data and not self.estop_latched:
                self.throttle = max(-1.0, min(1.0, float(data["throttle"])))

            if "yaw_rate" in data and not self.estop_latched:
                self.yaw_rate = max(-1.0, min(1.0, float(data["yaw_rate"])))

        self._push_to_ev3()

    def evaluate_watchdog(self, now: Optional[float] = None) -> None:
        t = time.monotonic() if now is None else now
        hb_age = (t - self.last_operator_hb) if self.last_operator_hb > 0 else 999.0
        if hb_age > config.OPERATOR_WATCHDOG_S:
            if not self.watchdog_halted:
                self.watchdog_halted = True
            if self.mode == "AUTO":
                if isinstance(self.autopilot, PoolAutopilot):
                    self.estop_latched = True
                self._set_mode("MANUAL", clear_actuators=True)
            self.throttle = 0.0
            self.yaw_rate = 0.0
            self.conveyor = 0
        else:
            self.watchdog_halted = False

        self._push_to_ev3()

    def step_autopilot(self, now: Optional[float] = None) -> None:
        """Advance the autonomous controller at 10 Hz when AUTO is active and safe."""
        if self.mode != "AUTO" or self.estop_latched or self.watchdog_halted:
            return
        t = time.monotonic() if now is None else now
        dt = 0.1 if self._last_auto_step == 0.0 else max(0.01, min(0.5, t - self._last_auto_step))
        self._last_auto_step = t

        try:
            telemetry = dict(self.ev3_client.get_telemetry())
            if telemetry.get("wifi_rssi") is None:
                rssi = self._get_wifi_rssi(t)
                if rssi is not None:
                    telemetry["wifi_rssi"] = rssi
            cmd = self.autopilot.step(
                frame_jpeg=self.camera.get_latest_jpeg(),
                telemetry=telemetry,
                dt=dt,
            )
            self.throttle = max(-1.0, min(1.0, float(cmd.throttle)))
            self.yaw_rate = max(-1.0, min(1.0, float(cmd.yaw_rate)))
            self.conveyor = max(-1, min(1, int(cmd.conveyor)))
            self.conveyor_speed = max(0.20, min(1.0, float(cmd.conveyor_speed)))
            self.autopilot.fsm_state = cmd.fsm_state
            self.autopilot.status_text = cmd.status_text
            if isinstance(self.autopilot, PoolAutopilot):
                self.ev3_client.renew_autonomy()
            self._push_to_ev3()
        except Exception as exc:
            if isinstance(self.autopilot, PoolAutopilot):
                self.estop_latched = True
            self.auto_error = f"Autopilot error: {exc}"
            self._set_mode("MANUAL", clear_actuators=True)
            if isinstance(self.autopilot, PoolAutopilot):
                self.autopilot.fsm_state = "FAIL_SAFE_HALT"
                self.autopilot.status_text = self.auto_error
            self._push_to_ev3()

    def _push_to_ev3(self) -> None:
        if self.estop_latched or self.watchdog_halted:
            self.ev3_client.set_command(
                mode="HALT",
                throttle=0.0,
                yaw_rate=0.0,
                conveyor=0,
                conveyor_speed=self.conveyor_speed,
            )
        else:
            self.ev3_client.set_command(
                mode=self.mode,
                throttle=self.throttle,
                yaw_rate=self.yaw_rate,
                conveyor=self.conveyor,
                conveyor_speed=self.conveyor_speed,
            )

    def snapshot(self) -> Dict[str, Any]:
        ev3 = dict(self.ev3_client.get_telemetry())
        if ev3.get("wifi_rssi") is None:
            rssi = self._get_wifi_rssi()
            if rssi is not None:
                ev3["wifi_rssi"] = rssi
        hb_age = (time.monotonic() - self.last_operator_hb) if self.last_operator_hb > 0 else 999.0
        effective_state = (
            "E-STOP"
            if self.estop_latched
            else ("WATCHDOG HALT" if self.watchdog_halted else self.mode)
        )
        frame_age_s = round(self.camera.get_frame_age_s(), 2)
        if hasattr(self.camera, "get_info"):
            camera_info = self.camera.get_info()
        else:
            camera_info = {
                "source": "raspberry_pi_ai_camera",
                "backend": "picamera2-imx500",
                "model": config.CAMERA_MODEL,
                "camera_num": None,
                "rpk_loaded": False,
                "rpk_name": None,
                "width": config.FRAME_WIDTH,
                "height": config.FRAME_HEIGHT,
                "rotation": config.CAMERA_ROTATION,
                "ready": bool(self.camera.get_latest_jpeg()) and frame_age_s <= 1.0,
                "error": None,
            }
        return {
            "state": effective_state,
            "mode": self.mode,
            "estop_latched": self.estop_latched,
            "watchdog_halted": self.watchdog_halted,
            "operator_hb_age_s": round(hb_age, 2),
            "cmd": {
                "throttle": round(self.throttle, 2),
                "yaw_rate": round(self.yaw_rate, 2),
                "conveyor": self.conveyor,
                "conveyor_speed": round(self.conveyor_speed, 2),
            },
            "ai": {**self.autopilot.get_status(), "error": self.auto_error},
            "ev3": ev3,
            "camera": camera_info,
            "recorder": self.recorder.get_status(),
            "disk": self.recorder.get_disk_info(),
            "frame_age_s": frame_age_s,
        }


def create_app(
    *,
    datasets_dir: Optional[Path] = None,
    ev3_host: Optional[str] = None,
    ev3_port: Optional[int] = None,
    min_free_gb: Optional[float] = None,
    camera: Optional[CameraService] = None,
    autopilot: Optional[AutopilotController] = None,
) -> FastAPI:
    host = config.EV3_HOST if ev3_host is None else ev3_host
    port = config.EV3_PORT if ev3_port is None else ev3_port

    ev3_client = EV3Client(host=host, port=port)
    cam_service = camera if camera is not None else CameraService()
    deployment = os.getenv("BOAT_AI", "off")
    vision = None
    if autopilot is None and deployment != "off":
        from .vision import Perception
        if not config.IMX500_RPK_PATH or (config.FRAME_WIDTH,config.FRAME_HEIGHT) != (640,480):
            raise ValueError("Need IMX500_RPK_PATH and upright 640x480 stream")
        vision = Perception(cam_service, os.environ["WATER_ONNX"], os.environ["BOAT_PROFILE"])
        autopilot = PoolAutopilot(vision, deployment)
    recorder = ClipRecorder(
        camera=cam_service,
        datasets_dir=datasets_dir or config.DATASETS_DIR,
        capture_fps=config.CAPTURE_FPS,
        min_free_gb=config.MIN_FREE_DISK_GB if min_free_gb is None else min_free_gb,
    )
    runtime = BoatRuntimeState(
        ev3_client=ev3_client,
        camera=cam_service,
        recorder=recorder,
        autopilot=autopilot,
    )

    def _state_for_rec() -> Dict[str, Any]:
        ev3 = ev3_client.get_telemetry()
        return {
            "throttle": runtime.throttle if not (runtime.estop_latched or runtime.watchdog_halted) else 0.0,
            "gyro_yaw_deg": ev3.get("gyro_yaw_deg", 0.0),
            "conveyor_rpm": ev3.get("conveyor_rpm", 0.0),
        }

    recorder.set_state_provider(_state_for_rec)

    clients: Set[WebSocket] = set()

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        cam_service.start()
        ev3_client.start()
        if vision:
            vision.thread.start()

        async def _watchdog_and_broadcast() -> None:
            while True:
                tick = time.monotonic()
                runtime.evaluate_watchdog()
                runtime.step_autopilot()
                if clients:
                    msg = json.dumps({"type": "telemetry", "payload": runtime.snapshot()})
                    dead = []
                    for ws in list(clients):
                        try:
                            await asyncio.wait_for(ws.send_text(msg),timeout=.05)
                        except Exception:
                            dead.append(ws)
                    for ws in dead:
                        clients.discard(ws)
                await asyncio.sleep(max(0.,tick+.1-time.monotonic()))

        task = asyncio.create_task(_watchdog_and_broadcast())
        app_instance.state.runtime = runtime
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            runtime.estop_latched = True
            runtime._push_to_ev3()
            if vision:
                vision.stop.set()
                vision.thread.join(timeout=1.)
            recorder.stop_clip()
            cam_service.stop()
            ev3_client.stop()

    app = FastAPI(title="Waste Drone Boat — Phase 1", lifespan=lifespan)
    app.state.runtime = runtime
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    async def health() -> JSONResponse:
        return JSONResponse(runtime.snapshot())

    @app.get("/api/snapshot")
    async def snapshot_jpeg() -> Response:
        frame = cam_service.get_latest_jpeg()
        if not frame:
            raise HTTPException(status_code=503, detail="Camera frame not ready yet.")
        return Response(content=frame, media_type="image/jpeg")

    @app.get("/video_feed")
    async def video_feed() -> StreamingResponse:
        async def _gen():
            while True:
                frame = cam_service.get_latest_jpeg()
                if frame:
                    yield (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                    )
                await asyncio.sleep(1.0 / 12.0)

        return StreamingResponse(_gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.websocket("/ws/control")
    async def ws_control(websocket: WebSocket) -> None:
        await websocket.accept()
        clients.add(websocket)
        runtime.register_heartbeat()
        try:
            await websocket.send_text(json.dumps({"type": "telemetry", "payload": runtime.snapshot()}))
            while True:
                raw = await websocket.receive_text()
                data = json.loads(raw)
                if data.get("type") == "ping":
                    runtime.register_heartbeat()
                    await websocket.send_text(
                        json.dumps({"type": "pong", "client_ts": data.get("client_ts")})
                    )
                    continue
                runtime.apply_control(data)
                await websocket.send_text(json.dumps({"type": "telemetry", "payload": runtime.snapshot()}))
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(websocket)

    @app.get("/api/clips")
    async def list_clips() -> JSONResponse:
        return JSONResponse(
            {
                "clips": recorder.list_clips(),
                "recorder": recorder.get_status(),
                "disk": recorder.get_disk_info(),
            }
        )

    @app.post("/api/clips/start")
    async def start_clip(req: StartClipRequest) -> JSONResponse:
        try:
            status = recorder.start_clip(req.domain, req.scenario)
            return JSONResponse({"status": status, "disk": recorder.get_disk_info()})
        except OSError as exc:
            raise HTTPException(status_code=507, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/clips/stop")
    async def stop_clip() -> JSONResponse:
        summary = recorder.stop_clip()
        return JSONResponse(
            {
                "stopped": summary,
                "recorder": recorder.get_status(),
                "clips": recorder.list_clips(),
                "disk": recorder.get_disk_info(),
            }
        )

    @app.get("/api/clips/download-all")
    async def download_all_clips() -> Response:
        data = recorder.build_zip_bytes(clip_id=None)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="waste-drone-boat-all-clips.zip"'},
        )

    @app.get("/api/clips/{clip_id}/download")
    async def download_clip(clip_id: str) -> Response:
        try:
            data = recorder.build_zip_bytes(clip_id=clip_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{clip_id}.zip"'},
        )

    @app.delete("/api/clips/{clip_id}")
    async def delete_clip(clip_id: str) -> JSONResponse:
        try:
            recorder.delete_clip(clip_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse(
            {
                "deleted": clip_id,
                "clips": recorder.list_clips(),
                "disk": recorder.get_disk_info(),
            }
        )

    return app


app = create_app()
