"""PR #2 alignment and integration tests (offline, no hardware/motors required)."""

from __future__ import annotations

import json
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import numpy as np
import pytest
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pi5.autopilot import PoolAutopilot, StandbyAutopilot
from pi5.ev3_client import EV3Client
from pi5.navigation import Mission
from pi5.server import BoatRuntimeState, _read_wifi_rssi_dbm, create_app
from pool_vision.engine import Mapping, Water

POOL_JSON = PROJECT_ROOT / "pool_vision" / "pool.json"
LAKE_JSON = PROJECT_ROOT / "pool_vision" / "lake.json"
WATER_ONNX = PROJECT_ROOT / "weights" / "water_best.onnx"


class FakeCamera:
    """Minimal camera stub returning empty metadata/no hardware access."""

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def get_latest_jpeg(self) -> bytes:
        return b""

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
            "width": 640,
            "height": 480,
            "rotation": 180,
            "ready": True,
            "error": None,
        }


class FakeEV3Client:
    """In-memory EV3 client stub recording commands and autonomy renewals."""

    def __init__(self, telemetry: Dict[str, Any]) -> None:
        self._telemetry = dict(telemetry)
        self.commands = []
        self.renew_count = 0

    def get_telemetry(self) -> Dict[str, Any]:
        return dict(self._telemetry)

    def set_command(self, **kwargs: Any) -> None:
        self.commands.append(dict(kwargs))

    def renew_autonomy(self) -> None:
        self.renew_count += 1


def _healthy_ev(**overrides: Any) -> Dict[str, Any]:
    ev: Dict[str, Any] = {
        "gyro_yaw_deg": 0.0,
        "battery_v": 7.6,
        "conveyor_rpm": 100.0,
        "conveyor_jam": False,
        "ev3_link_ok": True,
        "gyro_drift_ok": True,
        "watchdog_tripped": False,
        "prop_stall": False,
        "ev3_usb_age_s": 0.02,
    }
    ev.update(overrides)
    return ev


def _calibrated_profile(domain: str = "POOL", **overrides: Any) -> Dict[str, Any]:
    src = LAKE_JSON if domain == "LAKE" else POOL_JSON
    profile = json.loads(src.read_text(encoding="utf-8-sig"))
    profile.update(
        domain=domain,
        ref_500ml_px=1600,
        tag_edge_m=0.25,
        fx_px=530,
        home_deg=180,
        calibrated=True,
    )
    profile.update(overrides)
    return profile


def _make_vision(profile: Dict[str, Any], latest=None, error=None) -> SimpleNamespace:
    return SimpleNamespace(
        p=profile,
        latest=latest,
        error=error,
        stats={"frames": 60, "hz": 12.0, "age_max_ms": 50.0},
    )


def _clear_measurement(geometry: Mapping, boxes=(), tag=None, bow=None) -> Dict[str, Any]:
    sea = np.ones((480, 640), dtype=bool)
    m = geometry.measure(sea, list(boxes))
    if tag is not None:
        m["tag"] = tag
    if bow is not None:
        m["bow"] = bow
    return m


# Test 1: BOAT_AI unset / "off" preserves StandbyAutopilot (model_loaded is False).
@pytest.mark.parametrize("env_val", [None, "off"])
def test_boat_ai_unset_or_off_uses_standby_autopilot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_val: str | None
) -> None:
    if env_val is None:
        monkeypatch.delenv("BOAT_AI", raising=False)
    else:
        monkeypatch.setenv("BOAT_AI", env_val)

    app = create_app(
        datasets_dir=tmp_path,
        ev3_host="127.0.0.1",
        ev3_port=5981,
        camera=FakeCamera(),  # type: ignore[arg-type]
    )
    ap = app.state.runtime.autopilot
    assert isinstance(ap, StandbyAutopilot)
    assert ap.model_loaded is False


# Test 2: Uncalibrated pool.json and lake.json both raise ValueError in "drive" mode.
@pytest.mark.parametrize("profile_path", [POOL_JSON, LAKE_JSON])
def test_uncalibrated_profiles_rejected_in_drive_mode(profile_path: Path) -> None:
    raw = json.loads(profile_path.read_text(encoding="utf-8-sig"))
    assert raw["calibrated"] is False
    with pytest.raises(ValueError):
        PoolAutopilot(_make_vision(raw), "drive")

    # Even with numeric calibration fields filled, calibrated=False must still be rejected.
    almost_ready = dict(
        raw,
        ref_500ml_px=1600,
        tag_edge_m=0.25,
        fx_px=530,
        home_deg=180,
        calibrated=False,
    )
    with pytest.raises(ValueError, match="commissioned POOL or LAKE profile"):
        PoolAutopilot(_make_vision(almost_ready), "drive")


# Test 3: Calibrated POOL and LAKE profiles accepted in "drive"; unknown domain raises ValueError.
@pytest.mark.parametrize("domain", ["POOL", "LAKE"])
def test_calibrated_pool_and_lake_accepted_in_drive_mode(domain: str) -> None:
    ap = PoolAutopilot(_make_vision(_calibrated_profile(domain=domain)), "drive")
    assert ap.drive is True
    assert ap.model_loaded is True


def test_unknown_domain_rejected_in_drive_mode() -> None:
    river = _calibrated_profile(domain="POOL")
    river["domain"] = "RIVER"
    with pytest.raises(ValueError, match="commissioned POOL or LAKE profile"):
        PoolAutopilot(_make_vision(river), "drive")


# Test 4: "shadow" mode prefixes "SHADOW: " and outputs zero actuators.
def test_shadow_mode_prefixes_and_zeros_actuators() -> None:
    geometry = Mapping(POOL_JSON)
    profile = _calibrated_profile(domain="POOL")
    now = time.monotonic()
    vision = _make_vision(profile, latest=(1, now, _clear_measurement(geometry)))
    ap = PoolAutopilot(vision, "shadow")
    ap.on_enter_auto()

    cmd = ap.step(None, _healthy_ev(), 0.1)
    assert cmd.status_text.startswith("SHADOW: ")
    assert cmd.throttle == 0.0
    assert cmd.yaw_rate == 0.0
    assert cmd.conveyor == 0


# Test 5: P0 critical battery (< 6.3V) latches estop_latched=True, enters FAIL_SAFE_HALT, drops to MANUAL.
def test_critical_battery_latches_estop_and_halts(tmp_path: Path) -> None:
    from pi5.camera_recorder import ClipRecorder

    geometry = Mapping(POOL_JSON)
    profile = _calibrated_profile(domain="POOL")
    now = time.monotonic()
    vision = _make_vision(profile, latest=(1, now, _clear_measurement(geometry)))
    ap = PoolAutopilot(vision, "drive")
    ev3 = FakeEV3Client(_healthy_ev(battery_v=6.2))
    cam = FakeCamera()
    recorder = ClipRecorder(camera=cam, datasets_dir=tmp_path, capture_fps=1.0, min_free_gb=0.01)  # type: ignore[arg-type]
    rt = BoatRuntimeState(ev3_client=ev3, camera=cam, recorder=recorder, autopilot=ap)  # type: ignore[arg-type]

    rt.apply_control({"mode": "AUTO"}, now=now)
    assert rt.mode == "AUTO"

    rt.step_autopilot(now=now + 0.05)
    assert rt.estop_latched is True
    assert rt.mode == "MANUAL"
    assert rt.autopilot.fsm_state == "FAIL_SAFE_HALT"
    assert rt.throttle == 0.0
    assert rt.yaw_rate == 0.0
    assert rt.conveyor == 0
    assert rt.auto_error is not None
    assert ev3.commands[-1]["mode"] == "HALT"
    assert ev3.commands[-1]["throttle"] == 0.0
    assert ev3.commands[-1]["yaw_rate"] == 0.0
    assert ev3.commands[-1]["conveyor"] == 0


# Test 6: EV3Client.renew_autonomy() expiry forces HALT with zero actuators.
def test_ev3_client_renew_autonomy_expiry_forces_halt() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(0.5)
    port = sock.getsockname()[1]

    client = EV3Client(host="127.0.0.1", port=port)
    client.start()
    try:
        client.set_command(mode="AUTO", throttle=0.4, yaw_rate=-0.2, conveyor=1)
        client.renew_autonomy()

        # Drain packets until we see an active AUTO command before expiry.
        saw_auto = False
        deadline = time.monotonic() + 0.10
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                break
            pkt = json.loads(data.decode("utf-8"))
            sock.sendto(json.dumps({"seq_ack": pkt["seq"]}).encode("utf-8"), addr)
            if pkt["mode"] == "AUTO" and pkt["throttle"] == pytest.approx(0.4):
                saw_auto = True
                break
        assert saw_auto is True

        # Wait past the 0.125s autonomy lease without renewing.
        time.sleep(0.20)
        saw_halt = False
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            data, addr = sock.recvfrom(4096)
            pkt = json.loads(data.decode("utf-8"))
            sock.sendto(json.dumps({"seq_ack": pkt["seq"]}).encode("utf-8"), addr)
            if pkt["mode"] == "HALT":
                assert pkt["throttle"] == 0.0
                assert pkt["yaw_rate"] == 0.0
                assert pkt["conveyor"] == 0
                saw_halt = True
                break
        assert saw_halt is True
    finally:
        client.stop()
        sock.close()


# Test 7: End-to-end autonomous pool pickup in "drive" mode.
@pytest.mark.parametrize(
    "profile_overrides",
    [
        {"max_items": 1, "capacity_units": 10},
        {"max_items": 12, "capacity_units": 1.0},  # 1x 500ml box => fill_pct == 100 >= 80
    ],
)
def test_end_to_end_autonomous_pool_pickup_drive_mode(
    monkeypatch: pytest.MonkeyPatch, profile_overrides: Dict[str, Any]
) -> None:
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])

    geometry = Mapping(POOL_JSON)
    profile = _calibrated_profile(domain="POOL", **profile_overrides)
    vision = _make_vision(profile)
    ap = PoolAutopilot(vision, "drive")
    ap.on_enter_auto()

    sensor_id = 0

    def step_with(m: Dict[str, Any], dt: float = 0.1, **ev_over: Any):
        nonlocal sensor_id
        sensor_id += 1
        clock[0] = round(clock[0] + dt, 6)
        vision.latest = (sensor_id, clock[0], m)
        return ap.step(None, _healthy_ev(**ev_over), dt)

    # 1. SEARCH emits positive throttle 0.35.
    cmd = step_with(_clear_measurement(geometry))
    assert cmd.fsm_state == "SEARCH"
    assert cmd.throttle == pytest.approx(0.35)

    # 2. 3-frame lock on slightly off-center box transitions to APPROACH with steering & throttle.
    approach_box = (336, 260, 376, 300, 0.9)  # cx = 356 -> dx > 0
    m_approach = _clear_measurement(geometry, boxes=[approach_box])
    assert step_with(m_approach).fsm_state == "SEARCH"
    assert step_with(m_approach).fsm_state == "SEARCH"
    cmd = step_with(m_approach)
    assert cmd.fsm_state == "APPROACH"
    assert cmd.throttle > 0.0
    assert cmd.yaw_rate > 0.0

    # 3. Approach box smoothly toward intake zone (IoU >= 0.15 each step, 384 <= b <= 432, centered) -> COLLECT.
    for mid_box in (
        (324, 275, 364, 315, 0.9),
        (312, 295, 352, 335, 0.9),
        (306, 315, 346, 355, 0.9),
        (300, 335, 340, 375, 0.9),
    ):
        cmd = step_with(_clear_measurement(geometry, boxes=[mid_box]))
        assert cmd.fsm_state == "APPROACH"
        assert cmd.throttle > 0.0

    intake_box = (300, 355, 340, 395, 0.9)  # 40x40 => area == ref_500ml_px (1600), b=395, cx=320
    cmd = step_with(_clear_measurement(geometry, boxes=[intake_box]))
    assert cmd.fsm_state == "COLLECT"
    assert cmd.conveyor == 1
    assert cmd.throttle == pytest.approx(0.22)

    # 4. 5s blind feed with conveyor_rpm=100 and bow=False -> BIN_ACCOUNTING -> RETURN_HOME.
    m_feed = _clear_measurement(geometry, bow=False)
    for _ in range(49):
        cmd = step_with(m_feed, dt=0.1, conveyor_rpm=100.0)
        assert cmd.fsm_state == "COLLECT"
        assert cmd.conveyor == 1
        assert cmd.throttle == pytest.approx(0.22)

    # Final tick completes the 5.0s feed and triggers BIN_ACCOUNTING -> RETURN_HOME.
    cmd = step_with(m_feed, dt=0.1, conveyor_rpm=100.0)
    status = ap.get_status()
    assert status["event"] == "BIN_ACCOUNTING"
    assert status["item_count"] == 1
    assert status["fill_pct"] >= (80.0 if profile_overrides["capacity_units"] == 1.0 else 10.0)
    assert cmd.fsm_state == "RETURN_HOME"
    assert cmd.conveyor == 0

    # 5. AprilTag ID 0 <= 1.5m triggers DOCK_WAIT with zero actuators.
    cmd = step_with(_clear_measurement(geometry, tag=(0.0, 1.5)))
    assert cmd.fsm_state == "DOCK_WAIT"
    assert (cmd.throttle, cmd.yaw_rate, cmd.conveyor) == (0.0, 0.0, 0)


# Test 8: Lake -72 dBm Wi-Fi RSSI soft geofence + /proc/net/wireless parser.
def test_read_wifi_rssi_dbm_parsing_and_missing_file(tmp_path: Path) -> None:
    wireless_neg = tmp_path / "wireless_neg"
    wireless_neg.write_text(
        "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
        " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
        " wlan0: 0000   42.  -78.  -256        0      0      0      0      0        0\n",
        encoding="utf-8",
    )
    assert _read_wifi_rssi_dbm(str(wireless_neg)) == pytest.approx(-78.0)

    wireless_u8 = tmp_path / "wireless_u8"
    wireless_u8.write_text(
        "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
        " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
        " wlan0: 0000   42.  178.  -256        0      0      0      0      0        0\n",
        encoding="utf-8",
    )
    # 178 > 110 -> 178 - 256 = -78 dBm
    assert _read_wifi_rssi_dbm(str(wireless_u8)) == pytest.approx(-78.0)

    wireless_bad = tmp_path / "wireless_bad"
    wireless_bad.write_text(
        "header1\nheader2\nwlan0: 0000 42. nan -256\n",
        encoding="utf-8",
    )
    assert _read_wifi_rssi_dbm(str(wireless_bad)) is None

    assert _read_wifi_rssi_dbm(str(tmp_path / "does_not_exist")) is None


def test_lake_wifi_rssi_soft_geofence_bias_and_clear() -> None:
    geometry = Mapping(LAKE_JSON)
    profile = _calibrated_profile(domain="LAKE", home_deg=180)
    mission = Mission(profile)
    clear = _clear_measurement(geometry)

    # Below -72 dBm for < 3s does not bias yet.
    cmd = mission.step(clear, _healthy_ev(gyro_yaw_deg=10.0, wifi_rssi=-78.0), 0.0)
    assert cmd.status_text == "Search"
    for i in range(1, 29):
        cmd = mission.step(clear, _healthy_ev(gyro_yaw_deg=10.0, wifi_rssi=-78.0), i * 0.1)
    assert cmd.status_text == "Search"

    # At >= 3.0s below -72 dBm, biases toward home_deg (180 deg) with "Weak signal".
    cmd = mission.step(clear, _healthy_ev(gyro_yaw_deg=10.0, wifi_rssi=-78.0), 3.0)
    assert cmd.fsm_state == "SEARCH"
    assert cmd.status_text == "Weak signal"
    assert cmd.yaw_rate > 0.0  # Turning toward 180 deg from 10 deg (error = +170 deg).

    # Recovering to -65 dBm (>= -66 dBm hysteresis) clears the bias immediately.
    cmd = mission.step(clear, _healthy_ev(gyro_yaw_deg=10.0, wifi_rssi=-65.0), 3.1)
    assert cmd.status_text != "Weak signal"


# Test 9: Real ONNX model smoke test on weights/water_best.onnx.
def test_water_onnx_real_model_smoke() -> None:
    assert WATER_ONNX.exists(), f"Missing ONNX weights at {WATER_ONNX}"
    water = Water(WATER_ONNX)
    img = Image.new("RGB", (640, 480), (40, 110, 140))
    mask = water(img)
    assert isinstance(mask, np.ndarray)
    assert mask.shape == (480, 640)
    assert mask.dtype == bool
    assert np.isfinite(mask.astype(np.float32)).all()
