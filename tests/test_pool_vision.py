"""Deterministic offline inputs only. No motor or camera connection."""

import time
from types import SimpleNamespace
import numpy as np
import pytest
from pi5.autopilot import PoolAutopilot
from pi5.navigation import Mission
from pi5.vision import detections
from pool_vision.engine import Mapping

geometry = Mapping()
cfg = dict(geometry.p, ref_500ml_px=1600, tag_edge_m=0.25, fx_px=530, home_deg=180)
sea = np.ones((480, 640), bool)
ev = dict(
    gyro_yaw_deg=0.0,
    battery_v=7.6,
    conveyor_rpm=100,
    conveyor_jam=False,
    ev3_link_ok=True,
    gyro_drift_ok=True,
    watchdog_tripped=False,
    prop_stall=False,
    ev3_usb_age_s=0.01,
)
box = (300, 260, 340, 300, 0.9)
lip = (300, 350, 340, 390, 0.9)
clear = geometry.measure(sea, [])


def test_contact_corridor_hull():
    assert geometry.contact(sea, box)[0] == "ok"
    m = sea.copy()
    m[300, 320] = False
    assert geometry.contact(m, box)[0] == "contact"
    m = sea.copy()
    m[310:355, :] = False
    assert geometry.contact(m, box)[0] == "corridor"
    assert geometry.contact(sea, (120, 260, 160, 320, 0.9))[0] == "contact"
    assert geometry.contact(sea, (230, 240, 390, 290, 0.9))[0] == "oversize"


def test_corridor_boundary():
    b = (300, 259, 340, 299, 0.9)
    m = sea.copy()
    m[300:329, 296:345] = False
    assert geometry.contact(m, b) == ("ok", 0.75)
    m[329, 320] = False
    assert geometry.contact(m, b)[0] == "corridor"


def test_gate():
    for ratio in (0.75, 0.81999, 0.82, 0.9):
        cmd = Mission(cfg).step(dict(clear, zones=(1, ratio, 1)), ev, 0)
        assert (cmd.throttle > 0) == (ratio >= 0.82)


def test_avoid():
    f = Mission(cfg)
    obs = dict(clear, zones=(0.85, 0.61, 0.6))
    assert f.step(obs, ev, 0).throttle == 0
    assert f.step(obs, ev, 0.1).fsm_state == "AVOID_SHORE"
    assert f.step(clear, ev, 0.2).yaw_rate < 0
    assert f.step(clear, dict(ev, gyro_yaw_deg=240), 0.3).fsm_state == "SEARCH"
    assert f.step(dict(clear, emergency=0.64), ev, 0.4).fsm_state == "AVOID_SHORE"


@pytest.mark.parametrize(
    "rpm,bow,expected", [(100, False, 1), (-20, False, 0), (100, True, 0)]
)
def test_pickup(rpm, bow, expected):
    f = Mission(dict(cfg, max_items=1))
    m = geometry.measure(sea, [lip])
    for i in range(2):
        assert f.step(m, ev, i / 10).fsm_state == "SEARCH"
    assert f.step(m, ev, 0.2).conveyor == 1
    for i in range(3, 54):
        cmd = f.step(dict(clear, bow=bow), dict(ev, conveyor_rpm=rpm), i / 10)
    assert f.items == expected and f.units == expected and cmd.conveyor == 0
    assert cmd.fsm_state == ("RETURN_HOME" if expected else "SEARCH")
    f.reset()
    assert f.items == expected
    f.empty()
    assert f.fill == 0


def test_approach_loss_and_dock():
    f = Mission(cfg)
    for i in range(3):
        cmd = f.step(geometry.measure(sea, [box]), ev, i / 10)
    assert cmd.fsm_state == "APPROACH"
    for i in range(3, 19):
        cmd = f.step(clear, ev, i / 10)
    assert cmd.fsm_state == "SEARCH"
    assert f.step(clear, ev, 1.9, True).fsm_state == "RETURN_HOME"
    cmd = f.step(dict(clear, tag=(0.0, 1.5)), ev, 2.0)
    assert cmd.fsm_state == "DOCK_WAIT" and not any(
        (cmd.throttle, cmd.yaw_rate, cmd.conveyor)
    )


def test_projection():
    tensors = [
        np.array([[64, 128, 192, 320]]),
        np.array([0.9]),
        np.array([0]),
        np.array([1]),
    ]

    def transform(coords, metadata):
        assert np.allclose(coords, [0.2, 0.1, 0.5, 0.3])
        return 64, 96, 128, 144

    assert detections(tensors, transform, {}, False, (640, 640))[0][:4] == (
        64,
        96,
        192,
        240,
    )
    tensors[0] = tensors[0] / 2
    assert detections(tensors, transform, {}, True, (320, 320))[0][:4] == (
        448,
        240,
        576,
        384,
    )
    with pytest.raises(ValueError):
        detections(None, transform, {}, False, (320, 320))


def test_interlocks():
    v = SimpleNamespace(
        p=cfg,
        latest=None,
        error="Missing tensors",
        stats=dict(frames=40, hz=12, age_max_ms=80),
    )
    with pytest.raises(ValueError):
        PoolAutopilot(v, "drive")
    f = PoolAutopilot(v, "shadow")
    f.on_enter_auto()
    with pytest.raises(RuntimeError, match="EV3"):
        f.step(None, {}, 0.1)
    with pytest.raises(RuntimeError, match="Missing"):
        f.step(None, ev, 0.1)
    v.error = None
    v.latest = (1, time.monotonic(), clear)
    cmd = f.step(None, ev, 0.1)
    assert cmd.fsm_state == "SEARCH" and not any(
        (cmd.throttle, cmd.yaw_rate, cmd.conveyor)
    )
    with pytest.raises(RuntimeError):
        f.step(None, ev, 0.1)
    v.latest = (2, time.monotonic() - 1, clear)
    with pytest.raises(RuntimeError):
        f.step(None, ev, 0.1)
