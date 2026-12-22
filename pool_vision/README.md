# Pool vision: camera preview only

This separate process reads the Pi camera server. It does not load the boat's
autopilot, command the EV3, move motors or operate the conveyor. A standby
indicator on the boat dashboard is expected when no controller is attached.
Keep actuator power disconnected during the preview. Do not enable AUTO.

## 1. Install the private files

Use the team's trusted WASTE_AI_Models.zip. Do not upload it to GitHub.
Extract it in the repository root only if no existing files would be replaced.
The weights folder belongs next to pool_vision and pi5:

- weights/trash_detector.pt: trained YOLO11n detector, one class named trash
- weights/water_best.pt: pool fine-tuned WaterNet state dictionary
- weights/SHA256SUMS: verify the files after transfer

Check the archive hash against the one supplied by the sender. On Linux:
`sha256sum /path/to/WASTE_AI_Models.zip`. On Windows:
`Get-FileHash .\WASTE_AI_Models.zip`. From the root after extraction on Linux:
`sha256sum -c weights/SHA256SUMS`. Never load untrusted PyTorch files.
These are host-side checkpoints, not IMX500 RPK files. Do not point
IMX500_RPK_PATH at either checkpoint.

## 2. Start the viewer from the repository root

Use a separate Python environment. Leave the Pi server environment unchanged.
Start with a laptop running Python 3.12. Install while internet is available.
For a working GPU environment, use its Python instead of creating a new one.
Use compatible PyTorch and torchvision builds for the platform.

Windows PowerShell (example Pi address; replace with the working dashboard URL):

    py -3.12 -m venv pool_vision\.venv
    $py = ".\pool_vision\.venv\Scripts\python.exe"
    & $py -m pip install -r pool_vision\requirements.txt
    & $py pool_vision\live.py --pi http://192.168.50.1:8000

On the Pi 5 itself (optional CPU trial, not benchmarked), with a compatible
64-bit Python and the existing camera server already at port 8000:

    python3 -m venv pool_vision/.venv
    pool_vision/.venv/bin/python -m pip install -r pool_vision/requirements.txt
    curl -fsS http://127.0.0.1:8000/api/health
    pool_vision/.venv/bin/python pool_vision/live.py --pi http://127.0.0.1:8000 --cpu

Use the actual port. If using a headless Pi, open an SSH tunnel on the laptop:
`ssh -N -L 8777:127.0.0.1:8777 USER@PI_IP`. Replace USER and PI_IP.
Open http://127.0.0.1:8777/ on the viewer host or the laptop with the tunnel.
Ctrl+C stops the preview. No training recordings are needed for live.py.

## 3. Check the camera connection

GET /api/health must return camera.ready=true, no camera error and a fresh
frame_age_s. GET /api/snapshot must supply changing upright 640 x 480 JPEGs
from the original camera mount. Timing includes frame age, transport and
inference: results at least one second old expire. If CPU inference cannot
keep up, run on the laptop instead. Do not relax the freshness check.

The two views come from the same image. Disagreement produces a STOP label
in the viewer only. Water coverage is not distance. The recorded test did
not demonstrate three consecutive side-target confirmations.

## Optional offline replay

Only replay.py requires the team's original three-clip raw.zip recording.
Use the same environment and run from the root:

    python pool_vision/replay.py --raw /path/to/raw.zip --open

Both scripts accept --trash and --water for different model paths. Replay
outputs under pool_vision/runs include photos. Keep them private.
