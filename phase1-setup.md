# Phase 1 Installation, Wiring & Execution Guide (Pi 5 + LEGO EV3)

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[02-FSM-CONTROL-SPEC]] | [[03-PHASED-WORKFLOW-ROADMAP]] | [[04-OPERATIONAL-RULES-AND-RECOVERY]] | [[PROJECTS]]  
**Date:** 2026-12-03

---

## 1. File Transfer Map (Windows PC → EV3 & Raspberry Pi 5)

Only transfer runtime code—**do not** copy the Windows `.venv/`, `tests/`, or Windows-frozen `requirements.txt`, because the Pi 5 and EV3 run ARM Linux.

| Source (Windows PC) | Destination Device | Destination Path |
| :--- | :--- | :--- |
| `ev3/ev3_daemon.py` | **LEGO EV3 (`ev3dev`)** | `/home/robot/ev3_daemon.py` |
| `pi5/` (entire folder, including `pi5/static/`) | **Raspberry Pi 5 (8GB)** | `~/waste-drone-boat/pi5/` |

### Example `scp` Transfer from Windows PowerShell
```powershell
# 1. Copy Pi 5 folder to Raspberry Pi 5 (replace <pi-user> and <pi-ip>)
scp -r "c:\Users\ASUS\ai-os\projects\waste-drone-boat\pi5" <pi-user>@<pi-ip>:~/waste-drone-boat/

# 2. Copy EV3 daemon to LEGO EV3 (default ev3dev user is 'robot')
scp "c:\Users\ASUS\ai-os\projects\waste-drone-boat\ev3\ev3_daemon.py" robot@10.42.0.2:/home/robot/
```

---

## 2. LEGO EV3 (`ev3dev`) Setup, Wiring & Execution

### A. Port Wiring & Isolated Power
Keep the EV3 motor battery completely separate from the Pi 5's 5V/5A USB-C power bank (only the USB data cable connects them).

| EV3 Port | Connected Hardware | Notes |
| :--- | :--- | :--- |
| **`outA`** | Left Hull Thrust Large Motor | Differential drive left |
| **`outB`** | Right Hull Thrust Large Motor | Differential drive right |
| **`outC`** | Central Conveyor Large Motor | Belt drive + jam-reverse encoder monitor |
| **`outD`** | Camera Pan Medium Motor | Mount LEGO `0°` forward hard-stop; fixed two-position `0°` Front / `180°` Back flip (verify CSI ribbon slack across `[0°, +180°]`) |
| **`in1`** | LEGO EV3 Gyro Sensor | Keep the boat completely still during the first 2 s of startup |

### B. Packages Required on EV3
Official `ev3dev` images already include Python 3 and `python3-ev3dev2`. Verify (or install if missing):
```bash
python3 -c "import ev3dev2; print('ev3dev2 OK')"
# If missing:
sudo apt-get update && sudo apt-get install -y python3-ev3dev2
```

### C. Static USB Ethernet (`10.42.0.2`)
1. Connect the EV3 mini-USB port to a Pi 5 USB-A port.
2. On the EV3 brick screen: **Wireless and Networks → All Network Connections → Wired (`usb0`) → IPv4 → Manual** → IP `10.42.0.2`, Netmask `255.255.255.0`.

### D. Command to Run on EV3
> [!IMPORTANT]
> Keep the catamaran completely stationary for 2 seconds when starting `ev3_daemon.py` so the Gyro passes its boot drift check (`|rate| <= 1°/s`). Also allow ~1 second for the `outD` pan turret to gently seek its `0°` mechanical hard-stop.

```bash
cd /home/robot
python3 ev3_daemon.py --host 0.0.0.0 --port 5005
```

---

## 3. Raspberry Pi 5 (8GB + Pi AI Camera) Setup & Execution

### A. System Packages & Camera Verification
Raspberry Pi OS (`Bookworm` or `Trixie`) manages `picamera2` and the Sony IMX500 firmware at the OS level via `apt`. Installing them via `apt` avoids broken wheel builds on ARM64:
```bash
sudo apt-get update
sudo apt-get install -y python3-picamera2 imx500-all network-manager
```

Verify the Pi AI Camera is detected over CSI-2:
```bash
rpicam-hello --list-cameras
```

### B. Python Virtual Environment (`uv` Recommended)
Because `picamera2` and `libcamera` live in the OS's system Python site-packages, you **must** pass `--system-site-packages` when creating `.venv` so the virtual environment can import `picamera2` while keeping FastAPI/Uvicorn cleanly isolated.

#### Option A — Using `uv` (Recommended)
```bash
# Install uv once if not already installed
curl -LsSf https://astral.sh/uv/install.sh | sh

cd ~/waste-drone-boat
uv venv --system-site-packages .venv
uv pip install --python .venv/bin/python fastapi "uvicorn[standard]" pillow websockets
```

#### Option B — Using Built-In `python3 -m venv`
```bash
cd ~/waste-drone-boat
python3 -m venv --system-site-packages .venv
.venv/bin/pip install fastapi "uvicorn[standard]" pillow websockets
```

### C. USB Link (`10.42.0.1`) & Wi-Fi Hotspot (`waste-boat-ap`)
1. **Static IP for EV3 USB Link** (check interface name with `ip addr`, usually `usb0` or `eth1`):
   ```bash
   sudo nmcli con add type ethernet ifname usb0 con-name ev3-usb ipv4.method manual ipv4.addresses 10.42.0.1/24
   sudo nmcli con up ev3-usb
   ping -c 3 10.42.0.2
   ```
2. **Standalone Wi-Fi Hotspot** (zero internet needed at the lake or pool):
   ```bash
   sudo nmcli device wifi hotspot ifname wlan0 ssid "waste-boat-ap" password "wastedrone"
   hostname -I
   ```
   *(Note the hotspot IP printed by `hostname -I`, typically `10.42.0.1` or `10.42.1.1`.)*

### D. Command to Run on Raspberry Pi 5
Run `uvicorn` as a module pointing to **`pi5.server:app`** from inside `~/waste-drone-boat/` (do **not** run `python3 pi5/server.py` directly, because `pi5` uses package-relative imports and `uvicorn` serves the ASGI WebSocket + MJPEG endpoints).

`CameraService` automatically selects the Sony **`imx500`** sensor via `Picamera2.global_camera_info()` (refusing USB webcams) and configures `BGR888` so frames arrive in `[R, G, B]` channel order for Pillow JPEG streaming and TensorFlow inference:

```bash
cd ~/waste-drone-boat
EV3_HOST=10.42.0.2 .venv/bin/python -m uvicorn pi5.server:app --host 0.0.0.0 --port 8000
```

Optional camera environment variables (defaults shown):
- `CAMERA_MODEL=imx500` — Target CSI sensor model name matched in `Picamera2.global_camera_info()`.
- `CAMERA_NUM` — Explicit Picamera2 camera index override (unset = auto-detect `imx500`).
- `CAMERA_FPS=15.0` — Live MJPEG capture rate in Hz.
- `IMX500_RPK_PATH` — Optional path to a compiled Sony `.rpk` model (for Phase 2/3 on-sensor NPU inference).

---

## 4. Lake / Pool Startup Cheat Sheet

1. **Power On:** Boot EV3 (Rail B) and Pi 5 (Rail A) with the boat stationary on flat ground/water.
2. **Start EV3:** Run `python3 ev3_daemon.py --host 0.0.0.0 --port 5005` on EV3.
3. **Start Pi 5:** Run `EV3_HOST=10.42.0.2 .venv/bin/python -m uvicorn pi5.server:app --host 0.0.0.0 --port 8000` on Pi 5.
4. **Connect Phone / Laptop:** Join Wi-Fi **`waste-boat-ap`** and open **`http://<pi-hotspot-ip>:8000`** in Chrome/Safari.
5. **Drive & Record:** Verify **`EV3 LINKED`**, tap **`Zero Gyro`**, steer via touch joystick (or laptop `WASD`), select **`LAKE`/`POOL`** + **`TRASH`/`SHORE`/`EMPTY`**, tap **`START REC`** / **`STOP REC`**, and download ZIPs when finished.

---

## 5. Quick Troubleshooting

| Symptom | Likely Cause | Fix |
| :--- | :--- | :--- |
| `RuntimeError: picamera2 is required` | `.venv` was created without `--system-site-packages` or `python3-picamera2` is missing | Recreate `.venv` with `uv venv --system-site-packages .venv` and install `python3-picamera2` via `apt` |
| `Raspberry Pi AI Camera (imx500) not found` | CSI-2 ribbon cable unseated or `imx500-all` firmware missing | Power off, reseat CSI-2 ribbon on Pi 5 + AI Camera, run `sudo apt-get install -y imx500-all`, and verify `rpicam-hello --list-cameras` shows `imx500` |
| Web UI badge stays **`EV3 WAIT`** | EV3 daemon isn't running or USB IP mismatch | Confirm `ev3_daemon.py` is running and `ping 10.42.0.2` succeeds from Pi 5 |
| State pill turns **`WATCHDOG HALT`** | Phone/laptop browser lost Wi-Fi > 1.5 s (or backgrounded tab throttled JS timer) | Keep browser screen awake while driving; reconnect to `waste-boat-ap` |
| State pill stuck on **`E-STOP`** | Operator tapped `E-STOP` or pressed `Spacebar` | Tap **`RESET E-STOP`** once safe to resume |
| Camera turret hits cable on `+180°` | Mechanical `0°` hard-stop shifted or ribbon cable too short | Power off, re-route CSI ribbon loop, and verify free `[0°, +180°]` Front-to-Back slack by hand |
