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
  RSSI bias only works if wifi_rssi is supplied; original EV3 does not provide it.
  No EV3 daemon, ports, wiring or firmware changes.
* Camera work is off the web loop. Missing tensors do not mean an empty scene.
  Faults in onboard AUTO latch a stop. Inspect and reset in MANUAL. Operator
  heartbeat still required; no remote command API added.

## Offline Windows or Linux
From repo root in a clean Python 3.12 environment:
    python -m pip install -r pool_vision/requirements.txt pytest
    python -m pytest -q tests/test_pool_vision.py
Optional laptop diagnostics need ultralytics plus a trusted one-class detector:
    python pool_vision/replay.py --raw PATH_TO_RAW_ZIP --water weights/water_best.onnx --trash weights/trash_detector.pt --profile pool_vision/pool.json --open
    python pool_vision/live.py --pi http://PI_HOST:8000 --water weights/water_best.onnx --trash weights/trash_detector.pt
The raw ZIP needs a metadata.json per clip and numbered JPEGs beside it, with
a common capture_fps and matching domain. --saved can replace --trash only for
matching candidate tracks in identical sorted clip order. Replay is perception,
not closed-loop driving. Supply --raw, --profile and separate weights for future
lake data. Drive is restricted to a commissioned POOL profile.

## Re-export only if needed
Desktop WaterNet export requires matched torch, torchvision, onnx and onnxruntime.
Provide extracted JPGs and a new destination.
    python pool_vision/export_water.py weights/water_best.pt PATH_TO_JPG_ROOT NEW.onnx

YOLO11n IMX: dedicated Linux x86-64, Python 3.12, Java 21. Use representative
pool training images and reserve independent clips for evaluation. The low-memory
export uses up to 32 evenly spaced images, 320x320 network input. Revalidate
small-object recall after conversion. This is not the full mixed-domain calibration.
    python3 -m venv .venv-imx
    source .venv-imx/bin/activate
    python -m pip install -U pip
    python -m pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cpu
    python -m pip install ultralytics==8.4.253 model-compression-toolkit==2.5.1 'edge-mdt-cl>=1.1.0' 'edge-mdt-tpc>=1.2.0' 'pydantic<2.12' 'imx500-converter[pt]==3.19.2' 'pulp<4' 'numpy<2.4' onnxruntime-extensions onnx onnxruntime
    MALLOC_TRIM_THRESHOLD_=65536 MALLOC_MMAP_THRESHOLD_=131072 MALLOC_ARENA_MAX=1 JAVA_TOOL_OPTIONS=-Xmx1400m OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 python pool_vision/export_trash.py weights/trash_detector.pt PATH_TO_POOL_IMAGES ../trash_imx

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
    cp -n pool_vision/pool.json weights/pool-local.json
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
