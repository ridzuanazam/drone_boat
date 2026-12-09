"""Automated Phase 1 tests for EV3 50 Hz controller, FastAPI server, 1.5s watchdog, and Clip Recorder."""

from __future__ import annotations

import ast
import io
import json
import sys
import time
import types
import zipfile
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from ev3.ev3_daemon import (
    EV3Controller,
    Ev3DevHardwareBackend,
    HardwareBackend,
    MAX_CONVEYOR_RPM,
    MAX_THRUST_RPM,
    PAN_HOME_SPEED_PCT,
    PAN_MAX_DEG,
    PAN_MIN_DEG,
    PAN_RAMP_MS,
    PAN_TURN_SPEED_PCT,
    clamp,
)
from pi5.autopilot import AutoCommand, AutopilotController
from pi5.camera_recorder import CameraService, resolve_imx500_camera_num
from pi5.server import create_app


class FakeEV3Backend(HardwareBackend):
    """Test-only EV3 hardware stub for deterministic unit testing."""

    def __init__(self) -> None:
        self._left_duty = 0.0
        self._right_duty = 0.0
        self._conv_duty = 0.0
        self._pan_deg = 0.0
        self._pan_target_deg = 0.0
        self._gyro_yaw_deg = 0.0
        self._gyro_rate_dps = 0.0
        self.conveyor_stalled = False

    def home_pan_turret(self) -> bool:
        self._pan_deg = 0.0
        return True

    def current_pan_deg(self) -> float:
        return self._pan_deg

    def reset_gyro(self) -> None:
        self._gyro_yaw_deg = 0.0

    def stop_all(self) -> None:
        self._left_duty = 0.0
        self._right_duty = 0.0
        self._conv_duty = 0.0

    def write_actuators(
        self, left_duty: float, right_duty: float, conv_duty: float, pan_target_deg: float
    ) -> None:
        self._left_duty = clamp(left_duty, -1.0, 1.0)
        self._right_duty = clamp(right_duty, -1.0, 1.0)
        self._conv_duty = clamp(conv_duty, -1.0, 1.0)
        self._pan_target_deg = clamp(pan_target_deg, PAN_MIN_DEG, PAN_MAX_DEG)
        self._pan_deg = self._pan_target_deg

    def read_sensors(self, dt: float) -> Dict[str, float]:
        return {
            "gyro_yaw_deg": self._gyro_yaw_deg,
            "gyro_rate_dps": self._gyro_rate_dps,
            "left_rpm": self._left_duty * MAX_THRUST_RPM,
            "right_rpm": self._right_duty * MAX_THRUST_RPM,
            "conveyor_rpm": 0.0 if self.conveyor_stalled else self._conv_duty * MAX_CONVEYOR_RPM,
            "pan_deg": self._pan_deg,
            "battery_v": 7.95,
        }


class FakeCameraService:
    """Test-only camera stub returning valid 64x48 JPEG bytes."""

    def __init__(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (24, 96, 108)).save(buf, format="JPEG")
        self._jpeg = buf.getvalue()

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def get_latest_jpeg(self) -> bytes:
        return self._jpeg

    def get_frame_age_s(self) -> float:
        return 0.05

    def get_info(self) -> Dict[str, Any]:
        return {
            "source": "raspberry_pi_ai_camera",
            "backend": "picamera2-imx500",
            "model": "imx500",
            "camera_num": 0,
            "rpk_loaded": False,
            "rpk_name": None,
            "width": 64,
            "height": 48,
            "ready": True,
            "error": None,
        }


def test_ev3_slew_rate_pan_clamp_and_watchdog() -> None:
    backend = FakeEV3Backend()
    ctrl = EV3Controller(backend=backend, drift_check_window_s=0.2)

    for i in range(15):
        tel = ctrl.step(dt=0.02, now=1.0 + i * 0.02)
    assert tel.gyro_drift_ok is True
    assert tel.pan_homed is True
    assert tel.watchdog_tripped is True

    ctrl.handle_packet(
        {"seq": 1, "mode": "MANUAL", "throttle": 1.0, "yaw_rate": 0.0, "conveyor": 1, "pan_deg": 999.0},
        now=2.0,
    )
    tel1 = ctrl.step(dt=0.02, now=2.02)
    assert tel1.watchdog_tripped is False
    assert backend._left_duty <= 0.031
    assert backend._pan_target_deg == PAN_MAX_DEG

    ctrl.handle_packet({"seq": 2, "mode": "MANUAL", "throttle": 0.0, "yaw_rate": 0.0, "pan_deg": 45.0}, now=2.04)
    ctrl.step(dt=0.02, now=2.06)
    assert backend._pan_target_deg == 0.0

    ctrl.handle_packet({"seq": 3, "mode": "MANUAL", "throttle": 0.0, "yaw_rate": 0.0, "pan_deg": -200.0}, now=2.08)
    ctrl.step(dt=0.02, now=2.10)
    assert backend._pan_target_deg == PAN_MIN_DEG == 0.0

    tel_stale = ctrl.step(dt=0.02, now=3.10)
    assert tel_stale.watchdog_tripped is True
    assert backend._left_duty == 0.0
    assert backend._right_duty == 0.0


def test_ev3_conveyor_jam_reverse_reflex() -> None:
    backend = FakeEV3Backend()
    backend.conveyor_stalled = True
    ctrl = EV3Controller(backend=backend, drift_check_window_s=0.2)
    ctrl.handle_packet({"seq": 1, "mode": "MANUAL", "throttle": 0.0, "yaw_rate": 0.0, "conveyor": 1}, now=1.0)

    t = 1.0
    saw_reverse = False
    for _ in range(50):
        t += 0.02
        ctrl.handle_packet({"seq": 2, "mode": "MANUAL", "conveyor": 1}, now=t)
        ctrl.step(dt=0.02, now=t)
        if backend._conv_duty < -0.1:
            saw_reverse = True
            break
    assert saw_reverse is True


def test_ev3_gyro_heading_hold_when_straight() -> None:
    backend = FakeEV3Backend()
    ctrl = EV3Controller(backend=backend, drift_check_window_s=0.2)
    backend._gyro_yaw_deg = 12.0
    t = 1.0
    for i in range(25):
        t += 0.02
        ctrl.handle_packet({"seq": i + 1, "mode": "MANUAL", "throttle": 0.5, "yaw_rate": 0.0}, now=t)
        ctrl.step(dt=0.02, now=t)
    backend._gyro_yaw_deg = 22.0
    t += 0.02
    ctrl.handle_packet({"seq": 30, "mode": "MANUAL", "throttle": 0.5, "yaw_rate": 0.0}, now=t)
    ctrl.step(dt=0.02, now=t)
    assert backend._left_duty < backend._right_duty


def test_server_endpoints_ws_estop_and_clips(tmp_path: Path) -> None:
    app = create_app(
        datasets_dir=tmp_path,
        ev3_host="127.0.0.1",
        ev3_port=5999,
        min_free_gb=0.01,
        camera=FakeCameraService(),  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "Waste Drone Boat" in r_idx.text
        assert "Raspberry Pi AI Camera (IMX500)" in r_idx.text

        r_health = client.get("/api/health")
        assert r_health.status_code == 200
        health_json = r_health.json()
        assert "sim_mode" not in health_json
        assert health_json["camera"]["source"] == "raspberry_pi_ai_camera"
        assert health_json["camera"]["model"] == "imx500"

        r_snap = client.get("/api/snapshot")
        assert r_snap.status_code == 200
        assert r_snap.headers["content-type"] == "image/jpeg"
        assert r_snap.content[:2] == b"\xff\xd8"

        with client.websocket_connect("/ws/control") as ws:
            hello = json.loads(ws.receive_text())
            assert hello["type"] == "telemetry"

            ws.send_text(json.dumps({"throttle": 0.6, "yaw_rate": -0.2, "conveyor": 1, "pan_deg": 45}))
            msg = json.loads(ws.receive_text())
            assert msg["payload"]["cmd"]["throttle"] == 0.6
            assert msg["payload"]["cmd"]["pan_deg"] == 0.0

            ws.send_text(json.dumps({"pan_deg": 180}))
            msg_back = json.loads(ws.receive_text())
            assert msg_back["payload"]["cmd"]["pan_deg"] == 180.0

            ws.send_text(json.dumps({"action": "estop"}))
            estop_msg = json.loads(ws.receive_text())
            assert estop_msg["payload"]["state"] == "E-STOP"
            assert estop_msg["payload"]["cmd"]["throttle"] == 0.0

            ws.send_text(json.dumps({"action": "reset_estop"}))
            reset_msg = json.loads(ws.receive_text())
            assert reset_msg["payload"]["estop_latched"] is False

        r_start = client.post("/api/clips/start", json={"domain": "LAKE", "scenario": "TRASH"})
        assert r_start.status_code == 200
        time.sleep(0.95)
        r_stop = client.post("/api/clips/stop")
        assert r_stop.status_code == 200
        stopped = r_stop.json()["stopped"]
        assert stopped is not None
        clip_id = stopped["clip_id"]
        assert stopped["frame_count"] >= 2

        clip_dir = tmp_path / clip_id
        assert (clip_dir / "metadata.json").exists()
        meta = json.loads((clip_dir / "metadata.json").read_text(encoding="utf-8"))
        assert meta["domain"] == "LAKE"
        assert meta["scenario"] == "TRASH"
        assert len(meta["frames"]) >= 2

        r_zip = client.get(f"/api/clips/{clip_id}/download")
        assert r_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(r_zip.content), "r") as zf:
            names = zf.namelist()
            assert f"{clip_id}/metadata.json" in names
            assert any(n.endswith("frame_0001.jpg") for n in names)

        r_bad = client.delete("/api/clips/..%5Cevil")
        assert r_bad.status_code in (400, 404)

        r_del = client.delete(f"/api/clips/{clip_id}")
        assert r_del.status_code == 200
        assert not clip_dir.exists()


def test_operator_watchdog_halts_stale_heartbeat(tmp_path: Path) -> None:
    app = create_app(
        datasets_dir=tmp_path,
        ev3_host="127.0.0.1",
        ev3_port=5998,
        min_free_gb=0.01,
        camera=FakeCameraService(),  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        runtime = app.state.runtime
        runtime.apply_control({"throttle": 0.7, "yaw_rate": 0.2, "conveyor": 1}, now=10.0)
        runtime.evaluate_watchdog(now=10.5)
        assert runtime.watchdog_halted is False
        assert runtime.throttle == 0.7

        runtime.evaluate_watchdog(now=11.7)
        assert runtime.watchdog_halted is True
        assert runtime.throttle == 0.0
        assert runtime.conveyor == 0


def test_low_disk_refuses_recording(tmp_path: Path) -> None:
    app = create_app(
        datasets_dir=tmp_path,
        ev3_host="127.0.0.1",
        ev3_port=5997,
        min_free_gb=999999.0,
        camera=FakeCameraService(),  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        r = client.post("/api/clips/start", json={"domain": "POOL", "scenario": "EMPTY"})
        assert r.status_code == 507


class StubAutopilot(AutopilotController):
    """Test-only stub verifying future Phase 2/3 AI model integration."""

    model_loaded = True
    model_name = "stub-ai-v1"

    def __init__(self) -> None:
        self.entered = 0
        self.exited = 0
        self.raise_on_step = False

    def on_enter_auto(self) -> None:
        self.entered += 1

    def on_exit_auto(self) -> None:
        self.exited += 1

    def step(self, frame_jpeg, telemetry, dt: float) -> AutoCommand:
        if self.raise_on_step:
            raise RuntimeError("inference failure")
        return AutoCommand(
            throttle=0.35,
            yaw_rate=-0.15,
            conveyor=1,
            pan_deg=180.0,
            fsm_state="APPROACH",
            status_text="Tracking target",
        )


def test_manual_auto_toggle_autopilot_hook_and_overrides(tmp_path: Path) -> None:
    app_default = create_app(
        datasets_dir=tmp_path / "default",
        ev3_host="127.0.0.1",
        ev3_port=5996,
        min_free_gb=0.01,
        camera=FakeCameraService(),  # type: ignore[arg-type]
    )
    with TestClient(app_default) as client:
        with client.websocket_connect("/ws/control") as ws:
            ws.receive_text()
            ws.send_text(json.dumps({"mode": "AUTO"}))
            auto_msg = json.loads(ws.receive_text())["payload"]
            assert auto_msg["state"] == "AUTO"
            assert auto_msg["mode"] == "AUTO"
            assert auto_msg["ai"]["model_loaded"] is False
            assert auto_msg["ai"]["fsm_state"] == "STANDBY"
            app_default.state.runtime.step_autopilot(now=5.0)
            assert app_default.state.runtime.throttle == 0.0

    stub = StubAutopilot()
    app_ai = create_app(
        datasets_dir=tmp_path / "ai",
        ev3_host="127.0.0.1",
        ev3_port=5995,
        min_free_gb=0.01,
        camera=FakeCameraService(),  # type: ignore[arg-type]
        autopilot=stub,
    )
    with TestClient(app_ai) as client:
        rt = app_ai.state.runtime
        with client.websocket_connect("/ws/control") as ws:
            ws.receive_text()
            ws.send_text(json.dumps({"mode": "AUTO"}))
            msg = json.loads(ws.receive_text())["payload"]
            assert msg["mode"] == "AUTO"
            assert stub.entered == 1

            rt.step_autopilot(now=2.0)
            snap = rt.snapshot()
            assert snap["cmd"]["throttle"] == 0.35
            assert snap["cmd"]["yaw_rate"] == -0.15
            assert snap["cmd"]["conveyor"] == 1
            assert snap["cmd"]["pan_deg"] == 180.0
            assert snap["ai"]["model_loaded"] is True
            assert snap["ai"]["fsm_state"] == "APPROACH"

            # Priority 1 manual input preempts AUTO back to MANUAL immediately
            ws.send_text(json.dumps({"throttle": 0.5}))
            ovr = json.loads(ws.receive_text())["payload"]
            assert ovr["mode"] == "MANUAL"
            assert ovr["state"] == "MANUAL"
            assert ovr["cmd"]["throttle"] == 0.5
            assert stub.exited == 1

            # E-STOP while AUTO drops to MANUAL and blocks re-entering AUTO while latched
            ws.send_text(json.dumps({"mode": "AUTO"}))
            json.loads(ws.receive_text())
            ws.send_text(json.dumps({"action": "estop"}))
            estop_snap = json.loads(ws.receive_text())["payload"]
            assert estop_snap["state"] == "E-STOP"
            assert estop_snap["mode"] == "MANUAL"

            ws.send_text(json.dumps({"mode": "AUTO"}))
            blocked = json.loads(ws.receive_text())["payload"]
            assert blocked["state"] == "E-STOP"
            assert blocked["mode"] == "MANUAL"

            ws.send_text(json.dumps({"action": "reset_estop"}))
            reset = json.loads(ws.receive_text())["payload"]
            assert reset["estop_latched"] is False
            assert reset["mode"] == "MANUAL"


def test_watchdog_and_autopilot_error_fail_safe_to_manual(tmp_path: Path) -> None:
    stub = StubAutopilot()
    app = create_app(
        datasets_dir=tmp_path,
        ev3_host="127.0.0.1",
        ev3_port=5994,
        min_free_gb=0.01,
        camera=FakeCameraService(),  # type: ignore[arg-type]
        autopilot=stub,
    )
    with TestClient(app):
        rt = app.state.runtime
        t0 = time.monotonic()
        rt.apply_control({"mode": "AUTO"}, now=t0)
        assert rt.mode == "AUTO"

        # Watchdog expiry drops AUTO -> MANUAL and halts outputs
        rt.evaluate_watchdog(now=t0 + 2.0)
        assert rt.watchdog_halted is True
        assert rt.mode == "MANUAL"

        # Recover heartbeat and enter AUTO cleanly, then simulate inference exception
        rt.apply_control({"mode": "AUTO"}, now=t0 + 2.1)
        rt.evaluate_watchdog(now=t0 + 2.2)
        assert rt.mode == "AUTO"

        stub.raise_on_step = True
        rt.step_autopilot(now=t0 + 2.3)
        snap = rt.snapshot()
        assert snap["mode"] == "MANUAL"
        assert snap["cmd"]["throttle"] == 0.0
        assert snap["cmd"]["conveyor"] == 0
        assert snap["ai"]["error"] is not None
        assert "inference failure" in snap["ai"]["error"]


def test_resolve_imx500_camera_num_selects_imx500_and_rejects_webcam() -> None:
    cam_num, model = resolve_imx500_camera_num(
        [
            {"Num": 0, "Model": "uvcvideo"},
            {"Num": 1, "Model": "imx500"},
        ]
    )
    assert cam_num == 1
    assert model == "imx500"

    assert resolve_imx500_camera_num(
        [{"Num": 0, "Model": "uvcvideo"}, {"Num": 2, "Model": "imx500"}],
        explicit_num=2,
    ) == (2, "imx500")

    with pytest.raises(RuntimeError, match="Refusing to fall back to a USB/laptop webcam"):
        resolve_imx500_camera_num([{"Num": 0, "Model": "uvcvideo"}])

    with pytest.raises(RuntimeError, match="No Picamera2/libcamera CSI camera detected"):
        resolve_imx500_camera_num([])


def test_camera_service_imx500_raw_mode_bgr888_rgb_fidelity(monkeypatch: pytest.MonkeyPatch) -> None:
    events: List[str] = []
    red_rgb = np.zeros((48, 64, 3), dtype=np.uint8)
    red_rgb[:, :, 0] = 255  # Pure red in [R, G, B]

    class FakeRequest:
        def __init__(self) -> None:
            self.released = False

        def make_array(self, name: str) -> np.ndarray:
            assert name == "main"
            return red_rgb

        def get_metadata(self) -> Dict[str, Any]:
            return {"SensorTimestamp": 123456}

        def release(self) -> None:
            self.released = True
            events.append("request.release")

    requests_made: List[FakeRequest] = []

    class FakePicamera2:
        last_instance: Any = None

        def __init__(self, camera_num: int = 0) -> None:
            self.camera_num = camera_num
            self.configured_cfg: Any = None
            self.stopped = False
            self.closed = False
            FakePicamera2.last_instance = self
            events.append(f"Picamera2({camera_num})")

        @staticmethod
        def global_camera_info() -> List[Dict[str, Any]]:
            return [{"Num": 0, "Model": "uvcvideo"}, {"Num": 1, "Model": "imx500"}]

        def create_video_configuration(self, **kwargs: Any) -> Dict[str, Any]:
            return kwargs

        def configure(self, cfg: Dict[str, Any]) -> None:
            self.configured_cfg = cfg

        def start(self) -> None:
            events.append("picam2.start")

        def stop(self) -> None:
            self.stopped = True
            events.append("picam2.stop")

        def close(self) -> None:
            self.closed = True
            events.append("picam2.close")

        def capture_request(self) -> FakeRequest:
            req = FakeRequest()
            requests_made.append(req)
            return req

    fake_picamera2_mod = types.ModuleType("picamera2")
    fake_picamera2_mod.Picamera2 = FakePicamera2  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "picamera2", fake_picamera2_mod)

    cam = CameraService(width=64, height=48, fps=30.0)
    cam.start()
    try:
        deadline = time.monotonic() + 2.0
        while not cam.get_latest_jpeg() and time.monotonic() < deadline:
            time.sleep(0.02)

        jpeg = cam.get_latest_jpeg()
        assert jpeg[:2] == b"\xff\xd8"
        decoded = np.array(Image.open(io.BytesIO(jpeg)))
        assert decoded.shape == (48, 64, 3)
        # Verify BGR888 -> PIL mode="RGB" preserved pure red (no R/B channel swap)
        assert decoded[24, 32, 0] > 200
        assert decoded[24, 32, 2] < 50

        picam = FakePicamera2.last_instance
        assert picam.camera_num == 1
        assert picam.configured_cfg["main"]["format"] == "BGR888"
        assert cam.get_latest_metadata()["SensorTimestamp"] == 123456
        info = cam.get_info()
        assert info["source"] == "raspberry_pi_ai_camera"
        assert info["camera_num"] == 1
        assert info["rpk_loaded"] is False
        assert info["ready"] is True
        assert requests_made and all(r.released for r in requests_made)
    finally:
        cam.stop()

    assert FakePicamera2.last_instance.stopped is True
    assert FakePicamera2.last_instance.closed is True


def test_camera_service_imx500_rpk_init_order_and_outputs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rpk_file = tmp_path / "network.rpk"
    rpk_file.write_bytes(b"fake-rpk")

    init_order: List[str] = []
    frame_rgb = np.full((48, 64, 3), 120, dtype=np.uint8)

    class FakeIMX500:
        def __init__(self, network_file: str) -> None:
            init_order.append(f"IMX500({network_file})")
            self.camera_num = 1

        def get_outputs(self, metadata: Dict[str, Any]) -> Any:
            return {"boxes": [[0.1, 0.2, 0.4, 0.5]], "ts": metadata.get("ts")}

    class FakeRequest:
        def make_array(self, name: str) -> np.ndarray:
            return frame_rgb

        def get_metadata(self) -> Dict[str, Any]:
            return {"ts": 99}

        def release(self) -> None:
            pass

    class FakePicamera2:
        def __init__(self, camera_num: int = 0) -> None:
            init_order.append(f"Picamera2({camera_num})")

        def create_video_configuration(self, **kwargs: Any) -> Dict[str, Any]:
            return kwargs

        def configure(self, cfg: Dict[str, Any]) -> None:
            pass

        def start(self) -> None:
            pass

        def stop(self) -> None:
            pass

        def close(self) -> None:
            pass

        def capture_request(self) -> FakeRequest:
            return FakeRequest()

    fake_picamera2_mod = types.ModuleType("picamera2")
    fake_picamera2_mod.Picamera2 = FakePicamera2  # type: ignore[attr-defined]
    fake_devices_mod = types.ModuleType("picamera2.devices")
    fake_devices_mod.IMX500 = FakeIMX500  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "picamera2", fake_picamera2_mod)
    monkeypatch.setitem(sys.modules, "picamera2.devices", fake_devices_mod)

    missing_cam = CameraService(rpk_path=str(tmp_path / "missing.rpk"))
    with pytest.raises(FileNotFoundError):
        missing_cam.start()

    cam = CameraService(width=64, height=48, fps=30.0, rpk_path=str(rpk_file))
    cam.start()
    try:
        deadline = time.monotonic() + 2.0
        while cam.get_latest_outputs() is None and time.monotonic() < deadline:
            time.sleep(0.02)

        assert init_order[0].startswith("IMX500(")
        assert init_order[1] == "Picamera2(1)"
        outputs = cam.get_latest_outputs()
        assert outputs == {"boxes": [[0.1, 0.2, 0.4, 0.5]], "ts": 99}
        info = cam.get_info()
        assert info["rpk_loaded"] is True
        assert info["rpk_name"] == "network.rpk"
        assert info["camera_num"] == 1
    finally:
        cam.stop()


def test_ev3_hardware_backend_port_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeLargeMotor:
        def __init__(self, address: str) -> None:
            self.port = address
            self.stop_action = None
            self.duty_cycle_sp = 0

        def run_direct(self) -> None:
            pass

        def stop(self) -> None:
            pass

    class FakeMediumMotor:
        def __init__(self, address: str) -> None:
            self.port = address
            self.stop_action = None
            self.ramp_up_sp = 0
            self.ramp_down_sp = 0
            self.position = 0
            self.last_on_speed = None
            self.last_on_to_pos = None

        def on(self, speed: float) -> None:
            self.last_on_speed = speed

        def stop(self) -> None:
            pass

        def on_to_position(self, speed: float, position: int, brake: bool = True, block: bool = False) -> None:
            self.last_on_to_pos = (speed, position, brake, block)

    class FakeGyroSensor:
        def __init__(self, address: str) -> None:
            self.port = address

    class FakePowerSupply:
        pass

    ev3dev2_mod = types.ModuleType("ev3dev2")
    motor_mod = types.ModuleType("ev3dev2.motor")
    motor_mod.LargeMotor = FakeLargeMotor  # type: ignore[attr-defined]
    motor_mod.MediumMotor = FakeMediumMotor  # type: ignore[attr-defined]
    motor_mod.OUTPUT_A = "outA"  # type: ignore[attr-defined]
    motor_mod.OUTPUT_B = "outB"  # type: ignore[attr-defined]
    motor_mod.OUTPUT_C = "outC"  # type: ignore[attr-defined]
    motor_mod.OUTPUT_D = "outD"  # type: ignore[attr-defined]

    power_mod = types.ModuleType("ev3dev2.power")
    power_mod.PowerSupply = FakePowerSupply  # type: ignore[attr-defined]

    sensor_mod = types.ModuleType("ev3dev2.sensor")
    sensor_mod.INPUT_1 = "in1"  # type: ignore[attr-defined]

    lego_mod = types.ModuleType("ev3dev2.sensor.lego")
    lego_mod.GyroSensor = FakeGyroSensor  # type: ignore[attr-defined]

    monkeypatch.setitem(sys.modules, "ev3dev2", ev3dev2_mod)
    monkeypatch.setitem(sys.modules, "ev3dev2.motor", motor_mod)
    monkeypatch.setitem(sys.modules, "ev3dev2.power", power_mod)
    monkeypatch.setitem(sys.modules, "ev3dev2.sensor", sensor_mod)
    monkeypatch.setitem(sys.modules, "ev3dev2.sensor.lego", lego_mod)

    backend = Ev3DevHardwareBackend()
    assert isinstance(backend.right_motor, FakeLargeMotor)
    assert backend.right_motor.port == "outA"
    assert isinstance(backend.left_motor, FakeLargeMotor)
    assert backend.left_motor.port == "outD"
    assert isinstance(backend.conv_motor, FakeLargeMotor)
    assert backend.conv_motor.port == "outB"
    assert isinstance(backend.pan_motor, FakeMediumMotor)
    assert backend.pan_motor.port == "outC"
    assert isinstance(backend.gyro, FakeGyroSensor)
    assert backend.gyro.port == "in1"

    assert backend.right_motor.stop_action == "brake"
    assert backend.left_motor.stop_action == "brake"
    assert backend.conv_motor.stop_action == "brake"
    assert backend.pan_motor.stop_action == "hold"
    assert backend.pan_motor.ramp_up_sp == PAN_RAMP_MS
    assert backend.pan_motor.ramp_down_sp == PAN_RAMP_MS

    monkeypatch.setattr("ev3.ev3_daemon.time.sleep", lambda _s: None)
    assert PAN_HOME_SPEED_PCT <= 12
    assert PAN_TURN_SPEED_PCT <= 10
    assert backend.home_pan_turret() is True
    assert backend.pan_motor.last_on_speed == -PAN_HOME_SPEED_PCT
    backend.write_actuators(0.0, 0.0, 0.0, 180.0)
    assert backend.pan_motor.last_on_to_pos == (PAN_TURN_SPEED_PCT, 180, True, False)


def test_ev3_daemon_python35_compatible() -> None:
    src = (PROJECT_ROOT / "ev3" / "ev3_daemon.py").read_text(encoding="utf-8")
    ast.parse(src, feature_version=(3, 5))
    assert "from __future__ import annotations" not in src
    assert "dataclasses" not in src


def test_conveyor_speed_slider_ev3_and_ws(tmp_path: Path) -> None:
    backend = FakeEV3Backend()
    ctrl = EV3Controller(backend=backend, drift_check_window_s=0.1)

    # Default speed = 0.85
    ctrl.handle_packet({"seq": 1, "mode": "MANUAL", "conveyor": 1}, now=1.0)
    ctrl.step(dt=0.02, now=1.02)
    assert backend._conv_duty == pytest.approx(0.85)

    # Custom slider speed = 0.40 and clamping to [0.20, 1.00]
    ctrl.handle_packet({"seq": 2, "mode": "MANUAL", "conveyor": 1, "conveyor_speed": 0.40}, now=1.04)
    ctrl.step(dt=0.02, now=1.06)
    assert backend._conv_duty == pytest.approx(0.40)

    ctrl.handle_packet({"seq": 3, "mode": "MANUAL", "conveyor": -1, "conveyor_speed": 0.05}, now=1.08)
    ctrl.step(dt=0.02, now=1.10)
    assert backend._conv_duty == pytest.approx(-0.20)

    ctrl.handle_packet({"seq": 4, "mode": "MANUAL", "conveyor": 1, "conveyor_speed": 2.0}, now=1.12)
    ctrl.step(dt=0.02, now=1.14)
    assert backend._conv_duty == pytest.approx(1.00)

    app = create_app(
        datasets_dir=tmp_path,
        ev3_host="127.0.0.1",
        ev3_port=5993,
        min_free_gb=0.01,
        camera=FakeCameraService(),  # type: ignore[arg-type]
    )
    with TestClient(app) as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200
        assert "conv-speed-slider" in r_idx.text

        with client.websocket_connect("/ws/control") as ws:
            ws.receive_text()
            ws.send_text(json.dumps({"conveyor": 1, "conveyor_speed": 0.45}))
            msg = json.loads(ws.receive_text())
            assert msg["payload"]["cmd"]["conveyor"] == 1
            assert msg["payload"]["cmd"]["conveyor_speed"] == 0.45

            ws.send_text(json.dumps({"conveyor_speed": 0.05}))
            msg_low = json.loads(ws.receive_text())
            assert msg_low["payload"]["cmd"]["conveyor_speed"] == 0.20

            ws.send_text(json.dumps({"conveyor_speed": 2.0}))
            msg_high = json.loads(ws.receive_text())
            assert msg_high["payload"]["cmd"]["conveyor_speed"] == 1.00
