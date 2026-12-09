# Operational Rules, Edge-Case Defenses, Homing & Failure Recovery

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[01-AI-AND-DATASET-PIPELINE]] | [[02-FSM-CONTROL-SPEC]] | [[03-PHASED-WORKFLOW-ROADMAP]] | [[PROJECTS]]  
**Date:** 2026-12-03  
**Status:** Design Locked (Round 2 Deep-Dive)

---

## 1. Free-Roam Search & Trash Discovery (`SEARCH`)

Without GPS or an absolute magnetometer compass, a naive straight-line patrol traps the boat bouncing back and forth in the same cove or causes it to drift outside Wi-Fi range. The `SEARCH` state combines **Gyro Bounce-and-Sweep**, **Asymmetric Shore Bounce**, **Corner-Escape**, and a **Wi-Fi RSSI Soft Geofence**.

### A. Gyro Bounce-and-Sweep Patrol
- **Cruise Leg (`8.0 s`):** Hold current EV3 Gyro target heading (`throttle = 0.35`, `conveyor = OFF`, camera turret `pan_deg = 0°`).
- **Visual Scan Pause (`~2.5 s`):** Every `8.0 s` of clear cruising without a locked target, slow to `throttle = 0.10` and perform a gentle **`±35°` hull Gyro yaw sweep** (`pan_deg` stays fixed at `0°` Front) to widen horizontal discovery without wasting battery on full spins.
- **Asymmetric Shore Bounce:** Whenever `AVOID_SHORE` triggers, instead of a $180^\circ$ U-turn, turn **`105°–135°`** toward whichever side has higher open-water ratio ($\bar{w}_L$ vs. $\bar{w}_R$). Because the bounce angle is non-supplementary, the catamaran traces a non-repeating billiard coverage pattern across lakes and rectangular pools.

### B. Corner-Escape Maneuver
- **Trigger:** `AVOID_SHORE` activates **$\ge 3$ times within `20 s`**.
- **Action:** Pause `0.2 s` → reverse (`throttle = -0.25`) for **`2.0 s`** → execute a **`160°–180°`** EV3 Gyro pivot toward the highest open-water sector → reset corner counter and resume `SEARCH`.

### C. Wi-Fi RSSI Soft Geofence
- **Signal Monitor:** Pi 5 samples connected operator station RSSI at `2 Hz` (`iw dev wlan0 station dump` or `hostapd_cli`).
- **Soft Turn-Back Trigger:** If `RSSI < -72 dBm` continuously for **`3.0 s`** (well before the ~`-85 dBm` disconnect cliff), override the `SEARCH` heading setpoint by turning toward the estimated launch/home bearing (`atan2(-y_est, -x_est)` or fallback `180°` relative to launch gyro `0°`) until `RSSI >= -66 dBm`.

---

## 2. Collision Avoidance Edge-Case Defenses (Balanced 3-Layer Filter)

A single forward monocular camera on open water faces glare, reflections, floating logs, and low branches. We apply a **3-layer defense** before feeding occupancy/target signals to the FSM:

### Layer 1 — Sun Glare & Tree Reflection Filtering
1. **Dataset Ground Truth:** In custom lake & pool labeling, specular sun sparkles and calm tree/sky reflections *on the water surface* are explicitly labeled `WATER` (`1`).
2. **Morphological Cleanup + Temporal Smoothing:** Run morphological opening/closing on the `256×256` binary water mask to discard isolated non-water speckles (`< 2–3%` sector area), then apply 3-frame EMA ($\alpha = 0.4$) and Schmitt-trigger hysteresis (`enter < 0.70`, `exit >= 0.82`).

### Layer 2 — Floating Logs, Ducks & Oversized-Trash Guard
1. **Floating Obstacle Check:** Any contiguous `NON-WATER` blob inside the near-field water ROI covering **`> 4%` of ROI area** OR **`> 12%` of frame width** that persists for **`≥ 3` consecutive frames** is promoted to a **Hard Floating Obstacle** and triggers `AVOID_SHORE`—even if the outer shoreline looks clear.
2. **Oversized-Trash Guard:** Before `APPROACH` locks onto an IMX500 `trash` bounding box $(x_1, y_1, x_2, y_2)$, check its pixel width $w_{\text{box}} = x_2 - x_1$ against the calibrated conveyor mouth clearance (inner channel of the **19 in / 48.3 cm** catamaran beam) at row $y_2$:
   $$w_{\text{box}} > w_{\text{max\_intake}}(y_2)$$
   If wider than the gap between the twin hulls/conveyor chute (e.g., large branch, buoy, or big foam slab), **reject it as uncollectable** and route around it via `AVOID_SHORE`.

### Layer 3 — Overhanging Branches & Shoreline Standoff
- **Conservative Standoff:** Calibrate the near-field trapezoid (`y = 0.45H` to `0.95H`) so `w_C < 0.70` triggers `AVOID_SHORE` at roughly **`~2.2–2.5 m` physical distance** (~2.5× the **36 in / 91.4 cm** hull length) so the stern swings cleanly clear during `105°–135°` turns.
- **Upper-Center Canopy Band:** Monitor the upper-center strip (`y = 0.20H..0.45H`, center 40% width). If `non_water_ratio > 0.55` in this band while the boat is near shore, treat it as a low overhanging tree branch/pier and trigger `AVOID_SHORE` early.

---

## 3. Trash Storage Fullness Detection (`CHECK_BIN` — Pure Classical CV)

Adding a **LEGO EV3 Medium Motor (`outD`)** as a camera pan turret replaces blind guesswork with direct visual inspection of the collection basket—without adding any extra sensors or training a third ML model.

### Hardware & Ribbon Cable Protection
- **Boot Hard-Stop Homing:** Mount a fixed LEGO beam stop at `0°` (dead-ahead forward). At startup, `ev3dev` gently rotates `outD` at low torque (`20%` power) until motor stall against the hard stop, resets encoder `pan_deg = 0`, and backs off `2°` for tension-free alignment.
- **Fixed Two-Position Stops Only:** The camera head only switches between two fixed stops: **`0°` (Front forward view)** and **`+180°` (Back bin inspection)**, reversing back to `0°`. Intermediate side angles and continuous $360^\circ$ rotation are forbidden in software so the CSI-2 ribbon cable never twists or snaps.

### `CHECK_BIN` Execution Protocol (Pure Classical CV Fill-Ratio)
1. **Trigger Cadence:** Enter `CHECK_BIN` automatically after every **`K = 2` (or `3`)** completed `COLLECT` cycles, OR immediately if a `COLLECT` cycle experiences a conveyor encoder back-pressure stall.
2. **Safe Stop Pre-Condition:** Only start pan if the boat is in verified open water ($\bar{w}_C \ge 0.85$). Command `throttle = 0`, `yaw_rate = 0`, `conveyor = OFF` and wait `0.4 s` for settle.
3. **Inspection:** Pan `outD` to `+180°` (facing rear basket), wait `0.3 s` settle, capture 3 frames.
4. **Matte Liner HSV Occlusion Test:** The collection basket interior is lined/painted a solid high-contrast matte color (e.g., **matte bright yellow** or **matte black**):
   - Crop fixed **Basket Interior ROI** (`x_min, y_min, x_max, y_max`).
   - Convert to HSV and count pixels matching the calibrated empty-liner HSV range (`[H_min..H_max, S_min..S_max, V_min..V_max]`).
   - Compute occlusion:
     $$\text{occluded\_pct} = 1 - \frac{\text{count}(\text{pixel} \in \text{HSV}_{\text{liner}})}{\text{area}(\text{ROI}_{\text{basket}})}$$
   - **Decision:** If median `occluded_pct > 0.70` across 3 frames → set **`BIN_FULL = True`**; else `BIN_FULL = False`.
5. **Mandatory Return to `0°`:** Command `outD` back to `0°`. Verify `abs(pan_deg) <= 3°` within `3.0 s` before any thrust motor may run. (Failure triggers `FAIL_SAFE_HALT`—never drive blind!)

---

## 4. Coming Home Process (`RETURN_HOME` → `DOCK_WAIT` without GPS)

### Triggers
- `BIN_FULL == True` (from `CHECK_BIN`)
- EV3 `LOW_BATTERY` (`battery_v < 6.8 V` continuously for `5.0 s`)
- Operator clicks **`RETURN_HOME`** on the Web Dashboard

### Launch Calibration & Dead-Reckoning Bearing
- Before starting `AUTO` at the shore/poolside, face the catamaran toward open water and press **`SET HOME / ZERO GYRO`** (resets `gyro_yaw_deg = 0°` and `(x_est, y_est) = (0, 0)`).
- During navigation, Pi 5 integrates forward speed (from `(left_rpm + right_rpm)/2`) and `gyro_yaw_deg` at `10 Hz` to maintain a rough dead-reckoning position `(x_est, y_est)` and estimated Home bearing $\theta_{\text{home}} = \operatorname{atan2}(-y_{\text{est}}, -x_{\text{est}})$ (falling back to $180^\circ$ if odometry is unreliable).

### Visual Homing Beacon: A3 AprilTag (`36h11`, ID `0`)
- Place a waterproof laminated **A3 AprilTag (`tag36h11`, ID `0`, physical width $W_{\text{tag}} \approx 0.25\text{ m}$)** at the launch bank/pool edge, ~30–60 cm above water facing the lake.
- OpenCV's `cv2.aruco` / `pupil-apriltags` detects it in **`< 10 ms`** on Pi 5 CPU at **~8–15 m** range without any extra ML model.

### Homing Execution Sequence
1. **Ignore Trash:** Lock out `APPROACH` and `COLLECT`; keep `conveyor = OFF`.
2. **Coarse Gyro Homing:** Pivot to $\theta_{\text{home}}$ and cruise at `throttle = 0.35` with `AVOID_SHORE` active (`pan_deg = 0°` Front), performing a gentle `±35°` hull Gyro yaw scan every `6 s` to spot the AprilTag early.
3. **AprilTag Visual Servoing:** Once ID `0` is locked:
   - Steer yaw toward tag center (`e_x`).
   - **Narrow Corridor Relaxation:** Allow approaching the shoreline ONLY along the narrow heading corridor aligned with the AprilTag while keeping lateral collision checks active.
4. **Metric Standoff Stop (`DOCK_WAIT`):** Estimate tag distance using calibrated focal length $f_x$:
   $$d_{\text{tag}} = \frac{f_x \cdot W_{\text{tag}}}{w_{\text{px}}}$$
   When $d_{\text{tag}} \le 1.5\text{–}1.8\text{ m}$ (comfortable bow clearance for the **36 in** hull, or `w_px >= w_stop_px`) → stop all motors, hold **`DOCK_WAIT`**, and display bright Web UI banner: **`ARRIVED AT DOCK — READY FOR PICKUP / MANUAL`**.
5. **Search Timeout Fallback:** If `RETURN_HOME` runs for `> 45 s` without spotting the AprilTag (or approaches shoreline without seeing the tag), halt in safe water (`DOCK_WAIT` / `HOLD_WAIT`) and alert the operator to drive in manually.

---

## 5. Worst-Case Scenarios & Strict Tiered Failure Recovery

Under our **Strict Tiered Recovery Policy**, minor mechanical/navigation hiccups auto-recover once or twice, while **any blind-driving fault, critical battery, or loss of operator link (>1.5 s) immediately triggers `FAIL_SAFE_HALT`** (even during `RETURN_HOME`).

| Failure Scenario | Detection Signal | Tier | Immediate Automated Action | Resume / Recovery Condition |
| :--- | :--- | :---: | :--- | :--- |
| **Wi-Fi Signal Loss** | Operator WebSocket ping missing `> 1.5 s` (in `MANUAL`, `AUTO`, or `RETURN_HOME`) | **Tier 2** | `FAIL_SAFE_HALT`: All motors = `0`, conveyor `OFF` | Operator reconnects & clicks `RESET / MANUAL` |
| **EV3 USB Link Drop / Pi 5 Crash** | EV3 receives no valid packet for `> 1.0 s` | **Tier 2** | EV3 independent watchdog cuts all 4 motor ports (`0`) | USB link restored & fresh heartbeat packets |
| **Camera Frame Freeze / CSI Drop** | No new IMX500 frame/metadata for `> 1.0 s` | **Tier 2** | `FAIL_SAFE_HALT` + Dashboard `CAMERA FAULT` alarm | Camera stream healthy + operator reset |
| **Pan Turret Jam / Cable Risk** | After `CHECK_BIN` or scan, `abs(pan_deg) > 3°` after `3.0 s` | **Tier 2** | Lock thrust motors `0`, attempt 1 gentle `0°` re-home; if still off → `FAIL_SAFE_HALT` | Manual turret inspection & re-home |
| **EV3 Gyro Runaway Drift** | During `AUTO` arming check, `abs(gyro_rate) > 1.0°/s` while stationary for `2.0 s` | **Tier 2** | Refuse `AUTO` engagement; alert `GYRO DRIFT — REBOOT/RECALIBRATE EV3` | Stationary EV3 gyro reset / power cycle |
| **Conveyor Jam (Stick / Bag)** | `abs(conveyor_rpm) < 0.25 * target` for `> 0.6 s` | **Tier 1** | Pause `0.1 s` → Reverse `60%` for `0.8 s` → retry forward (max `2×`) | Clears itself; if 3rd stall → `conveyor_fault` + `CHECK_BIN` |
| **Propeller Weed / Plastic Tangle** | Thrust `left_rpm` or `right_rpm` `< 20%` target for `1.0 s` while `throttle > 0.25` | **Tier 1 → 2** | 1× reverse pulse (`-0.50` for `0.8 s`); if still stalled on retry → `FAIL_SAFE_HALT` | Clear prop manually + operator reset |
| **Corner Trap** | `AVOID_SHORE` triggers `≥ 3×` in `20 s` | **Tier 1** | Reverse `2.0 s` (`-0.25`) + `160°–180°` gyro pivot to open water | Automatically resumes `SEARCH` |
| **Wedged / Grounded** | `AVOID_SHORE` triggers `≥ 5×` in `35 s` (escape failed) | **Tier 2** | `FAIL_SAFE_HALT` + Dashboard `BOAT WEDGED` alarm | Operator `MANUAL` reverse/pickup |
| **EV3 Low Battery** | `battery_v < 6.8 V` for `5.0 s` | **Tier 1** | Auto-trigger `RETURN_HOME` + UI warning | Recharge/swap EV3 battery |
| **EV3 Critical Battery / Pi 5 Brownout** | `battery_v < 6.3 V` for `2.0 s` (or Pi 5 `vcgencmd` undervoltage) | **Tier 2** | `FAIL_SAFE_HALT` (protect Li-ion & SD card) | Immediate shore recovery & battery swap |

---

## 6. Master Formal Rule-Based Workflow Table

The 10 Hz Pi 5 decision loop evaluates rules strictly in **descending priority order (`P0` → `P8`)** on every tick. The first matching rule wins.

| Rule ID | Priority | Current State(s) | Exact Condition (`IF`) | Next State & Action (`THEN`) |
| :--- | :---: | :--- | :--- | :--- |
| **`R01`** | `P0` | `ANY` | `ui_estop == True` OR `wifi_hb_age > 1.5s` OR `ev3_usb_age > 1.0s` OR `cam_frame_age > 1.0s` OR `battery_v < 6.3V (2s)` | → **`FAIL_SAFE_HALT`**: `throttle=0, yaw=0, conveyor=0`, raise UI alarm |
| **`R02`** | `P0` | `ANY` | `pan_fault == True` (`pan_deg` not within `0° ± 3°` after `3.0s` return) OR `prop_stall_persistent == True` OR `shore_hits_35s >= 5` | → **`FAIL_SAFE_HALT`**: Lock all motors `0`, require operator inspection |
| **`R03`** | `P1` | `ANY` (except `R01` active) | `mode == MANUAL` OR operator touches Web joystick/WASD | → **`MANUAL`**: Forward operator `throttle, yaw_rate, conveyor, pan_deg` directly to EV3 |
| **`R04`** | `P1` | `MANUAL` | Operator clicks `START AUTO` AND `gyro_drift_ok == True` AND `pan_homed == True` AND `wifi_hb_ok` | → **`SEARCH`**: Reset `bin_check_counter=0`, set `pan_deg=0`, cruise open water |
| **`R05`** | `P2` | `SEARCH, APPROACH, COLLECT` | `shore_hits_20s >= 3` | → **`AVOID_SHORE` (Corner Escape)**: Reverse `-0.25` for `2.0s`, gyro pivot `160°–180°` toward `max(w_L, w_R)` |
| **`R06`** | `P2` | `SEARCH, APPROACH, COLLECT, RETURN_HOME` | `w_C < 0.70` OR (`w_L < 0.55` AND `w_R < 0.55`) OR `w_emerg < 0.65` OR `floating_obs_blob` OR `canopy_band > 0.55` *(relaxed in narrow AprilTag corridor during `RETURN_HOME`)* | → **`AVOID_SHORE`**: `conveyor=0`, stop/reverse if critical, gyro turn `105°–135°` toward `max(w_L, w_R)` until `w_C >= 0.82` |
| **`R07`** | `P3` | `AUTO` (`SEARCH, APPROACH, COLLECT`) | `bin_full == True` OR `battery_v < 6.8V (5s)` OR `ui_return_home == True` | → **`RETURN_HOME`**: `conveyor=0`, ignore trash, gyro pivot toward `home_bearing` |
| **`R08`** | `P3` | `RETURN_HOME` | `apriltag_id0_locked == True` AND `d_tag <= 1.5m` | → **`DOCK_WAIT`**: `throttle=0, yaw=0, conveyor=0`, alert `ARRIVED AT DOCK` |
| **`R09`** | `P3` | `RETURN_HOME` | `apriltag_id0_locked == True` AND `d_tag > 1.5m` | Stay **`RETURN_HOME`**: Visual servo yaw to tag center (`e_x`), `throttle=0.30` |
| **`R10`** | `P3` | `RETURN_HOME` | `apriltag_id0_locked == False` AND `return_timer <= 45s` | Stay **`RETURN_HOME`**: Cruise toward `home_bearing` (`throttle=0.35`, `pan_deg=0°`), gentle `±35°` hull yaw scan every `6s` |
| **`R11`** | `P3` | `RETURN_HOME` | `return_timer > 45s` without AprilTag lock | → **`DOCK_WAIT` (`HOLD_WAIT`)**: Stop motors safely, alert operator `TAG NOT FOUND — TAKE MANUAL` |
| **`R12`** | `P4` | `COLLECT` (done) | `collect_timer >= 5.0s` AND (`collect_count % K == 0` OR `conveyor_stall_flag`) AND `w_C >= 0.85` | → **`CHECK_BIN`**: `throttle=0, conveyor=0`, wait `0.4s` → pan `outD +180°` → sample 3 frames |
| **`R13`** | `P4` | `CHECK_BIN` | `occluded_pct > 0.70` (median of 3 frames) | Pan `outD` to `0°` (`verify ±3°`), set `bin_full=True` → **`RETURN_HOME`** |
| **`R14`** | `P4` | `CHECK_BIN` | `occluded_pct <= 0.70` (median of 3 frames) | Pan `outD` to `0°` (`verify ±3°`), set `bin_full=False` → **`SEARCH`** |
| **`R15`** | `P5` | `APPROACH` | Tracked `trash` box enters intake (`y2 > 0.82H` AND `abs(e_x) < 0.22`) | → **`COLLECT`**: Lock gyro heading (`yaw=0`), `throttle=0.22`, `conveyor=1` for `5.0s` |
| **`R16`** | `P5` | `COLLECT` | `collect_timer >= 5.0s` AND `(collect_count % K != 0)` | Increment `collect_count`, `conveyor=0` → **`SEARCH`** |
| **`R17`** | `P5` | `COLLECT` (EV3 local 50 Hz) | `conveyor_rpm < 0.25 * target` for `0.6s` | Reverse conveyor `60%` for `0.8s` (max `2×`), else flag `conveyor_fault` |
| **`R18`** | `P6` | `APPROACH` | Tracked `trash` width `box_w > max_intake_w(y2)` OR bottom-center outside navigable water | Reject target as oversized/shore-trapped → **`SEARCH`** (or `AVOID_SHORE` if close) |
| **`R19`** | `P6` | `APPROACH` | Target lost `> 1.5s` | `conveyor=0` → **`SEARCH`** |
| **`R20`** | `P6` | `SEARCH` | Valid in-water `trash` box (`box_w <= max_intake_w`) persists `>= 3` frames | → **`APPROACH`**: Visual servo `yaw_rate = Kp * e_x`, `throttle = 0.25..0.45` |
| **`R21`** | `P7` | `SEARCH` | `wifi_rssi < -72 dBm` continuously for `3.0s` | Stay **`SEARCH`**: Bias gyro heading toward `home_bearing` until `RSSI >= -66 dBm` |
| **`R22`** | `P8` | `SEARCH` | Open water (`w_C >= 0.82`), no target | Gyro-locked cruise (`throttle=0.35`, `8.0s`, `pan_deg=0°`) alternating with `2.5s` `±35°` hull yaw scan |
