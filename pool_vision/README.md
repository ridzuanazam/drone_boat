# WASTE-AI | Pi 5 pool integration candidate

Bench only until checked on the boat. BOAT_AI defaults to off (original standby).
Keep motors physically disconnected for initial checks. MANUAL controls remain live,
including during shadow testing. Do not use around swimmers.

## Changes
* One IMX500 result paired with each upright 640x480 JPEG and one WaterNet 256x256
  FP32 ONNX CPU pass. No mirrors. No laptop inference or torch required by Pi AUTO.
* Raw AND smoothed centre water >=82% before positive thrust. Require confidence
  >=0.45, live bottom-centre water, calibrated width and >=75% water in the path
  corridor. Hull exclusions count against clearance. ROI coordinates are in pixels.
* SEARCH -> APPROACH after three matches. COLLECT uses belt feedback and requires
  bow clearance; BIN_ACCOUNTING is instantaneous. Counts estimate volume; they
  survive mode switches but NOT a process restart. Empty Bin only while stopped.
* AVOID_SHORE preempts pursuit. Gyro turn and water clearance required for exit.
  RETURN_HOME uses a calibrated fallback heading and AprilTag 36h11 ID 0, not GPS.
  DOCK_WAIT at estimated 1.5 m or timeout. If tag lost after lock, hold. No shore
  relaxation. A fixed heading can miss the dock; keep manual recovery available.
  On Linux, `pi5/server.py` reads the first wireless interface signal level from
  `/proc/net/wireless` (cached for 0.5 s) via `_read_wifi_rssi_dbm()` and attaches
  it as `telemetry["wifi_rssi"]` when not already provided by EV3 telemetry. That
  feeds the -72 dBm weak-signal soft geofence bias in `Mission.step()` (clears at
  >= -66 dBm). On Windows or when the file is absent/malformed it cleanly returns
  `None`. No EV3 daemon, ports, wiring or firmware changes.
* Camera work is off the web loop. Missing tensors do not mean an empty scene.
  Faults in onboard AUTO latch a stop. Inspect and reset in MANUAL. Operator
  heartbeat still required; no remote command API added.

## Offline Windows or Linux
From repo root in a clean Python 3.12+ environment:
    python -m pip install -r pool_vision/requirements.txt pytest
    python -m pytest -q tests/test_pool_vision.py
Profiles are stored alongside this file:
* `pool_vision/pool.json` (`"domain": "POOL"`, `"calibrated": false`)
* `pool_vision/lake.json` (`"domain": "LAKE"`, `"calibrated": false`)
`BOAT_AI=drive` accepts either a commissioned `POOL` or `LAKE` profile once
`calibrated` is set to `true` and all geometric/bin/tag fields are populated.
`pool_vision/engine.py` contains only the Pi runtime primitives (`Water`,
`Mapping`, `overlap`, `Tracker`); laptop-only replay/live/export scripts were
removed from this folder.

## On the teammate's Pi 5
Stop other camera applications. Use the team's working 64-bit Raspberry Pi OS with
Picamera2, imx500-all and existing server dependencies in a separate environment
with --system-site-packages. Avoid mixing multiple OpenCV wheels. Copy packerOut.zip
(intact), labels.txt and water_best.onnx privately into weights/. Use a new output folder:
    python -m pip install -r pool_vision/requirements.txt
    imx500-package -i weights/packerOut.zip -o weights/imx-pool
    test -s weights/imx-pool/network.rpk
    export IMX500_RPK_PATH="$PWD/weights/imx-pool/network.rpk"
    export WATER_ONNX="$PWD/weights/water_best.onnx"
    cp -n pool_vision/pool.json weights/pool-local.json   # or pool_vision/lake.json
    export BOAT_PROFILE="$PWD/weights/pool-local.json"
    nano "$BOAT_PROFILE"
Set camera_boxes_rotate_180 to false for the first bench inspection. Leave
calibrated false. Run without motor power; this does not start an EV3 client:
    python -m pi5.bench_vision
Inspect pool_vision/runs/bench_*/timing.json and images. Test left/right and
near/far positions. Green = passed; orange = filtered. If boxes are exactly
inverted, toggle camera_boxes_rotate_180 and repeat. Stop if boxes are missing
or misaligned. Confirm the target is detected, not just that timing passes.

Measure intake position and unobstructed polygons (including emergency band),
corridor half-width, max mouth width by image row, ref_500ml_px (box area at
intake), actual bin capacity, tag_edge_m, fx_px and gyro home_deg. For a front-on
tag, fx_px = observed pixel width * measured range / tag_edge_m. Check several
distances. Verify yaw direction, conveyor RPM sign and steering with the team.
Do not fill missing measurements with guesses.

Only after calibration, with EV3 telemetry present and propulsion isolated,
use the existing server launch with BOAT_AI=shadow, one worker and operator
heartbeat. Select AUTO and check /api/health: ai.loop_hz >=8 under load,
worst_sample_ms <=125, no missed samples, expected FSM, cmd outputs zero.
Check E-stop, manual override, lost links, stale frames, dock and wall behaviour.
Shadow suppresses autonomous commands, NOT manual controls. Real pickup requires
separate supervised commissioning. BOAT_AI=drive and calibrated=true are explicit
gates; do not enable them without team review and physical validation. Unset
BOAT_AI and IMX500_RPK_PATH and restart to return to standard manual setup.

References: 01-AI-AND-DATASET-PIPELINE.md, 02-FSM-CONTROL-SPEC.md, 03-PHASED-WORKFLOW-ROADMAP.md
https://docs.ultralytics.com/integrations/sony-imx500/
https://www.raspberrypi.com/documentation/accessories/ai-camera.html
