# Waste Drone Boat — Phase 2 Autonomous Execution Runbook (Pool & Lake)

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[01-AI-AND-DATASET-PIPELINE]] | [[02-FSM-CONTROL-SPEC]] | [[04-OPERATIONAL-RULES-AND-RECOVERY]] | [[phase1-setup]] | [[PROJECTS]] | [[Raspberry Pi 5]] | [[IMX500]] | [[ev3dev]] | [[AprilTag]]  
**Repo Revision:** `ridzuanazam/drone_boat` → `main` (`cafa164`, PR #2 integrated & `42/42 pytest` passing)  
**Date:** 2026-12-23

> [!IMPORTANT]
> **Quick Connection & Safety Gate Cheat Sheet**
> - **Pi 5 Wi-Fi Hotspot:** SSID `waste-boat-ap` | Password `wastedrone` | IP `192.168.50.1` (`ridzuanazam@192.168.50.1`)
> - **EV3 Brick (USB):** `10.42.0.2` (`robot@10.42.0.2` | Password `maker`)
> - **Web Cockpit URL:** **`http://192.168.50.1:8000`**
> - **Power & Safety:** Keep Rail A (Pi 5) and Rail B (EV3) batteries isolated. Keep EV3 battery above **`6.8 V`** (`< 6.8 V` for 5 s triggers `RETURN_HOME`; `< 6.3 V` triggers `FAIL_SAFE_HALT`).
> - **Mandatory Progression (Never skip a gate):**  
>   `BOAT_AI=off` ([[phase1-setup]] manual check) → `bench_vision` (camera-only) → `BOAT_AI=shadow` (zero auto thrust) → `BOAT_AI=drive` (supervised autonomous pickup).

---

## Step 1: Sync Updated Code & Model Weights to [[Raspberry Pi 5]]

Switch your laptop Wi-Fi to **`waste-boat-ap`** (`wastedrone`).

### Option A — Copy from Laptop (`scp` in Windows PowerShell)
Do **not** copy `.venv/`, `tests/`, or `datasets/`.
```powershell
# 1. Copy updated Pi 5 runtime & pool_vision engine + profiles
scp -r "c:\Users\ASUS\ai-os\projects\waste-drone-boat\pi5" ridzuanazam@192.168.50.1:~/dev/drone_boat/
scp -r "c:\Users\ASUS\ai-os\projects\waste-drone-boat\pool_vision" ridzuanazam@192.168.50.1:~/dev/drone_boat/
scp "c:\Users\ASUS\ai-os\projects\waste-drone-boat\requirements.txt" ridzuanazam@192.168.50.1:~/dev/drone_boat/

# 2. Copy private local model weights (gitignored) into ~/dev/drone_boat/weights/
ssh ridzuanazam@192.168.50.1 "mkdir -p ~/dev/drone_boat/weights"
scp "c:\Users\ASUS\ai-os\projects\waste-drone-boat\weights\labels.txt" `
    "c:\Users\ASUS\ai-os\projects\waste-drone-boat\weights\packerOut.zip" `
    "c:\Users\ASUS\ai-os\projects\waste-drone-boat\weights\water_best.onnx" `
    ridzuanazam@192.168.50.1:~/dev/drone_boat/weights/
```

### Option B — `git pull` on Pi 5 (If Repo Has Internet)
```bash
cd ~/dev/drone_boat
git checkout main && git pull origin main
```
*(Still `scp` the 3 files in `weights/` from PowerShell above because `weights/` is gitignored.)*

### Verify Weights Arrived Intact (On Pi 5)
```bash
cd ~/dev/drone_boat
ls -lh weights/
```
**GO Gate:** You must see `labels.txt` (~6 B), `packerOut.zip` (~2.3 MB, intact zip), and `water_best.onnx` (~3.9 MB).

---

## Step 2: Install AI Dependencies & Package [[IMX500]] `.rpk` on Pi 5

SSH into the Pi 5 (`ssh ridzuanazam@192.168.50.1`):
```bash
cd ~/dev/drone_boat

# 1. Confirm .venv can see system picamera2 / imx500-all
#    (If .venv was created without --system-site-packages, recreate it with --system-site-packages)
grep -i "include-system-site-packages" .venv/pyvenv.cfg

# 2. Install ONNX Runtime + OpenCV headless + NumPy + Pillow
.venv/bin/python -m pip install -r pool_vision/requirements.txt

# 3. Package the IMX500 on-sensor model into weights/imx-pool/network.rpk
#    (Use a fresh output directory; remove weights/imx-pool first if re-packaging)
imx500-package -i weights/packerOut.zip -o weights/imx-pool
test -s weights/imx-pool/network.rpk && echo "OK: network.rpk ready"
```

**GO Gate:** `OK: network.rpk ready` prints with zero errors, and `.venv/bin/python -c "import cv2, onnxruntime, picamera2; print('OK')"` prints `OK`.

> [!WARNING]
> **Avoid mixing OpenCV wheels.** If `opencv-python` is already installed inside `.venv`, uninstall it before installing `opencv-contrib-python-headless` from `pool_vision/requirements.txt`.

---

## Step 3: Camera-Only Bench Verification (`bench_vision` — Motors Disconnected)

Keep **EV3 motor power physically disconnected** and stop any running `uvicorn` camera process first.

```bash
cd ~/dev/drone_boat

# Create local profile copies (never edit pool_vision/pool.json directly)
cp -n pool_vision/pool.json weights/pool-local.json
cp -n pool_vision/lake.json weights/lake-local.json

# Verify camera_boxes_rotate_180 is false for the first check, and calibrated is false
nano weights/pool-local.json
```

Run the 30-second perception-only benchmark (no EV3 client, no motor outputs):
```bash
cd ~/dev/drone_boat
export IMX500_RPK_PATH="$PWD/weights/imx-pool/network.rpk"
export WATER_ONNX="$PWD/weights/water_best.onnx"
export BOAT_PROFILE="$PWD/weights/pool-local.json"

.venv/bin/python -m pi5.bench_vision
```

### Inspect Results
```bash
LATEST=$(ls -dt pool_vision/runs/bench_* | head -n 1)
cat "$LATEST/timing.json"
ls -lh "$LATEST/"
```
Copy `$LATEST/*.jpg` to your laptop to inspect the bounding-box overlays:
```powershell
scp -r ridzuanazam@192.168.50.1:~/dev/drone_boat/pool_vision/runs/ .
```

**GO Gate:**
- `timing.json` reports `"perception_only_pass": true` (`consumed_hz >= 8`, `max_age_ms <= 125`, `max_gap_ms <= 125`, `missed == 0`).
- **Green box** = passed waterline/corridor/width checks; **orange box** = filtered out.
- Hold a bottle at **left, center, right** and **near, far**:
  - If boxes are exactly flipped 180°, set `"camera_boxes_rotate_180": true` in `weights/pool-local.json` and re-run `pi5.bench_vision`.
  - **Small-target recall check:** Per `WASTE_AI_Pi_Bench/evidence/IMX_check.txt`, the `320x320` IMX500 detector missed one small target in desktop testing (clip 3, frame 80). Confirm your actual pool bottles/cups trigger reliably before enabling `BOAT_AI=drive`. If recall is below `0.85`, swap in an updated `packerOut.zip` and repeat Step 2–3.

---

## Step 4: Physical Boat Calibration (`weights/pool-local.json`)

Edit `weights/pool-local.json` on the Pi 5 (`nano weights/pool-local.json`). **Keep `"calibrated": false` until Step 5 (`shadow`) passes.**

Every field below is enforced by `PoolAutopilot.__init__` in `pi5/autopilot.py`:

| Field | Required Rule | How to Measure on the Boat |
| :--- | :--- | :--- |
| `camera_boxes_rotate_180` | `true` or `false` | Determined in Step 3 (`bench_vision` overlay check). |
| `ref_500ml_px` | finite number `> 0` | Place a standard 500 ml bottle at the conveyor intake lip (`y2 ≈ 0.82 * 480 ≈ 394 px`). Measure its box pixel area `w * h`. |
| `capacity_units` | finite number `> 0` | Number of 500 ml bottle-equivalents that fill the collection basket to 100% (`RETURN_HOME` fires at `80%` fill). |
| `max_items` | integer `> 0` | Hard maximum item count before forcing `RETURN_HOME` (default `12`). |
| `collect_s` | `5 <= collect_s <= 7` | Blind-feed conveyor duration in seconds tuned to the 36 in / 91.4 cm hull conveyor (default `5`). |
| `tag_edge_m` | finite number `> 0` | Measure the black square outer edge of printed [[AprilTag]] `assets/apriltag/tag36h11_id0_A3.pdf` in meters. |
| `fx_px` | finite number `> 0` | Place the tag front-on at a known distance (e.g. `2.0 m`) and compute `fx_px = observed_tag_width_px * measured_distance_m / tag_edge_m`. Verify at 2 distances. |
| `home_deg` | `0 <= home_deg < 360` | EV3 gyro heading pointing straight toward the dock/recovery zone (usually `0` if you click `Zero Gyro` while facing the dock, or the measured bearing). |
| `roi`, `exclude`, `intake`, `corridor_half_px`, `width_by_row` | valid polygons / ascending `y` | Adjust to match your actual hull mask, unobstructed water ROI, intake center `[u, v]`, corridor half-width in pixels, and max intake mouth width by image row. |
| `calibrated` | `false` (for Step 5) → **`true`** (for Step 6) | Final safety latch blocking `BOAT_AI=drive` until commissioned. |

---

## Step 5: Shadow Mode Test (`BOAT_AI=shadow` — Zero Autonomous Motor Output)

Now connect the EV3 over USB (`10.42.0.2`). Keep the boat stationary for **2 seconds** on boot for the gyro drift check (`gyro_drift_ok: true`).

### Terminal 1 — Start [[ev3dev]] 50 Hz Motor Daemon
```bash
ssh ridzuanazam@192.168.50.1
ssh robot@10.42.0.2            # password: maker
python3 ev3_daemon.py --host 0.0.0.0 --port 5005
```
Wait for: `EV3 daemon listening on udp://0.0.0.0:5005`.

### Terminal 2 — Start Pi 5 Web Cockpit in `shadow` Mode
*(Always run with **one worker** — never pass `--workers > 1`.)*
```bash
ssh ridzuanazam@192.168.50.1
cd ~/dev/drone_boat

export IMX500_RPK_PATH="$PWD/weights/imx-pool/network.rpk"
export WATER_ONNX="$PWD/weights/water_best.onnx"
export BOAT_PROFILE="$PWD/weights/pool-local.json"
export BOAT_AI=shadow
export EV3_HOST=10.42.0.2

.venv/bin/python -m uvicorn pi5.server:app --host 0.0.0.0 --port 8000
```

### Verify in Browser & `/api/health`
1. Open **`http://192.168.50.1:8000`** on laptop/phone (connected to `waste-boat-ap`).
2. Confirm **MANUAL** driving (WASD/joystick + conveyor slider) works normally — manual controls stay live in `shadow` mode.
3. Click the mode toggle to enter **`AUTO`**:
   - Badge shows **`IMX500 + WaterNet ONNX`**.
   - Status line shows **`shadow · SHADOW: ... · 0 items · 0% full · <Hz> Hz`**.
   - `Return Home` button is visible; `Empty Bin` button is hidden.
4. Check `/api/health` in a third terminal on the Pi 5:
   ```bash
   curl -s http://127.0.0.1:8000/api/health | python3 -m json.tool
   ```
   **GO Gate (must ALL pass before Step 6):**
   - `ai.loop_hz >= 8` under live HUD load.
   - `ai.worst_sample_ms <= 125`.
   - `ai.vision_error` is `null`.
   - `cmd.throttle == 0.0`, `cmd.yaw_rate == 0.0`, `cmd.conveyor == 0` throughout `AUTO` in `shadow` mode.
   - Moving a joystick / pressing `WASD` immediately switches `AUTO` → `MANUAL` and clears actuators.
   - Clicking **`Return Home`** changes status to `SHADOW: Find tag` / `SHADOW: Tag 0`.
   - Clicking **`E-STOP`** latches `E-STOP` until **`Reset E-Stop`** is pressed.
   - Pointing at the pool wall/edge switches status to `SHADOW: AVOID_SHORE`.
   - Pointing at the A3 [[AprilTag]] ID `0` within `~1.5 m` during `RETURN_HOME` triggers `SHADOW: Tag at standoff - verify dock` (`DOCK_WAIT`).

---

## Step 6: Autonomous Pool Execution (`BOAT_AI=drive`)

> [!CAUTION]
> **Only run after Step 5 (`shadow`) passes cleanly and swimmers/bystanders are clear.** Keep a laptop/phone open on `http://192.168.50.1:8000` to keep the operator heartbeat alive (`> 1.5 s` loss triggers `WATCHDOG HALT` + `E-STOP` latch) and stay ready to press **`E-STOP`** or touch **WASD/joystick**.

1. **Enable the commissioning latch** in `weights/pool-local.json`:
   ```bash
   nano ~/dev/drone_boat/weights/pool-local.json
   # Change "calibrated": false  -->  "calibrated": true
   ```
2. **Keep Terminal 1 (`ev3_daemon.py`) running.** In **Terminal 2**, stop the shadow server (`Ctrl+C`) and relaunch with `BOAT_AI=drive`:
   ```bash
   cd ~/dev/drone_boat
   export IMX500_RPK_PATH="$PWD/weights/imx-pool/network.rpk"
   export WATER_ONNX="$PWD/weights/water_best.onnx"
   export BOAT_PROFILE="$PWD/weights/pool-local.json"
   export BOAT_AI=drive
   export EV3_HOST=10.42.0.2

   .venv/bin/python -m uvicorn pi5.server:app --host 0.0.0.0 --port 8000
   ```
3. **Place the boat in open pool water**, wait 2 s stationary (`gyro_drift_ok: true`), and if `home_deg` is `0`, point the bow toward the dock and tap **`Zero Gyro (Set Home 0°)`**.
4. **Tap `MANUAL` → `AUTO`**. Expected 7-state autonomous loop (see [[02-FSM-CONTROL-SPEC]]):
   1. **`SEARCH`:** 8 s forward cruise (`throttle = 0.35`) + 2.5 s `±35°` scan.
   2. **`APPROACH`:** After 3 matched trash frames inside the water corridor, steers onto target (`384 <= b <= 432`, `|dx| < 0.22`).
   3. **`COLLECT`:** Deterministic `5–7 s` blind-feed (`throttle = 0.22`, `yaw_rate = 0`, `conveyor = 1`). Requires forward conveyor RPM `>= 2.5 s` and bow clear.
   4. **`BIN_ACCOUNTING`:** Instantaneous update of `item_count` and `fill_pct`. At `fill_pct >= 80%` or `item_count >= max_items`, transitions to `RETURN_HOME`.
   5. **`AVOID_SHORE`:** Preempts pursuit when near-field water drops (`centre < 0.70` for 2 frames or `emergency < 0.65`), gyro pivots away until `centre >= 0.82`.
   6. **`RETURN_HOME` → `DOCK_WAIT`:** Triggered by `BIN_FULL`, `battery_v < 6.8 V` (5 s), or clicking **`Return Home`**. Stops at `<= 1.5 m` from [[AprilTag]] ID `0` (or `45 s` timeout).
5. **Unload & reset:** Switch to **`MANUAL`**, unload the basket, and tap **`Empty Bin`** (only works while stopped in `MANUAL`).

### Emergency Stop / Revert to Pure Manual Mode
- **Instant pause:** Press **`E-STOP`** or touch any joystick/WASD key. Inspect the fault, then press **`Reset E-Stop`** in `MANUAL`.
- **Disable AI completely (back to [[phase1-setup]]):**
  ```bash
  unset BOAT_AI IMX500_RPK_PATH WATER_ONNX BOAT_PROFILE
  EV3_HOST=10.42.0.2 .venv/bin/python -m uvicorn pi5.server:app --host 0.0.0.0 --port 8000
  ```

---

## Step 7: Lake Testing & Execution (`domain: "LAKE"`)

The codebase accepts `"domain": "LAKE"` in `PoolAutopilot` and automatically reads Linux `/proc/net/wireless` to enforce the **`-72 dBm` Wi-Fi RSSI soft geofence** (see [[02-FSM-CONTROL-SPEC]] and [[04-OPERATIONAL-RULES-AND-RECOVERY]]).

1. **Collect Lake frames (if Lake water/trash differs from Pool):** Run in `BOAT_AI=off` and record clips via the Web UI Clip Recorder (`datasets/raw/`) covering shorelines, tree reflections, sun glare, and floating bottles. Fine-tune/re-export `water_best.onnx` and `packerOut.zip` into `weights/lake/` if needed.
2. **Calibrate `weights/lake-local.json`:**
   ```bash
   cp -n pool_vision/lake.json weights/lake-local.json
   nano weights/lake-local.json   # fill Step 4 fields; keep calibrated: false first
   ```
3. **Run Step 3 (`bench_vision`) and Step 5 (`BOAT_AI=shadow`)** with:
   ```bash
   export BOAT_PROFILE="$PWD/weights/lake-local.json"
   ```
4. **Verify live Wi-Fi RSSI telemetry on Pi 5:**
   ```bash
   cat /proc/net/wireless
   curl -s http://127.0.0.1:8000/api/health | python3 -c "import sys,json; print(json.load(sys.stdin)['ev3'].get('wifi_rssi'))"
   ```
   - When RSSI stays `< -72 dBm` for `3 s`, `Mission` automatically biases toward `home_deg` (`"Weak signal"`), clearing once RSSI recovers to `>= -66 dBm`.
   - Operator Wi-Fi heartbeat timeout (`> 1.5 s`) still unconditionally triggers `FAIL_SAFE_HALT` as Priority 0.
5. **Only after Lake `shadow` passes:** set `"calibrated": true` in `weights/lake-local.json` and run `BOAT_AI=drive`. Keep a retrieval line/manual boat ready on open water.

---

## Troubleshooting Quick Reference

| Symptom / Error | Cause | Fix |
| :--- | :--- | :--- |
| `ValueError: Drive requires a commissioned POOL or LAKE profile` | `calibrated` is `false` or `domain` is invalid | Complete Step 4 calibration and set `"calibrated": true` only after Step 5 passes. |
| `ValueError: Calibrate bottle, tag, home bearing and bin...` | A numeric field (`ref_500ml_px`, `fx_px`, `tag_edge_m`, `home_deg`, `collect_s`) is `null` or out of range | Populate all fields in Step 4 (`collect_s` must be `5–7`). |
| `Wait for fresh, steady >=8 Hz vision and control` | `< 30` frames warmed up, frame age `> 125 ms`, or Pi 5 CPU overloaded | Wait ~5 s after startup; confirm `pi5.bench_vision` passes `>= 8 Hz` and close extra apps/browser tabs. |
| `EV3 link, gyro, battery or motor fault` | `ev3_daemon.py` stopped, USB age `> 0.25 s`, `gyro_drift_ok` false, `battery_v < 6.3 V`, or conveyor jam | Verify Terminal 1 is running, charge/replace Rail B battery, keep boat still 2 s on boot, clear conveyor jam. |
| `Check IMX scale/order` or `Out-of-frame box` | Wrong `.rpk` export format or `camera_boxes_rotate_180` mismatch | Verify `packerOut.zip` is an Ultralytics XYXY IMX export (`320` or `640`) and re-run Step 3. |
| Boat stuck in `FAIL_SAFE_HALT` after an `AUTO` error | Safety latch engaged (`estop_latched = True`) | Read `ai.error` in Web UI, resolve root cause, then click **`Reset E-Stop`** in **`MANUAL`**. |
| `ModuleNotFoundError: No module named 'cv2'` / `'onnxruntime'` | Dependencies not installed in `.venv` | Run `.venv/bin/python -m pip install -r pool_vision/requirements.txt` (Step 2). |
