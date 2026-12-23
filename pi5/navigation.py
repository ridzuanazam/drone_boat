"""Mission decisions for one fresh, matched measurement per tick."""

import math
from collections import deque
from pool_vision.engine import CENTRE_MIN, Tracker, overlap
from .autopilot import AutoCommand


def error(goal, yaw):
    return (goal - yaw + 180) % 360 - 180


class Mission:
    def __init__(self, profile):
        self.p = profile
        self.empty()
        self.reset()

    def empty(self):
        self.items = 0
        self.units = 0.0

    @property
    def fill(self):
        return min(100.0, 100 * self.units / self.p["capacity_units"])

    def reset(self):
        self.state = "SEARCH"
        self.tracker = Tracker()
        self.start = self.previous = self.ema = None
        self.home = self.low = self.weak = None
        self.bias = False
        self.shore = self.blobs = 0
        self.tag_lock = False
        self.hits = deque()
        self.last_event = ""
        self.pending = None
        self.reason = ""

    def enter(self, state, now):
        self.state, self.start = state, now
        if state != "COLLECT":
            self.pending = None
        if state != "APPROACH":
            self.tracker = Tracker()

    def command(self, text, speed=0.0, turn=0.0, belt=0):
        return AutoCommand(
            speed,
            max(-0.5, min(0.5, turn)),
            belt,
            fsm_state=self.state,
            status_text=text,
        )

    def step(self, m, ev, now, return_requested=False):
        yaw, battery = ev["gyro_yaw_deg"], ev["battery_v"]
        if self.start is None:
            self.start = now
        dt = 0 if self.previous is None else now - self.previous
        self.previous = now
        if self.state == "DOCK_WAIT":
            return self.command(self.reason)
        if not 0 <= dt <= 0.25:
            raise RuntimeError("Control sample gap")
        self.low = (now if self.low is None else self.low) if battery < 6.8 else None
        if (
            return_requested
            or self.items >= self.p["max_items"]
            or self.fill >= 80
            or (self.low is not None and now - self.low >= 5)
        ):
            if self.home is None:
                self.home = now
        tag = m.get("tag")
        if self.home is not None and (now - self.home >= 45 or (tag and tag[1] <= 1.5)):
            self.enter("DOCK_WAIT", now)
            self.reason = (
                "Tag at standoff - verify dock"
                if tag and tag[1] <= 1.5
                else "Timeout - take manual"
            )
            return self.command(self.reason)
        raw = m["zones"]
        self.ema = (
            raw
            if self.ema is None
            else tuple(0.4 * a + 0.6 * b for a, b in zip(raw, self.ema))
        )
        left, centre, right = self.ema
        close = centre < 0.70 or (left < 0.55 and right < 0.55)
        self.shore = self.shore + 1 if close else 0
        self.blobs = self.blobs + 1 if m["blob"] else 0
        critical = m["emergency"] < 0.65
        canopy = m["canopy"] > 0.55 and min(centre, raw[1]) < CENTRE_MIN
        danger = critical or self.shore >= 2 or self.blobs >= 3 or canopy
        clear = (
            min(centre, raw[1]) >= CENTRE_MIN
            and not close
            and not danger
            and not m["blob"]
            and not (raw[0] < 0.55 and raw[2] < 0.55)
        )
        if danger and self.state != "AVOID_SHORE":
            self.hits.append(now)
            while self.hits and now - self.hits[0] > 35:
                self.hits.popleft()
            if len(self.hits) >= 5:
                raise RuntimeError("Boat wedged - recover manually")
            escape = sum(now - h <= 20 for h in self.hits) >= 3
            self.enter("AVOID_SHORE", now)
            self.reverse = 2 if escape else (0.4 if critical else 0)
            self.turn_goal = yaw + (-1 if left > right else 1) * (
                170 if escape else 120
            )
            return self.command("Obstacle - stop")
        if self.state == "AVOID_SHORE":
            elapsed = now - self.start
            if elapsed > 12:
                raise RuntimeError("Turn did not clear - take manual")
            if self.reverse and elapsed < 0.2:
                return self.command("Stop before escape")
            if self.reverse and elapsed < 0.2 + self.reverse:
                return self.command("Escape", -0.25)
            delta = error(self.turn_goal, yaw)
            if abs(delta) > 5:
                return self.command("Gyro pivot", turn=delta * 0.023)
            if not clear:
                return self.command("Await clearance")
            self.enter("RETURN_HOME" if self.home is not None else "SEARCH", now)
        if self.home is not None and self.state != "RETURN_HOME":
            self.enter("RETURN_HOME", now)
        if not clear:
            if self.state in ("COLLECT", "APPROACH"):
                self.enter("SEARCH", now)
            self.tracker = Tracker()
            return self.command("Clearance hold")

        if self.state == "RETURN_HOME":
            if tag:
                self.tag_lock = True
                return self.command(
                    "Tag 0", 0.30 if abs(tag[0]) < 0.35 else 0, tag[0] * 0.7
                )
            if self.tag_lock:
                return self.command("Tag lost - reacquire or take manual")
            elapsed = now - self.home
            offset = (
                0 if elapsed < 6 else 35 * math.sin(2 * math.pi * (elapsed % 6) / 6)
            )
            delta = error(self.p["home_deg"] + offset, yaw)
            return self.command(
                "Find tag", 0.35 if abs(delta) < 15 else 0, delta * 0.02
            )
        if self.state == "COLLECT":
            if ev["conveyor_jam"] or ev.get("conveyor_fault"):
                raise RuntimeError("Conveyor fault")
            if ev["conveyor_rpm"] > 0:
                self.forward += dt
            if now - self.start < self.p["collect_s"]:
                return self.command("Blind feed", 0.22, 0, 1)
            if self.forward < 2.5 or m["bow"]:
                self.enter("SEARCH", now)
                return self.command("Unconfirmed - not counted")
            self.state = "BIN_ACCOUNTING"
        if self.state == "BIN_ACCOUNTING":
            width, height = self.pending
            self.units += min(
                3.0, max(0.35, (width * height / self.p["ref_500ml_px"]) ** 1.25)
            )
            self.items += 1
            self.last_event = "BIN_ACCOUNTING"
            if self.fill >= 80 or self.items >= self.p["max_items"]:
                self.home = now
                self.enter("RETURN_HOME", now)
                return self.command("Bin full - return")
            self.enter("SEARCH", now)
            return self.command("Item counted", 0.35)
        if self.state == "APPROACH":
            matches = [(overlap(b, self.locked), b) for b in m["valid"]]
            if not matches or max(matches)[0] < 0.15:
                if now - self.seen > 1.5 or m["checks"]:
                    self.enter("SEARCH", now)
                return self.command("Lost or rejected target")
            self.locked = max(matches)[1]
        else:
            candidate = self.tracker.update(m["valid"])
            if self.tracker.count >= 3:
                self.locked = candidate
                self.enter("APPROACH", now)
        if self.state == "APPROACH":
            self.seen = now
            l, t, r, b, _ = self.locked
            dx = (l + r) / 640 - 1
            if 384 <= b <= 432 and abs(dx) < 0.22:
                self.enter("COLLECT", now)
                self.pending = (r - l, b - t)
                self.forward = 0.0
                return self.command("Start intake", 0.22, 0, 1)
            return self.command("Track", 0.25 if abs(dx) < 0.4 else 0, 0.7 * dx)
        rssi = ev.get("wifi_rssi")
        if rssi is not None:
            self.weak = (
                (now if self.weak is None else self.weak) if rssi < -72 else None
            )
            if self.weak is not None and now - self.weak >= 3:
                self.bias = True
            if rssi >= -66:
                self.bias = False
        if self.bias:
            delta = error(self.p["home_deg"], yaw)
            return self.command(
                "Weak signal", 0.35 if abs(delta) < 15 else 0, delta * 0.02
            )
        phase = now - self.start
        if phase < 8:
            self.heading = yaw
            return self.command("Search", 0.35)
        if phase >= 10.5:
            self.start = now
            return self.command("Resume search", 0.35)
        offset = 35 * math.sin(2 * math.pi * (phase - 8) / 2.5)
        return self.command(
            "Scan", turn=0.02 * error(getattr(self, "heading", yaw) + offset, yaw)
        )
