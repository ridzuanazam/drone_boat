# Phased Workflow & Execution Roadmap

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[01-AI-AND-DATASET-PIPELINE]] | [[02-FSM-CONTROL-SPEC]] | [[04-OPERATIONAL-RULES-AND-RECOVERY]] | [[PROJECTS]]  
**Date:** 2026-12-03

---

## Overview

Because the catamaran hull and central conveyor belt are already built (or nearly finished), this roadmap sequences **electronics bring-up and boat-mounted data collection first**, followed by **Colab/Kaggle TensorFlow training**, **swimming pool closed-loop validation**, and finally **calm outdoor lake deployment**.

---

## Phase 1 — Electronics Integration, EV3-Pi5 Link, Manual Web UI & Data Capture
**Goal:** Turn the physical hull into a reliable manually driven boat with live video streaming and onboard dataset recording.

### Tasks
1. **Power & Physical Integration:**
   - Mount Pi 5 + AI Camera in a splash-proof forward housing (camera 30–40 cm above waterline, 15°–20° pitch down, clear view of intake).
   - Mount EV3 Brick on **separate** battery rail (`Rail B`) with USB data cable to Pi 5 (`Rail A`).
   - Wire Left/Right Thrust Large Motors (`outA`, `outB`), Conveyor Large Motor (`outC`), **Camera Pan Medium Motor (`outD`) with `0°` LEGO mechanical hard-stop**, and EV3 Gyro (`in1`).
   - Verify CSI-2 ribbon cable slack across full `[0°, +180°]` Front-to-Back sweep, line/paint the collection basket interior in a high-contrast matte color, and prepare a laminated **A3 AprilTag (`36h11`, ID `0`)** launch beacon.
2. **EV3 `ev3dev` Bring-Up:**
   - Flash `ev3dev` onto microSD, configure static USB Ethernet (`10.42.0.2`), verify SSH from Pi 5 (`10.42.0.1`).
   - Implement and bench-test the **50 Hz EV3 daemon**: differential motor mixing, Gyro heading hold + boot drift check, `outD` hard-stop homing, conveyor/prop stall reflex, and 1.0 s USB watchdog.
3. **Pi 5 Wi-Fi AP & Web Dashboard:**
   - Configure Pi 5 Wi-Fi Hotspot (`waste-boat-ap`) + FastAPI/WebSocket server.
   - Build mobile/laptop dashboard: Virtual joystick/WASD, `MANUAL`/`E-STOP` controls, 1.5 s heartbeat watchdog, live MJPEG/WebRTC camera feed, and **Record Dataset Clip** button (`2–5 FPS` frame saver).
4. **Water Test (Manual Only) & Raw Footage Capture:**
   - Test hull buoyancy, straight-line trim, conveyor pickup torque, and Wi-Fi range in swimming pool, then calm lake.
   - Record **600–900+ diverse frames** (~60% calm lake, ~40% swimming pool) covering trash targets, shoreline approaches, glare, shadows, and empty-water hard negatives; calibrate empty basket HSV range and verify OpenCV AprilTag detection range (`8–15 m`).

### Phase 1 Exit Criteria
- [ ] Boat drives reliably in `MANUAL` mode in water with zero Pi 5 brownouts.
- [ ] Disconnecting phone/laptop Wi-Fi stops all motors within **$\le 1.5\text{ s}$**; unplugging EV3 USB stops all motors within **$\le 1.0\text{ s}$**.
- [ ] Dataset of $\ge 600$ boat-mounted frames collected across both lake and pool.

---

## Phase 2 — Custom Dataset Curation, Model Training (Colab/Kaggle) & Edge Export
**Goal:** Train, quantize, and benchmark both TensorFlow AI models for the IMX500 NPU and Pi 5 CPU.

### Tasks
1. **Dataset Split & Labeling:**
   - Perform **clip-level** 70/15/15 Train/Val/Test split (zero frame-to-frame leakage).
   - Annotate single-class `trash` bounding boxes; use **SAM 2** + human QA to generate binary `water` vs. `non-water` masks.
2. **Model A (Trash Detector → IMX500 `.rpk`):**
   - Train TensorFlow detector (`320×320` or `416×416`) on Colab/Kaggle GPU with domain-safe augmentations.
   - Run **Sony MCT INT8 quantization** with 250 balanced Lake+Pool calibration frames → export `network.rpk`.
3. **Model B (Water Segmenter → Pi 5 `.tflite`):**
   - Train Keras `MobileNetV3-Small` + LR-ASPP/UNet (`256×256`) with BCE + Dice loss.
   - Export FP16 and INT8 `.tflite` models; benchmark with XNNPACK on Pi 5.
4. **Dry Bench Replay Validation:**
   - Replay held-out Lake & Pool test clips through the Pi 5 inference stack and verify HUD overlays (boxes, 3-sector water ratios, shoreline-trap filter).

### Phase 2 Exit Criteria
- [ ] `trash` recall $\ge 0.85$ on held-out test clips; false positive rate $< 5\%$.
- [ ] Water segmentation boundary mIoU $\ge 0.90$ and near-field false-water rate $< 2\%$.
- [ ] Full Pi 5 perception + FSM loop runs at **$\ge 8\text{ Hz}$** with CPU temp $< 75^\circ\text{C}$.

---

## Phase 3 — Autonomous FSM Integration & Controlled Swimming Pool Validation
**Goal:** Prove full closed-loop autonomous behavior (`SEARCH` → `APPROACH` → `COLLECT` → `AVOID_SHORE`) safely in a swimming pool.

### Tasks
1. **Deploy FSM & Tracker on Pi 5:**
   - Wire IMX500 detections + 3-sector TFLite water mask + temporal EMA/hysteresis into the 10 Hz FSM.
   - Tune approach visual servoing `Kp`, intake trigger row (`y2 > 0.82H`), and 5.0 s blind-feed timer.
2. **Pool Test A — Shoreline Avoidance:**
   - Drive boat directly toward pool walls head-on and at 45° angles in `AUTO` mode; verify zero wall touches across 10 consecutive runs.
3. **Pool Test B — Single & Multi-Trash Collection:**
   - Place floating plastic bottles, cups, and wrappers in the pool; verify `APPROACH` alignment, conveyor pickup during `COLLECT`, and automatic return to `SEARCH`.
4. **Pool Test C — Shoreline-Trap & Fail-Safe Drills:**
   - Place a bottle right against the pool wall and confirm `AVOID_SHORE` overrides `APPROACH`.
   - Test `E-STOP` and Wi-Fi disconnect mid-approach.
5. **Pool Test D — `CHECK_BIN` & `RETURN_HOME` Drills:**
   - Verify `outD` pans `+180°`, detects `>70%` filled basket via HSV occlusion, returns cleanly to `0° ± 3°`, homes toward the A3 AprilTag (`36h11`, ID `0`), and stops in `DOCK_WAIT` at `~1.5 m` standoff.

### Phase 3 Exit Criteria
- [ ] **10/10** successful wall-avoidance runs with zero collisions.
- [ ] **$\ge 80\%$** first-pass collection rate on floating bottles/cups in pool tests.
- [ ] Jam-reverse reflex, `CHECK_BIN` (`>70%` fill detection), and AprilTag `RETURN_HOME` → `DOCK_WAIT` verified.

---

## Phase 4 — Calm Outdoor Lake MVP Validation & Hard-Negative Iteration
**Goal:** Validate reliable autonomous operation in real outdoor lake conditions and close any remaining domain gaps.

### Tasks
1. **Tethered / Short-Range Lake Shakedown:**
   - Run `AUTO` mode near shore (operator standing within 15–25 m Wi-Fi range) while logging telemetry, HUD frames, and FSM state transitions.
2. **Hard-Negative Fine-Tuning:**
   - Harvest any false-positive trash triggers (sun sparkles, leaves, wave crests) or shoreline misclassifications (tree reflections, dark mud banks) from Lake Run 1.
   - Fine-tune Model A & Model B in Colab and re-export `.rpk` / `.tflite`.
3. **Final MVP Acceptance Trial:**
   - Continuous 10–15 minute autonomous lake patrol + collection run demonstrating stable heading hold, safe bank avoidance, and live dashboard telemetry.

### Phase 4 Exit Criteria
- [ ] Zero shoreline/bank collisions during autonomous lake patrol.
- [ ] Successful autonomous detection, approach, and conveyor collection of real floating waste on the lake.
- [ ] Complete rule-based logs and final demonstration footage archived.
