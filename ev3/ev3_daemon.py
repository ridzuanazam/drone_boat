"""EV3 50 Hz real-time motor, gyro, and camera pan turret daemon for ev3dev2."""

import argparse
import json
import logging
import signal
import socket
import time
from typing import Any, Dict, Optional

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [EV3] %(levelname)s %(message)s",
)
logger = logging.getLogger("ev3_daemon")

PAN_FRONT_DEG = 0.0
PAN_BACK_DEG = 180.0
PAN_MIN_DEG = PAN_FRONT_DEG
PAN_MAX_DEG = PAN_BACK_DEG
SLEW_RATE_PER_SEC = 1.5  # Smooth thrust ramp for 36 in x 19 in catamaran inertia
USB_WATCHDOG_S = 1.0
MAX_THRUST_RPM = 170.0
MAX_CONVEYOR_RPM = 150.0
DEFAULT_CONVEYOR_SPEED = 0.85
MIN_CONVEYOR_SPEED = 0.20
MAX_CONVEYOR_SPEED = 1.00
PAN_TURN_SPEED_PCT = 8
PAN_HOME_SPEED_PCT = 10
PAN_RAMP_MS = 400


def clamp(value: float, low: float, high: float) -> float:
    """Clamp numeric value to [low, high]."""
    return max(low, min(high, value))


def snap_pan_deg(angle: float) -> float:
    """Snap camera pan target strictly to fixed 0 deg (Front) or 180 deg (Back)."""
    return PAN_BACK_DEG if float(angle) >= 90.0 else PAN_FRONT_DEG


def wrap_angle_deg(angle: float) -> float:
    """Wrap angle error into [-180, 180] degrees."""
    return (angle + 180.0) % 360.0 - 180.0


class EV3Command:
    """Latest command packet received from Raspberry Pi 5."""

    def __init__(
        self,
        seq: int = 0,
        mode: str = "MANUAL",
        throttle: float = 0.0,
        yaw_rate: float = 0.0,
        conveyor: int = 0,
        conveyor_speed: float = DEFAULT_CONVEYOR_SPEED,
        pan_deg: float = 0.0,
        gyro_reset: bool = False,
    ) -> None:
        self.seq = seq
        self.mode = mode
        self.throttle = throttle
        self.yaw_rate = yaw_rate
        self.conveyor = conveyor
        self.conveyor_speed = conveyor_speed
        self.pan_deg = pan_deg
        self.gyro_reset = gyro_reset


class EV3Telemetry:
    """Telemetry packet returned to Raspberry Pi 5."""

    def __init__(
        self,
        seq_ack: int = 0,
        gyro_yaw_deg: float = 0.0,
        gyro_rate_dps: float = 0.0,
        gyro_drift_ok: bool = False,
        left_rpm: float = 0.0,
        right_rpm: float = 0.0,
        conveyor_rpm: float = 0.0,
        conveyor_jam: bool = False,
        prop_stall: bool = False,
        pan_deg: float = 0.0,
        pan_homed: bool = False,
        battery_v: float = 0.0,
        watchdog_tripped: bool = True,
    ) -> None:
        self.seq_ack = seq_ack
        self.gyro_yaw_deg = gyro_yaw_deg
        self.gyro_rate_dps = gyro_rate_dps
        self.gyro_drift_ok = gyro_drift_ok
        self.left_rpm = left_rpm
        self.right_rpm = right_rpm
        self.conveyor_rpm = conveyor_rpm
        self.conveyor_jam = conveyor_jam
        self.prop_stall = prop_stall
        self.pan_deg = pan_deg
        self.pan_homed = pan_homed
        self.battery_v = battery_v
        self.watchdog_tripped = watchdog_tripped

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq_ack": self.seq_ack,
            "gyro_yaw_deg": round(self.gyro_yaw_deg, 2),
            "gyro_rate_dps": round(self.gyro_rate_dps, 2),
            "gyro_drift_ok": self.gyro_drift_ok,
            "left_rpm": round(self.left_rpm, 1),
            "right_rpm": round(self.right_rpm, 1),
            "conveyor_rpm": round(self.conveyor_rpm, 1),
            "conveyor_jam": self.conveyor_jam,
            "prop_stall": self.prop_stall,
            "pan_deg": round(self.pan_deg, 1),
            "pan_homed": self.pan_homed,
            "battery_v": round(self.battery_v, 2),
            "watchdog_tripped": self.watchdog_tripped,
        }


class HardwareBackend:
    """Abstract actuator & sensor interface for EV3 hardware."""

    def home_pan_turret(self) -> bool:
        raise NotImplementedError

    def read_sensors(self, dt: float) -> Dict[str, float]:
        raise NotImplementedError

    def write_actuators(
        self, left_duty: float, right_duty: float, conv_duty: float, pan_target_deg: float
    ) -> None:
        raise NotImplementedError

    def stop_all(self) -> None:
        raise NotImplementedError

    def current_pan_deg(self) -> float:
        raise NotImplementedError

    def reset_gyro(self) -> None:
        raise NotImplementedError


class Ev3DevHardwareBackend(HardwareBackend):
    """LEGO Mindstorms EV3 hardware backend via python-ev3dev2."""

    def __init__(self) -> None:
        from ev3dev2.motor import LargeMotor, MediumMotor, OUTPUT_A, OUTPUT_B, OUTPUT_C, OUTPUT_D
        from ev3dev2.power import PowerSupply
        from ev3dev2.sensor import INPUT_1
        from ev3dev2.sensor.lego import GyroSensor

        self.right_motor = LargeMotor(OUTPUT_A)
        self.left_motor = LargeMotor(OUTPUT_D)
        self.conv_motor = LargeMotor(OUTPUT_B)
        self.pan_motor = MediumMotor(OUTPUT_C)
        self.gyro = GyroSensor(INPUT_1)
        self.power = PowerSupply()
        self._gyro_offset = 0.0
        self._pan_target_deg = 0.0

        for m in (self.left_motor, self.right_motor, self.conv_motor):
            m.stop_action = "brake"
        self.pan_motor.stop_action = "hold"
        try:
            self.pan_motor.ramp_up_sp = PAN_RAMP_MS
            self.pan_motor.ramp_down_sp = PAN_RAMP_MS
        except Exception:
            pass

    def home_pan_turret(self) -> bool:
        """Gently seek mechanical 0-degree forward hard stop and reset encoder."""
        try:
            self.pan_motor.on(-PAN_HOME_SPEED_PCT)
            time.sleep(1.0)
            self.pan_motor.stop()
            self.pan_motor.position = 0
            self._pan_target_deg = 0.0
            return True
        except Exception as exc:
            logger.error("Pan turret homing failed: %s", exc)
            return False

    def current_pan_deg(self) -> float:
        return float(self.pan_motor.position)

    def reset_gyro(self) -> None:
        angle, _ = self.gyro.angle_and_rate
        self._gyro_offset = float(angle)

    def write_actuators(
        self, left_duty: float, right_duty: float, conv_duty: float, pan_target_deg: float
    ) -> None:
        self.left_motor.duty_cycle_sp = int(round(clamp(left_duty, -1.0, 1.0) * 100))
        self.left_motor.run_direct()

        self.right_motor.duty_cycle_sp = int(round(clamp(right_duty, -1.0, 1.0) * 100))
        self.right_motor.run_direct()

        if abs(conv_duty) < 0.02:
            self.conv_motor.stop()
        else:
            self.conv_motor.duty_cycle_sp = int(round(clamp(conv_duty, -1.0, 1.0) * 100))
            self.conv_motor.run_direct()

        clamped_pan = snap_pan_deg(pan_target_deg)
        if abs(clamped_pan - self._pan_target_deg) >= 1.0:
            self._pan_target_deg = clamped_pan
            self.pan_motor.on_to_position(PAN_TURN_SPEED_PCT, int(round(clamped_pan)), brake=True, block=False)

    def stop_all(self) -> None:
        for m in (self.left_motor, self.right_motor, self.conv_motor, self.pan_motor):
            try:
                m.stop()
            except Exception:
                pass

    def read_sensors(self, dt: float) -> Dict[str, float]:
        angle, rate = self.gyro.angle_and_rate
        return {
            "gyro_yaw_deg": (float(angle) - self._gyro_offset) % 360.0,
            "gyro_rate_dps": float(rate),
            "left_rpm": float(self.left_motor.speed) * 60.0 / 360.0,
            "right_rpm": float(self.right_motor.speed) * 60.0 / 360.0,
            "conveyor_rpm": float(self.conv_motor.speed) * 60.0 / 360.0,
            "pan_deg": float(self.pan_motor.position),
            "battery_v": float(self.power.measured_volts),
        }


class EV3Controller:
    """Deterministic 50 Hz EV3 control loop independent of socket I/O."""

    def __init__(
        self,
        backend: HardwareBackend,
        drift_check_window_s: float = 2.0,
    ) -> None:
        self.backend = backend
        self.cmd = EV3Command()
        self.last_packet_time = None

        self._left_duty = 0.0
        self._right_duty = 0.0
        self._heading_lock_deg = None
        self._pan_homed = self.backend.home_pan_turret()

        # Boot stationary gyro drift check
        self._drift_window_s = drift_check_window_s
        self._drift_stable_s = 0.0
        self._gyro_drift_ok = False

        # Conveyor jam reflex state machine
        self._conv_stall_s = 0.0
        self._conv_phase = "RUN"  # RUN | PAUSE | REVERSE
        self._conv_phase_timer = 0.0
        self._conv_retries = 0
        self._conveyor_jam = False

        # Propeller stall state
        self._prop_stall_s = 0.0
        self._prop_stall = False

        self.telemetry = EV3Telemetry(
            pan_homed=self._pan_homed,
            watchdog_tripped=True,
        )

    def handle_packet(self, payload: Dict[str, Any], now: Optional[float] = None) -> Dict[str, Any]:
        """Update latest command from Pi 5 JSON packet and return current telemetry."""
        t = time.monotonic() if now is None else now
        self.last_packet_time = t

        if payload.get("gyro_reset"):
            self.backend.reset_gyro()
            self._heading_lock_deg = 0.0

        prev_conv = self.cmd.conveyor
        new_conv = int(clamp(int(payload.get("conveyor", 0)), -1, 1))
        if new_conv == 0 and prev_conv != 0:
            self._conv_retries = 0
            self._conv_stall_s = 0.0
            self._conv_phase = "RUN"
            self._conveyor_jam = False

        conv_speed = clamp(
            float(payload.get("conveyor_speed", self.cmd.conveyor_speed)),
            MIN_CONVEYOR_SPEED,
            MAX_CONVEYOR_SPEED,
        )

        self.cmd = EV3Command(
            seq=int(payload.get("seq", 0)),
            mode=str(payload.get("mode", "MANUAL")),
            throttle=clamp(float(payload.get("throttle", 0.0)), -1.0, 1.0),
            yaw_rate=clamp(float(payload.get("yaw_rate", 0.0)), -1.0, 1.0),
            conveyor=new_conv,
            conveyor_speed=conv_speed,
            pan_deg=snap_pan_deg(float(payload.get("pan_deg", 0.0))),
            gyro_reset=bool(payload.get("gyro_reset", False)),
        )
        self.telemetry.seq_ack = self.cmd.seq
        return self.telemetry.to_dict()

    def step(self, dt: float = 0.02, now: Optional[float] = None) -> EV3Telemetry:
        """Advance control loop by dt seconds (50 Hz)."""
        t = time.monotonic() if now is None else now
        sensors = self.backend.read_sensors(dt)

        gyro_yaw = sensors["gyro_yaw_deg"]
        gyro_rate = sensors["gyro_rate_dps"]

        # Stationary gyro drift check
        if not self._gyro_drift_ok:
            if abs(gyro_rate) <= 1.0:
                self._drift_stable_s += dt
                if self._drift_stable_s >= self._drift_window_s:
                    self._gyro_drift_ok = True
            else:
                self._drift_stable_s = 0.0

        # 1.0 s USB Watchdog
        link_stale = self.last_packet_time is None or (t - self.last_packet_time) > USB_WATCHDOG_S
        if link_stale:
            self._left_duty = 0.0
            self._right_duty = 0.0
            self._heading_lock_deg = None
            self.backend.stop_all()
            self.telemetry = EV3Telemetry(
                seq_ack=self.cmd.seq,
                gyro_yaw_deg=gyro_yaw,
                gyro_rate_dps=gyro_rate,
                gyro_drift_ok=self._gyro_drift_ok,
                left_rpm=sensors["left_rpm"],
                right_rpm=sensors["right_rpm"],
                conveyor_rpm=sensors["conveyor_rpm"],
                conveyor_jam=self._conveyor_jam,
                prop_stall=self._prop_stall,
                pan_deg=sensors["pan_deg"],
                pan_homed=self._pan_homed,
                battery_v=sensors["battery_v"],
                watchdog_tripped=True,
            )
            return self.telemetry

        # Differential thrust + Gyro heading hold when driving straight
        yaw_cmd = self.cmd.yaw_rate
        if abs(yaw_cmd) < 0.05 and abs(self.cmd.throttle) > 0.05:
            if self._heading_lock_deg is None:
                self._heading_lock_deg = gyro_yaw
            err = wrap_angle_deg(self._heading_lock_deg - gyro_yaw)
            pid_yaw = clamp(0.018 * err - 0.004 * gyro_rate, -0.35, 0.35)
        else:
            self._heading_lock_deg = None
            pid_yaw = yaw_cmd * 0.75

        target_left = clamp(self.cmd.throttle + pid_yaw, -1.0, 1.0)
        target_right = clamp(self.cmd.throttle - pid_yaw, -1.0, 1.0)

        # Smooth PWM slew-rate limiting for 36 in x 19 in hull inertia
        max_delta = SLEW_RATE_PER_SEC * dt
        self._left_duty += clamp(target_left - self._left_duty, -max_delta, max_delta)
        self._right_duty += clamp(target_right - self._right_duty, -max_delta, max_delta)

        # Prop stall detection
        if abs(self.cmd.throttle) > 0.25 and (
            abs(sensors["left_rpm"]) < 0.20 * abs(self._left_duty) * MAX_THRUST_RPM
            or abs(sensors["right_rpm"]) < 0.20 * abs(self._right_duty) * MAX_THRUST_RPM
        ):
            self._prop_stall_s += dt
            if self._prop_stall_s >= 1.0:
                self._prop_stall = True
        else:
            self._prop_stall_s = 0.0
            self._prop_stall = False

        # Conveyor control + encoder jam-reverse reflex
        conv_duty = self._step_conveyor(dt, sensors["conveyor_rpm"])

        # Fixed two-position camera head (outC: 0 deg Front / 180 deg Back)
        pan_target = snap_pan_deg(self.cmd.pan_deg)
        self.backend.write_actuators(self._left_duty, self._right_duty, conv_duty, pan_target)

        self.telemetry = EV3Telemetry(
            seq_ack=self.cmd.seq,
            gyro_yaw_deg=gyro_yaw,
            gyro_rate_dps=gyro_rate,
            gyro_drift_ok=self._gyro_drift_ok,
            left_rpm=sensors["left_rpm"],
            right_rpm=sensors["right_rpm"],
            conveyor_rpm=sensors["conveyor_rpm"],
            conveyor_jam=self._conveyor_jam,
            prop_stall=self._prop_stall,
            pan_deg=sensors["pan_deg"],
            pan_homed=self._pan_homed,
            battery_v=sensors["battery_v"],
            watchdog_tripped=False,
        )
        return self.telemetry

    def _step_conveyor(self, dt: float, actual_rpm: float) -> float:
        if self.cmd.conveyor == 0 or self._conveyor_jam:
            return 0.0

        if self._conv_phase == "PAUSE":
            self._conv_phase_timer -= dt
            if self._conv_phase_timer <= 0.0:
                self._conv_phase = "REVERSE"
                self._conv_phase_timer = 0.8
            return 0.0

        if self._conv_phase == "REVERSE":
            self._conv_phase_timer -= dt
            if self._conv_phase_timer <= 0.0:
                self._conv_phase = "RUN"
                self._conv_stall_s = 0.0
            return -0.60 * float(self.cmd.conveyor)

        # Normal forward/reverse run
        speed = clamp(self.cmd.conveyor_speed, MIN_CONVEYOR_SPEED, MAX_CONVEYOR_SPEED)
        target_rpm = MAX_CONVEYOR_RPM * speed
        if abs(actual_rpm) < 0.25 * target_rpm:
            self._conv_stall_s += dt
            if self._conv_stall_s >= 0.6:
                if self._conv_retries >= 2:
                    self._conveyor_jam = True
                    return 0.0
                self._conv_retries += 1
                self._conv_phase = "PAUSE"
                self._conv_phase_timer = 0.1
                self._conv_stall_s = 0.0
                return 0.0
        else:
            self._conv_stall_s = 0.0

        return speed * float(self.cmd.conveyor)


def run_udp_server(host: str, port: int) -> None:
    """Run 50 Hz EV3 control loop alongside non-blocking UDP telemetry socket."""
    backend = Ev3DevHardwareBackend()
    controller = EV3Controller(backend=backend)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))
    sock.setblocking(False)
    logger.info("EV3 daemon listening on udp://%s:%d", host, port)

    running = True

    def _stop_handler(_signum: int, _frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop_handler)
    signal.signal(signal.SIGTERM, _stop_handler)

    dt = 0.02
    try:
        while running:
            loop_start = time.monotonic()
            while True:
                try:
                    data, addr = sock.recvfrom(4096)
                except BlockingIOError:
                    break
                except OSError:
                    break
                try:
                    payload = json.loads(data.decode("utf-8"))
                    reply = controller.handle_packet(payload, now=loop_start)
                    sock.sendto(json.dumps(reply).encode("utf-8"), addr)
                except Exception as exc:
                    logger.warning("Invalid UDP packet: %s", exc)

            controller.step(dt=dt, now=loop_start)
            elapsed = time.monotonic() - loop_start
            if elapsed < dt:
                time.sleep(dt - elapsed)
    finally:
        backend.stop_all()
        sock.close()
        logger.info("EV3 daemon stopped cleanly.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Waste Drone Boat EV3 50 Hz Controller Daemon")
    parser.add_argument("--host", default="0.0.0.0", help="UDP bind host")
    parser.add_argument("--port", type=int, default=5005, help="UDP bind port")
    args = parser.parse_args()
    run_udp_server(args.host, args.port)


if __name__ == "__main__":
    main()
