# Waste Drone Boat (`waste-drone-boat`) — Project Blueprint

**Related Nodes:** [[PROJECTS]] | [[Computer Vision]] | [[YOLO]] | [[Segmentation Models]] | [[2026-11-16-monocular-depth-estimation]] | [[01-AI-AND-DATASET-PIPELINE]] | [[02-FSM-CONTROL-SPEC]] | [[03-PHASED-WORKFLOW-ROADMAP]] | [[04-OPERATIONAL-RULES-AND-RECOVERY]]  
**Date:** 2026-12-03  
**Status:** Design & Rulebook Locked (Ready for Phase 1 Integration)

---

## 1. Project Scope & Target Environments

`waste-drone-boat` is an autonomous and manually steerable surface-cleaning catamaran (**36 in × 19 in / ~91.4 cm length × 48.3 cm beam**) equipped with a central conveyor belt suspended between its two hulls. Its goal is to navigate open calm water, detect floating trash, steer to align the central intake with the target, collect the debris onto the conveyor, and maintain a safe clearance from shorelines and pool walls using strictly constrained onboard hardware.

### Operating Environments (v1 MVP)
1. **Primary Target — Calm Outdoor Lake / Pond:** Natural freshwater, light ripples/wind drift, reflections of sky/trees, sunlit glare, vegetated or concrete banks, floating plastic bottles, cups, wrappers, and foam.
2. **Secondary Demo Target — Swimming Pool:** Controlled tiled water, crisp geometric pool edges, high-contrast reflections, indoor/outdoor lighting for safe closed-loop validation and live demonstrations.

### Hard Constraints
- **Zero extra perception sensors:** No GPS, no LiDAR, no ultrasonic sonar, no dedicated RC transmitter.
- **Onboard compute only:** All perception and decision logic runs locally on the boat during operation.
- **Manual + Autonomous duality:** An operator must be able to take instant manual control or trigger an emergency stop from shore.

---

## 2. Hardware Inventory, Layout & Power Separation

Because the hull and conveyor are already built (or nearly complete), electronics integration must strictly isolate high-current motor transients from sensitive compute rails.

| Component | Qty | Assigned Role | Interface | Power Rail |
| :--- | :---: | :--- | :--- | :--- |
| **Raspberry Pi 5 (8GB RAM)** | 1 | High-level AI brain, water segmentation, FSM control, Wi-Fi AP & Web Dashboard | USB-C power, CSI-2, USB-A host, Wi-Fi AP | **Rail A:** Dedicated 5V/5A USB-C Power Bank |
| **Raspberry Pi AI Camera (IMX500)** | 1 | RGB image capture + on-sensor INT8 NPU running floating trash detection | MIPI CSI-2 ribbon cable to Pi 5 | Powered via Pi 5 CSI-2 |
| **LEGO Mindstorms EV3 Brick** | 1 | Real-time 50 Hz deterministic controller (`ev3dev` Linux on microSD) | USB Ethernet (`usb0` / TCP-UDP) to Pi 5 | **Rail B:** EV3 7.4V Li-ion / 9V battery pack |
| **LEGO EV3 Large Motors** | 3 | 2× Differential thrust (Left/Right propellers or paddles), 1× Central conveyor drive (with built-in encoders) | EV3 Output Ports `outA` (Right), `outD` (Left), `outB` (Conveyor) | Rail B (via EV3 motor drivers) |
| **LEGO EV3 Medium Motor** | 1 | **Camera Head Flip Motor** (fixed two-position stop: `0°` Front forward view / `+180°` Back bin inspection — protects CSI ribbon) | EV3 Output Port `outC` | Rail B (via EV3 motor driver) |
| **LEGO EV3 Gyro Sensor** | 1 | Closed-loop heading hold against wind drift + deterministic angle turns (`AVOID_SHORE` / `SEARCH` / `RETURN_HOME`) | EV3 Input Port `in1` | Rail B (via EV3 sensor bus) |
| **A3 AprilTag Beacon (`36h11`, ID 0)** | 1 | Passive waterproof visual homing landmark placed at launch point on shore/poolside (~8–15 m OpenCV detection range) | Optical (via Pi AI Camera) | Passive (Zero Power) |

> [!IMPORTANT]
> **Power Rail Isolation:** Never power the Pi 5 from the EV3 or share motor batteries with the Pi 5. Motor stall spikes on LEGO Large Motors will cause voltage sags that brown out the Pi 5 or corrupt its SD card. Keep Rail A and Rail B electrically separate (connected only via the USB data cable).

### Camera Mounting Geometry, Hull Dynamics & Why Vision Beats MDE
- **Mount Position:** Elevated on the forward bridge between the two hulls, **35–45 cm above the waterline**, pitched **15°–20° downward** so the bottom of the frame terminates just ahead of the conveyor intake lip and the horizon sits in the upper ~20–25% of the frame. The 36 in deck length gives generous slack for the CSI-2 ribbon loop across the `outC` turret sweep.
- **36 in × 19 in Hull Dynamics Implications:**
  - **Wide 19 in (48.3 cm) Beam:** Gives a strong differential-thrust lever arm between `outD` (Left) and `outA` (Right) for crisp yaw authority.
  - **36 in (91.4 cm) Hull Length & Inertia:** Longer hull displacement increases water momentum and stern swing radius during turns → maintain a **`~2.2–2.5 m` shoreline standoff**, use **PWM slew-rate limiting** on `outD`/`outA` to prevent LEGO Large Motor stall/current spikes, and calibrate `max_intake_w(y2)` directly to the physical conveyor mouth width between the hulls.
- **Why Water Segmentation + Flat-Plane Geometry Beats MDE:** General-purpose [[Monocular Depth Estimation]] models (see [[2026-11-16-monocular-depth-estimation]]) suffer heavily on flat reflective water—mirroring trees or clouds tricks relative depth heads into predicting solid obstacles on open water, or failing to register smooth pool walls. Because a calm lake/pool lies on a **known horizontal water plane** relative to a fixed camera pitch, binary **water vs. non-water [[Segmentation Models]]** combined with lower-frame row geometry (Inverse Perspective Mapping / flat-water plane assumption) provides far more reliable shoreline clearance.

---

## 3. Dual-Processor System Architecture

The system splits responsibilities cleanly between **high-level visual reasoning (Pi 5 + IMX500)** and **deterministic real-time actuation (EV3 `ev3dev`)**. For the full visual wiring and dataflow diagram, see `diagrams/01-system-architecture.drawio`.

```mermaid
flowchart LR
    OP["Operator Phone / Laptop<br/>Web Dashboard (Joystick, AI HUD, Recorder)"]
    subgraph PI5["Raspberry Pi 5 (8GB) — Rail A (5V/5A)"]
        CAM["Pi AI Camera (IMX500 NPU)<br/>Trash BBoxes (.rpk @ >=20 FPS)"]
        SEG["Water Segmenter (.tflite)<br/>XNNPACK on Pi 5 CPU (@ 8-12 Hz)"]
        AUX["Classical CV Aux<br/>AprilTag 36h11 + HSV Bin Fill + RSSI"]
        FSM["8-State Control FSM + Watchdog<br/>(MANUAL / SEARCH / APPROACH / COLLECT / CHECK_BIN / AVOID_SHORE / RETURN_HOME / DOCK_WAIT)"]
        WEB["Wi-Fi AP + FastAPI/WebSocket Server"]
    end
    subgraph EV3["LEGO EV3 (ev3dev) — Rail B (7.4V/9V)"]
        LOOP["50 Hz Daemon<br/>Gyro Heading PID + Jam/Prop Stall + Pan Hard-Stop + 1.0s Watchdog"]
        MOT["Left/Right Thrust + Conveyor + Pan Turret (outC) + Gyro"]
    end

    OP <-->|"Wi-Fi Hotspot (10-20 Hz)"| WEB
    WEB <--> FSM
    CAM -->|"RGB Frame + Tensor Metadata"| SEG
    CAM -->|"RGB Frame"| AUX
    CAM -->|"Trash Detections"| FSM
    SEG -->|"3-Sector Water Mask + Canopy/Blob"| FSM
    AUX -->|"Tag Pose / Bin Occ% / RSSI"| FSM
    FSM -->|"USB Ethernet (10-20 Hz): throttle, yaw_rate, conveyor, mode"| LOOP
    LOOP -->|"Telemetry: gyro_yaw, motor_rpm, jam_flag"| FSM
    LOOP <--> MOT
```

### Why This Split Works Under Tight Compute Limits
1. **IMX500 NPU** offloads 100% of bounding-box object detection (`trash`) before frames even hit Pi 5 RAM, keeping Pi 5 CPU cool and responsive.
2. **Pi 5 CPU** only runs a lightweight `256×256` binary water segmenter at ~8–12 Hz alongside the FSM and WebSocket dashboard—easily within thermal limits for an ~0.2–0.5 m/s slow-moving boat.
3. **EV3 (`ev3dev`)** guarantees crisp 50 Hz PID loops on the Gyro and motor tachometers without Linux Wi-Fi/vision jitter affecting motor PWM.

---

## 4. Safety & Fail-Safe Guarantees

Operating an untethered motorized boat on an outdoor lake without GPS requires strict layered fail-safes:

1. **Operator Heartbeat Watchdog (1.5s):** The Web Dashboard sends a lightweight heartbeat every ~200 ms. If the Pi 5 loses the operator connection for **>1.5 seconds** in *either* `MANUAL` or `AUTO`, the Pi 5 immediately zeros all motor commands until the operator reconnects.
2. **EV3 USB Crash Watchdog (1.0s):** Independently on the EV3 brick, if no valid command packet arrives from the Pi 5 over USB Ethernet within **1.0 second**, `ev3dev` cuts power (`stop_action='coast'` or `'brake'`) to all 3 motors. If the Pi 5 crashes, reboots, or loses power, the boat cannot run away.
3. **Hard `E-STOP` & Instant `MANUAL` Preemption:** Pressing `E-STOP` or touching the manual joystick on the Web UI preempts every autonomous state immediately.
4. **Shoreline Priority Override:** During `AUTO`, `AVOID_SHORE` strictly overrides `SEARCH`, `APPROACH`, and `COLLECT`—preventing floating trash near a bank from luring the boat into collision.

---

## 5. Operational Rules, Edge Cases & Recovery (Resolved)

All six operational deep-dive topics have been resolved and codified into [[04-OPERATIONAL-RULES-AND-RECOVERY]]:
1. **Free-Roam Search & Trash Discovery:** 8 s Gyro Bounce-and-Sweep + `105°–135°` asymmetric shore bounce + Corner-Escape + `-72 dBm` Wi-Fi RSSI soft geofence.
2. **Collision Avoidance Edge Cases:** Balanced 3-Layer Defense (morphological/EMA glare filter, floating-log & oversized-trash guard, `~2.0 m` standoff + upper-center canopy check).
3. **Trash Storage Fullness Detection:** `outC` EV3 Medium Motor pans camera `+180°` to inspect a matte high-contrast basket liner via pure classical CV HSV occlusion (`>70%` → `BIN_FULL`).
4. **Coming Home Process (`RETURN_HOME`):** Launch gyro `0°` + dead-reckoning bearing + OpenCV A3 AprilTag (`36h11`, ID `0`) visual servoing to `~1.5 m` standoff (`DOCK_WAIT`).
5. **Worst-Case Scenarios & Failure Recovery:** Strict Tiered Recovery (Tier 1 soft auto-retries/corner escape/`<6.8V` auto-return; Tier 2 `FAIL_SAFE_HALT` on Wi-Fi/USB/camera/turret/gyro/`<6.3V` faults).
6. **Formal Rule-Based Workflow Matrix:** Complete prioritized rule table (`R01`–`R22`).
