# Waste Drone Boat — Live Web UI Layout Screenshots

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[03-PHASED-WORKFLOW-ROADMAP]] | [[phase1-setup]] | [[PROJECTS]]  
**Date:** 2026-12-03  
**Live URL Tested:** `http://127.0.0.1:8000` (with live laptop webcam feed via preview launcher)  
**Test Suite:** `.venv\Scripts\pytest.exe tests\test_phase1.py -v` -> `6 passed` (`node --check pi5\static\app.js` exit `0`)  
**Browser Console:** `0` JS/CSS errors (`1` expected `404` for `/favicon.ico`, `3` temporary telemetry debug logs during test probe)

---

## Screenshot Inventory (Google Material 3 Theme)

| # | Timestamp | Viewport | File | What It Demonstrates |
| :---: | :--- | :--- | :--- | :--- |
| **1** | `2026-12-03 11:01:19` | Laptop (`1280×642`, `dpr=2`) | [2026-12-03_11-01-19_01_laptop-google-light-hud.png](file:///c:/Users/ASUS/ai-os/projects/waste-drone-boat/testing/2026-12-03_11-01-19_01_laptop-google-light-hud.png) | **Google Light** HUD over full-viewport live webcam (`Webcam: LIVE`, `Public Sans`, zero gradients): top telemetry strip (`MANUAL`, `EV3 WAIT`, `EV3 0.00V`, `Gyro 0°`, `Pan 0°`, `Ping 1ms`), `REC` / `#EA4335` `E-STOP` / `Settings`, floating `DRIVE` joystick, and right `CONVEYOR` (`REV`/`OFF`/`FWD`) + `CAMERA VIEW` (`FRONT`/`BACK`) card (`scrollWidth = 1280 <= 1280`). |
| **2** | `2026-12-03 11:01:19` | Laptop (`1280×642`, `dpr=2`) | [2026-12-03_11-01-19_02_laptop-google-light-drawer.png](file:///c:/Users/ASUS/ai-os/projects/waste-drone-boat/testing/2026-12-03_11-01-19_02_laptop-google-light-drawer.png) | Top-right slide-over **Cockpit Settings** `<dialog>` drawer in **Google Light**: **Control Type** (`Single Stick` / `Dual FPV` / `Laptop WASD`), **Theme** (`Google Light` / `Google Dark`), **Video Framing** (`Fill Screen` / `Fit 4:3`), **Zero Gyro (Set Home 0°)**, **Dataset Recorder (3 FPS)** (`LAKE`/`POOL` + `TRASH`/`SHORE`/`EMPTY`), and **Saved Clips** (`667.25 GB free`). |
| **3** | `2026-12-03 11:01:19` | Laptop (`1280×642`, `dpr=2`) | [2026-12-03_11-01-19_03_laptop-google-dark-active.png](file:///c:/Users/ASUS/ai-os/projects/waste-drone-boat/testing/2026-12-03_11-01-19_03_laptop-google-dark-active.png) | **Google Dark** HUD with dark charcoal surfaces and light blue (`#8AB4F8`) active selection states on **CONVEYOR: `FWD`** and **CAMERA VIEW: `BACK`** (fixed `180°` rear inspection view, without `(BIN)` label). |
| **4** | `2026-12-03 11:01:19` | Mobile (`500×642`*, `dpr=2`) | [2026-12-03_11-01-19_04_mobile-google-light-hud.png](file:///c:/Users/ASUS/ai-os/projects/waste-drone-boat/testing/2026-12-03_11-01-19_04_mobile-google-light-hud.png) | Responsive mobile **Google Light** HUD with cleanly wrapped top telemetry chips, compact `REC` / `E-STOP` / gear icon controls, floating `DRIVE` joystick, and unclipped `CONVEYOR` + `CAMERA VIEW` (`FRONT` / `BACK`) card (`scrollWidth = 500 <= 500`). |
| **5** | `2026-12-03 11:01:19` | Mobile (`500×642`*, `dpr=2`) | [2026-12-03_11-01-19_05_mobile-google-light-drawer.png](file:///c:/Users/ASUS/ai-os/projects/waste-drone-boat/testing/2026-12-03_11-01-19_05_mobile-google-light-drawer.png) | Mobile **Cockpit Settings** `<dialog>` drawer leaving a dimmed left camera peek strip and clean card spacing with zero horizontal overflow. |

*\*Note: `390×844` was requested for mobile captures; Windows desktop Chrome enforces a `500px` minimum outer window width on `resize_page` and caps height to host display (`642px` at `dpr=2`). True `390×844` responsive breakpoints (`@media (max-width: 600px)`) are active and can also be previewed in Chrome DevTools Device Toolbar (`Ctrl+Shift+M`).*

---

## Verified Changes Covered in This Run
- Replaced legacy dark marine gradient theme with **Google Material 3** (`Google Light` default + `Google Dark` toggle, `Public Sans` 400/500, zero camera scrims/gradients).
- Updated **CAMERA VIEW** control to fixed 2-stop `FRONT` (`0°`) / `BACK` (`180°`), removing `(BIN)` text and adding `flex: 1 0 auto` + `white-space: nowrap` on `.seg-btn` so buttons never clip.
- Verified `ev3` `snap_pan_deg` clamping (`0.0°` / `180.0°`) and Pi 5 WebSocket/REST endpoints via automated `pytest` (`6 passed`) alongside live browser telemetry + webcam streaming.
