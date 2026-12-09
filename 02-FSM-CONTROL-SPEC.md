# Finite State Machine (FSM) & Control Specification

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[01-AI-AND-DATASET-PIPELINE]] | [[03-PHASED-WORKFLOW-ROADMAP]] | [[04-OPERATIONAL-RULES-AND-RECOVERY]] | [[PROJECTS]]  
**Date:** 2026-12-03

---

## 1. Control Priority Hierarchy (Subsumption Architecture)

The boat operates under a strict **subsumption priority stack** running at **10 Hz** on the Pi 5, backed by a **50 Hz** deterministic execution loop on the EV3 (`ev3dev`). Higher-priority layers unconditionally preempt lower ones:

1. **Priority 0 — Hardware / Watchdog Safety (`FAIL_SAFE_HALT`):**
   - Triggered by operator `E-STOP`, Pi 5 operator Wi-Fi heartbeat timeout ($>1.5\text{ s}$ even during `RETURN_HOME`), EV3 USB link timeout ($>1.0\text{ s}$), camera freeze ($>1.0\text{ s}$), pan turret jam (`pan_deg` not at `0° ± 3°`), persistent prop stall, wedged (`>=5` shore hits in `35s`), or EV3 critical battery ($<6.3\text{ V}$).
   - **Action:** Immediate zero throttle, conveyor off, all motors braked/stopped.
2. **Priority 1 — `MANUAL` Override:**
   - Triggered whenever mode is `MANUAL` or operator moves the Web Dashboard joystick/WASD keys.
   - **Action:** Direct mapping of operator throttle, yaw, conveyor, and pan turret toggle to EV3.
3. **Priority 2 — `AVOID_SHORE` (Autonomous Collision Avoidance):**
   - Preempts `SEARCH`, `APPROACH`, `COLLECT`, and (outside the narrow AprilTag corridor) `RETURN_HOME` whenever near-field water clearance, floating-log blobs, or overhanging canopy checks trigger.
4. **Priority 3 — `RETURN_HOME` → `DOCK_WAIT` (Autonomous Homing):**
   - Triggered by `BIN_FULL`, EV3 low battery ($<6.8\text{ V}$), or operator `RETURN_HOME` button; uses gyro bearing + A3 AprilTag (`36h11`, ID `0`) to stop at `~1.5 m` standoff (`DOCK_WAIT`).
5. **Priority 4 — `CHECK_BIN` (Visual Basket Inspection):**
   - Runs every `K = 2–3` `COLLECT` cycles (or on conveyor back-pressure stall) in safe open water ($\bar{w}_C \ge 0.85$): pans `outD` `+180°` and checks HSV matte-liner occlusion (`>70%` → `BIN_FULL`).
6. **Priority 5 — `COLLECT` (Blind-Feed Conveyor Pickup):**
   - Runs a deterministic 5.0-second intake sequence once a tracked target enters the blind-spot intake zone just in front of the conveyor.
7. **Priority 6 — `APPROACH` (Visual Servoing to Target):**
   - Steers the catamaran center-line onto a valid, intake-sized floating trash target.
8. **Priority 7 — `SEARCH` (Open-Water Patrol):**
   - Default 8 s Gyro Bounce-and-Sweep patrol with `-72 dBm` Wi-Fi RSSI soft geofence.

For the full state machine flow diagram, see `diagrams/03-fsm-control-loop.drawio`, and for the complete `R01–R22` decision matrix, see [[04-OPERATIONAL-RULES-AND-RECOVERY]].

---

## 2. Flat-Water 3-Sector Shoreline Safety ROI

Because the camera is rigidly mounted (~30–40 cm high, ~15°–20° pitch down), the **lower ~55% of the image** corresponds to the physical water surface from **~0.4 m to ~4.0 m** ahead of the catamaran.

### ROI Geometry & Sector Ratios
Divide the near-field trapezoid (e.g., vertical rows `y = 0.45H` to `0.95H`) into three horizontal sectors:
- **Left Sector ($S_L$):** Left 33% of near-field trapezoid
- **Center Sector ($S_C$):** Middle 34% directly ahead of the twin hulls & conveyor
- **Right Sector ($S_R$):** Right 33% of near-field trapezoid

For each sector $k \in \{L, C, R\}$, compute the **navigable water ratio**:
$$w_k = \frac{\text{count}(\text{mask}_k == \text{WATER})}{\text{area}(\text{ROI}_k)} \in [0, 1]$$

### Ripple Smoothing & Hysteresis (Anti-Jitter)
Single-frame shadows or waves must not trigger erratic spin-outs:
- **Temporal Smoothing:** Apply Exponential Moving Average $\bar{w}_k(t) = 0.4 \, w_k(t) + 0.6 \, \bar{w}_k(t-1)$.
- **Schmitt-Trigger Hysteresis:**
  - **Enter `AVOID_SHORE`:** $\bar{w}_C < 0.70$ **OR** ($\bar{w}_L < 0.55$ AND $\bar{w}_R < 0.55$) for **2 consecutive frames** (~0.2 s), **OR** bottom-band emergency row (`y > 0.85H`) has $w_{\text{emergency}} < 0.65$.
  - **Exit `AVOID_SHORE`:** Require $\bar{w}_C \ge 0.82$ **AND** target turn angle reached before returning to `SEARCH`.

### Shoreline-Trap Filter
To prevent coastal trash from pulling the boat into the bank:
- Every IMX500 detection box $(x_1, y_1, x_2, y_2)$ has a waterline contact point $p = \left(\frac{x_1+x_2}{2},\, y_2\right)$.
- **Validity Rule:** Reject any detection as uncollectable if the water mask around $p$ is `NON-WATER` (trash resting on shore/bank) or if the path corridor between the bottom-center of the frame and $p$ contains `< 75%` `WATER` pixels.

---

## 3. State Specifications & Transitions

| State | Entry Condition | Motion, Pan Turret & Conveyor Policy | Exit Condition |
| :--- | :--- | :--- | :--- |
| **`FAIL_SAFE_HALT`** | Any P0 fault (`E-STOP`, Wi-Fi `>1.5s`, USB `>1.0s`, cam freeze, pan jam, `<6.3V`, wedged) | `throttle=0`, `yaw_rate=0`, `conveyor=OFF`, raise Web UI alarm | Fault cleared AND operator manually clicks `RESET` |
| **`MANUAL`** | Startup default or operator selects `MANUAL` | Direct Web UI `throttle`, `yaw_rate`, `conveyor`, and `pan_deg` forwarded to EV3 | Operator switches to `AUTO` (`gyro_drift_ok` & `pan_homed` & active heartbeat) |
| **`SEARCH`** | `AUTO` active, $\bar{w}_C \ge 0.82$, no valid trash target | Gyro-stabilized 8 s cruise (`throttle = 0.35`, `pan_deg = 0°`, `conveyor = OFF`) alternating with `2.5 s` `±35°` hull yaw scan; `-72 dBm` RSSI soft turn-back | Valid `trash` target (`box_w <= max_intake_w`) persists $\ge 3$ frames → `APPROACH`; shore/blob/canopy → `AVOID_SHORE` |
| **`APPROACH`** | Valid in-water `trash` target locked by IoU/centroid tracker | Visual servoing: steering error $e_x = \frac{x_c - W/2}{W/2}$ drives `yaw_rate = Kp * e_x`; throttle `0.25–0.45`; `pan_deg = 0°` | Intake zone ($y_2 > 0.82H$, $|e_x| < 0.22$) → `COLLECT`; oversized/lost $>1.5\text{ s}$ → `SEARCH`; shore → `AVOID_SHORE` |
| **`COLLECT`** | Target reached intake zone ($y_2 > 0.82H$, centered) | **Tunable `5.0–7.0 s` Blind-Feed Window** (tuned to **36 in / 91.4 cm** hull conveyor length): Lock EV3 Gyro heading (`yaw_rate = 0`), creep (`throttle = 0.22`), `conveyor = ON (100%)`. EV3 monitors jam | `timer >= T_collect` (`5.0–7.0s`) & `count % K == 0` → `CHECK_BIN`; else → `SEARCH`; shore → `AVOID_SHORE` |
| **`CHECK_BIN`** | Every `K=2..3` `COLLECT` cycles (or conveyor stall) with $\bar{w}_C \ge 0.85$ | Stop (`throttle = 0`, `conveyor = OFF`), pan `outD +180°`, measure HSV matte-liner occlusion across 3 frames, pan back to `0°` (`±3°`) | `occluded_pct > 70%` → `RETURN_HOME`; `<= 70%` → `SEARCH`; pan fault → `FAIL_SAFE_HALT` |
| **`AVOID_SHORE`** | Near-field shore/log blob/canopy threshold violated | Stop/brief reverse (`-0.25` if critical); compare $\bar{w}_L$ vs $\bar{w}_R$; Gyro turn `105°–135°` (or `160°–180°` reverse+escape if `>=3` hits in `20s`); `conveyor = OFF` | Target gyro angle completed AND $\bar{w}_C \ge 0.82$ → `SEARCH` (or `RETURN_HOME` if homing) |
| **`RETURN_HOME`** | `BIN_FULL`, `battery_v < 6.8V (5s)`, or UI `RETURN_HOME` | Ignore trash, `conveyor = OFF`, `pan_deg = 0°`, gyro turn toward `home_bearing`, gentle `±35°` hull yaw scan every `6s`, visually servo to A3 AprilTag (`36h11` ID `0`) | Tag distance $d_{\text{tag}} \le 1.5\text{ m}$ (or `45s` timeout) → **`DOCK_WAIT`** |
| **`DOCK_WAIT`** | Arrived at `~1.5 m` AprilTag standoff (or `45s` search fallback) | `throttle = 0`, `yaw_rate = 0`, `conveyor = OFF`, `pan_deg = 0°`, bright UI alert `ARRIVED AT DOCK` | Operator takes `MANUAL` or recovers boat |

### Conveyor Jam Recovery (EV3 Local Reflex)
While `conveyor = ON`, the EV3 50 Hz loop compares actual motor tachometer speed (`motor.speed`) against commanded speed:
- **Jam Trigger:** `abs(actual_speed) < 0.25 * target_speed` continuously for **`0.6 s`**.
- **Reflex Action:** Pause 0.1 s → run conveyor in **reverse at 60% power for `0.8 s`** → resume forward.
- **Max Retries:** Up to **2 jam-clear attempts** per `COLLECT` cycle; if still jammed on the 3rd attempt, halt conveyor motor (`conveyor_fault = True`) and alert the Web Dashboard.

---

## 4. Pi 5 ↔ EV3 USB Ethernet Protocol

The Pi 5 (USB Host, static IP `10.42.0.1`) and EV3 (`ev3dev` `usb0`, static IP `10.42.0.2`) communicate over **UDP (or persistent TCP) at 10–20 Hz** with compact JSON frames:

### Pi 5 → EV3 Command Packet (`10–20 Hz`)
```json
{
  "seq": 1428,
  "mode": "AUTO",
  "throttle": 0.35,
  "yaw_rate": -0.20,
  "conveyor": 1,
  "pan_deg": 0,
  "gyro_reset": false
}
```
- `throttle` $\in [-1.0, 1.0]$: Base forward/reverse thrust.
- `yaw_rate` $\in [-1.0, 1.0]$: Desired turn rate (or target heading delta); EV3 mixes differential thrust (`left = throttle + pid_yaw`, `right = throttle - pid_yaw`) clamped to $[-1.0, 1.0]$ and stabilized by the EV3 Gyro.
- `conveyor` $\in \{-1, 0, 1\}$: Reverse / Off / Forward intake.
- `pan_deg` $\in \{0, 180\}$: Fixed two-position camera head on `outD` (`0` = Front forward view, `180` = Back bin inspection; values $\ge 90^\circ$ snap to `180`, values $< 90^\circ$ snap to `0` to protect the CSI ribbon).

### EV3 → Pi 5 Telemetry Packet (`20 Hz`)
```json
{
  "seq_ack": 1428,
  "gyro_yaw_deg": 42.6,
  "gyro_rate_dps": -1.2,
  "gyro_drift_ok": true,
  "left_rpm": 118,
  "right_rpm": 124,
  "conveyor_rpm": 140,
  "conveyor_jam": false,
  "prop_stall": false,
  "pan_deg": 0.5,
  "pan_homed": true,
  "battery_v": 7.82,
  "watchdog_tripped": false
}
```

### EV3 Local 50 Hz Loop Guarantees
1. **Gyro Heading Hold & Boot Drift Check:** When `abs(yaw_rate) < 0.05` and `abs(throttle) > 0.05`, the EV3 locks onto the current `gyro_yaw_deg` setpoint and uses a PD loop across Left/Right Large Motors. On boot, EV3 verifies stationary `abs(gyro_rate_dps) <= 1.0` for `2.0 s` before setting `gyro_drift_ok: true`.
2. **Thrust Slew-Rate Limiting:** Smoothly ramp `outA`/`outB` duty cycle across 50 Hz ticks so the water inertia of the **36 in × 19 in** catamaran accelerates/reverses smoothly without stalling or spiking the LEGO Large Motors.
3. **Fixed Two-Position Camera Head (`outD`):** At startup, `outD` homes gently against the mechanical `0°` Front stop, resets encoder `0°`, and enforces fixed two-position stops (`0°` Front / `180°` Back — never negative or >180°).
4. **Watchdog Cut-off:** If `(now - last_valid_packet_time) > 1.0 s`, EV3 immediately sets all 4 motor ports (`outA`–`outD`) to `0` duty cycle and sets `watchdog_tripped: true` until fresh packets resume.
