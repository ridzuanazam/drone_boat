# Waste Drone Boat — Simple Startup & Setup Guide

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[02-FSM-CONTROL-SPEC]] | [[03-PHASED-WORKFLOW-ROADMAP]] | [[04-OPERATIONAL-RULES-AND-RECOVERY]] | [[PROJECTS]]  
**Date:** 2026-12-09

---

## 1. Quick Start (Every Time You Run the Boat)

1. **Power on** the **EV3** (motor battery) and **Pi 5** (5V/5A USB-C power bank), and keep the boat **still for 2 seconds**.
2. **Terminal 1 — Start the EV3 Motor Daemon** (from Pi 5 terminal or VS Code):
   ```bash
   ssh robot@10.42.0.2
   python3 ev3_daemon.py --host 0.0.0.0 --port 5005
   ```
   *(Default EV3 password: `maker`. Wait until you see `EV3 daemon listening on udp://0.0.0.0:5005`.)*
3. **Terminal 2 — Start the Pi 5 Web Cockpit** (run from your project folder on Pi 5, e.g. `~/dev/drone_boat`):
   ```bash
   cd ~/dev/drone_boat
   EV3_HOST=10.42.0.2 .venv/bin/python -m uvicorn pi5.server:app --host 0.0.0.0 --port 8000
   ```
4. **Open the Cockpit in Your Browser:**
   - Find the Pi 5's Wi-Fi IP with `hostname -I`, then open **`http://<pi-ip>:8000`** (or **`http://localhost:8000`** in VS Code Remote-SSH).
   - Confirm **`EV3 LINKED`** is green → tap **Settings → `Zero Gyro`** → drive with joystick / `WASD`, adjust **CONVEYOR** (`REV`/`OFF`/`FWD`) + **SPEED** slider (`20%–100%`), flip **CAMERA VIEW** (`FRONT` / `BACK` gentle sweep), and hit **`E-STOP`** (or `Spacebar`) anytime to stop all motors.

---

## 2. EV3 Wiring Table

Keep the **Pi 5 battery (Rail A)** and **EV3 battery (Rail B)** completely separate — only the USB data cable connects them.

| EV3 Port | Hardware | Function |
| :--- | :--- | :--- |
| **`outA`** | Large Motor | **Right Hull** thrust |
| **`outD`** | Large Motor | **Left Hull** thrust |
| **`outB`** | Large Motor | **Central Conveyor** belt (speed adjustable `20%–100%`) |
| **`outC`** | Medium Motor | **Camera Pan** (`0°` Front / `180°` Back gentle turn) |
| **`in1`** | Gyro Sensor | Boat heading & drift check |

---

## 3. One-Time Setup (Skip if Already Configured)

### A. EV3 Network (`ev3dev` Screen)
1. **Wireless and Networks → Tethering → Gadget:** set **OFF** *(otherwise USB uses `192.168.0.1` instead of `10.42.0.2`)*.
2. **All Network Connections → Wired (`usb0`) → IPv4 → Manual:**
   - **IP Address:** `10.42.0.2`
   - **Netmask:** `255.255.255.0`
   - **Gateway:** `10.42.0.1`
3. Click **Connect**.

### B. Pi 5 USB Link & Packages
Run on the Pi 5:
```bash
# 1. Configure usb0 for EV3 without hijacking Wi-Fi internet/DNS
sudo nmcli con delete ev3-usb 2>/dev/null || true
sudo nmcli con add type ethernet ifname usb0 con-name ev3-usb \
  ipv4.method manual ipv4.addresses 10.42.0.1/24 \
  ipv4.never-default yes ipv4.ignore-auto-dns yes \
  connection.autoconnect-priority 100
sudo nmcli con up ev3-usb
ping -c 3 10.42.0.2

# 2. Install Pi AI Camera (IMX500) OS packages & verify camera
sudo apt-get update
sudo apt-get install -y python3-picamera2 imx500-all network-manager
rpicam-hello --list-cameras

# 3. Create .venv with access to system picamera2 and install Python deps
cd ~/dev/drone_boat
python3 -m venv --system-site-packages .venv
.venv/bin/pip install fastapi "uvicorn[standard]" pillow websockets
```

### C. Copy Updated Code to Pi 5 & EV3
Do **not** copy Windows `.venv/` or `tests/`:
```powershell
# From Windows PowerShell -> Pi 5
scp -r "c:\Users\ASUS\ai-os\projects\waste-drone-boat\pi5" <pi-user>@<pi-ip>:~/dev/drone_boat/
scp "c:\Users\ASUS\ai-os\projects\waste-drone-boat\ev3\ev3_daemon.py" <pi-user>@<pi-ip>:~/dev/drone_boat/ev3/
```
```bash
# From Pi 5 -> EV3 (note the leading slash in :/home/robot/)
cd ~/dev/drone_boat
scp ev3/ev3_daemon.py robot@10.42.0.2:/home/robot/
```

### D. Offline Wi-Fi Hotspot (For Lake / Pool Without Router)
```bash
sudo nmcli device wifi hotspot ifname wlan0 ssid "waste-boat-ap" password "wastedrone"
hostname -I
```
Connect your phone/laptop to **`waste-boat-ap`** (password `wastedrone`) and open `http://<pi-hotspot-ip>:8000`.

---

## 4. Quick Troubleshooting

| Problem | Fix |
| :--- | :--- |
| `SyntaxError` on EV3 | Run **`python3`**, not `python` (`ev3dev` runs Python 3.5.3). |
| `ping 10.42.0.2` fails | Turn **Gadget Tethering OFF** on EV3, verify `Wired` shows **Connected** at `10.42.0.2`, and run `sudo nmcli con up ev3-usb` on Pi 5. |
| `pip install` fails DNS | Re-run the `nmcli con add ... ipv4.never-default yes ipv4.ignore-auto-dns yes` command so `usb0` doesn't steal Wi-Fi routing. |
| `DeviceNotFound: outA` | Push the motor RJ12 plug firmly into EV3 port `A` (Right), `D` (Left), `B` (Conveyor), `C` (Pan), `1` (Gyro). |
| Badge stays **`EV3 WAIT`** | Make sure `ev3_daemon.py` is running on the EV3 and `ping 10.42.0.2` works. |
| **`WATCHDOG HALT`** | Browser lost Wi-Fi or slept for `> 1.5 s` — keep browser screen awake while driving. |
