# AI Models & Custom Dual-Domain Dataset Pipeline

**Related Nodes:** [[00-PROJECT-BLUEPRINT]] | [[02-FSM-CONTROL-SPEC]] | [[Computer Vision]] | [[YOLO]] | [[Segmentation Models]] | [[PROJECTS]]  
**Date:** 2026-12-02

---

## 1. Why a Hybrid Split Inference Architecture?

The Sony **IMX500** inside the Raspberry Pi AI Camera contains an on-sensor NPU capable of running quantized INT8 models at high frame rates, but it imposes two strict hardware limits:
1. **Single-model resident constraint:** Only **one** `.rpk` model network can occupy the sensor's ~8 MB weight/activation SRAM at a time.
2. **Fixed quantization sensitivity:** Multi-head detection + segmentation models inside ~8 MB suffer severe accuracy degradation after INT8 quantization.

Meanwhile, a small catamaran driven by LEGO Large Motors travels slowly (**~0.2–0.5 m/s**). At that speed, an **8–12 Hz** closed-loop control cycle is more than fast enough for smooth visual servoing and shoreline avoidance. Splitting perception across the two processors gives us the best of both worlds:
- **IMX500 NPU → Model A (Trash Detection):** High-speed bounding boxes (`>=20 FPS`) directly from raw sensor output, freeing Pi 5 CPU.
- **Pi 5 CPU → Model B (Water/Shoreline Segmentation):** Lightweight binary semantic segmentation (`water` vs. `non-water`) running via **ONNX Runtime** (`water_best.onnx`, `256×256` FP32/INT8 ONNX on `CPUExecutionProvider`, 2 intra-op / 1 inter-op threads) on Cortex-A76 cores at `8–12 Hz`, leaving headroom for the FSM, Web Dashboard, and video streaming.

### Dual-Domain Profiles & Linux Wi-Fi RSSI Soft Geofence (PR #2)
- **Domain Profiles:** The PR #2 perception and navigation stack supports both **`POOL`** (`pool_vision/pool.json`) and **`LAKE`** (`pool_vision/lake.json`) calibration profiles (explicit `calibrated: true` gate required for `BOAT_AI=drive`).
- **Soft Geofence (`-72 dBm` RSSI):** On Linux, `pi5/server.py` reads `/proc/net/wireless` (cached at `0.5 s`) to populate `wifi_rssi` for the `-72 dBm` Wi-Fi RSSI soft geofence in `Mission.step()` (biasing heading toward `home_deg` on sustained weak signal; gracefully returns `None` when unavailable, e.g. on Windows).

For the full end-to-end training and deployment diagram, see `diagrams/02-ai-dataset-pipeline.drawio`.

---

## 2. Model A — Floating Trash Detector (IMX500 NPU)

### Task & Class Formulation
- **Single class: `trash`** (collapsing plastic bottles, cups, wrappers, cans, and floating foam into one class).
- **Why single-class?** The catamaran does not sort waste—every detected floating item goes onto the same central conveyor belt. Collapsing classes eliminates inter-class confusion (e.g., crushed bottle vs. wrapper) and improves INT8 recall on small, partially submerged objects.

### Architecture, Training & Export (Google Colab / Kaggle GPU)
- **Framework:** TensorFlow / Keras (primary) or Ultralytics YOLO11n/YOLOv8n (`format=imx` fast-path if desired).
  - *TensorFlow Path:* Lightweight anchor-free or SSD-MobileNetV2 / NanoDet-style single-stage detector trained in Keras (`320×320` or `416×416` input resolution).
  - *Quantization & Packaging:* **Sony Model Compression Toolkit (`model_compression_toolkit`, MCT)** performs Post-Training Quantization (PTQ) or Quantization-Aware Training (QAT) using a representative calibration batch (~200–300 lake + pool images), followed by `imx500-converter` to package `network.rpk`.
- **Runtime Interface:** `picamera2` IMX500 Python wrapper reads both the `640×480` RGB frame and the synchronized bounding-box tensor metadata `(x1, y1, x2, y2, score)` directly from the camera stream.

### Target Performance Metrics
- **Recall (`trash` within 1–5 m):** $\ge 0.85$ (missing trash is acceptable during patrol; missing close-range trash degrades collection).
- **False Positive Rate on open water/ripples:** $< 5\%$ of frames after confidence threshold + 3-frame temporal persistence filter.
- **On-Sensor Latency:** $\le 40\text{ ms}$ ($\ge 20\text{ FPS}$).

---

## 3. Model B — Water / Shoreline Semantic Segmenter (Pi 5 CPU)

### Task & Class Formulation
- **Binary pixel classification:** `1 = navigable_water`, `0 = non_water` (shoreline grass, concrete banks, pool coping/walls, docks, boats, overhanging obstacles, sky).
- **Why binary?** The FSM only needs to answer: *"Is the water immediately ahead and to the left/right safe to drive into?"* Binary cross-entropy / Dice loss converges cleanly with far fewer training frames than multi-class outdoor segmentation.

### Architecture, Training & Export (Google Colab / Kaggle GPU)
- **Backbone + Head (`WaterNet`):**
  - **Primary Choice:** `MobileNetV3-Small` encoder (ImageNet pretrained) + lightweight **LR-ASPP** or compact **U-Net skip decoder** at **`256×256`** RGB input.
  - **Alternative:** `Fast-SCNN` (~1.1M params) if faster CPU inference is needed.
- **Loss Function:** `0.5 * BinaryCrossentropy + 0.5 * DiceLoss` to preserve sharp shoreline boundaries even when water occupies 70–85% of the frame.
- **Export & Deployed Runtime (`pool_vision/engine.py` → `Water`):** Exported to **ONNX** (`weights/water_best.onnx`, `256×256` **FP32** baseline and optional **INT8** quantized ONNX) and executed on Pi 5 CPU via **ONNX Runtime** (`onnxruntime`, `CPUExecutionProvider`) instead of TFLite:
  - `SessionOptions`: `intra_op_num_threads = 2`, `inter_op_num_threads = 1`, `session.intra_op.allow_spinning = "0"`.
  - Tensor contract: input `"rgb"` (`float32`, `(1, 3, 256, 256)` scaled to `[0, 1]`, bilinearly resized from upright `640×480` RGB); output `"logits"` (`(1, 1, 256, 256)` finite logits), thresholded at `>= 0` and nearest-neighbor resized back to a `(480, 640)` `bool` water mask.
  - Keeps the Pi 5 runtime free of `torch` and `ultralytics` (only `numpy`, `Pillow`, `onnxruntime`, and `opencv-contrib-python-headless`).

### Target Performance Metrics
- **Water Boundary mIoU:** $\ge 0.90$ across both lake and pool validation clips.
- **Near-Field False-Water Rate** (misclassifying shoreline/pool wall as water in the bottom 40% of image): $< 2\%$.
- **Pi 5 CPU Inference Time:** $\le 50\text{ ms}$ per `256×256` frame (`ai.loop_hz >= 8` and `worst_sample_ms <= 125 ms` enforced by `PoolAutopilot` alongside FSM + MJPEG stream).

---

## 4. Custom Dual-Domain Dataset Pipeline (Lake + Swimming Pool)

Because public datasets (like MaSTr1325 or FloW-Img) represent open seas or specific rivers that visually differ from your target lake and bright blue swimming pool, collecting a **custom dual-domain dataset from the boat's actual camera mount** gives the smallest possible sim-to-real / domain gap.

### Stage 1 — Boat-Mounted Data Collection
- **Tool:** Integrated **Clip Recorder** in the Pi 5 Web Dashboard (captures raw RGB frames at `2–5 FPS` into timestamped session folders while you manually drive the boat).
- **Target Composition (~600–900 curated frames for v1):**
  - **~60% Calm Lake / Pond:** Open water, approaching shorelines at head-on and 45° angles, tree reflections, sun glare, shadowed banks, floating bottles/cups/wrappers at 0.5 m to 6 m.
  - **~40% Swimming Pool:** Clean empty pool sweeps, approaching tiled pool walls/steps, pool glare/caustics, floating trash targets for demo validation.
  - **Hard Negatives (Crucial!):** Clips with *zero trash* containing bright sun sparkles, floating leaves, ripples, and shoreline reflections to suppress false-positive trash triggers.
  - **Intake Volume Calibration Frame:** Capture 1 short reference frame/clip with a standard 500 ml plastic bottle positioned right at the conveyor intake lip (`y2 ≈ 0.82H`) to measure `A_ref_500ml` (reference bounding-box pixel area) for the Vision Intake Volume & Item Counter.

### Stage 2 — Clip-Level Split (Zero Temporal Leakage)
- **Rule:** Never split consecutive video frames randomly into `train` / `val` / `test`. Adjacent frames at 2–5 FPS are near-duplicates and artificially inflate validation scores.
- **Protocol:** Group images by **recording clip/session ID** (and keep separate lake corners and pool angles in `val`/`test`) with a **70% Train / 15% Val / 15% Test** split stratified across Lake and Pool domains.

### Stage 3 — Fast Annotation Workflow
1. **Trash Bounding Boxes:** Annotate `trash` boxes in CVAT or Roboflow (manual + interpolation across sequential video frames makes labeling 500 frames take ~45 minutes).
2. **Water Masks (`[[SAM 2]]` Assisted):** Use **SAM 2** (Segment Anything 2) with 2–3 point prompts on open water + bank per clip to auto-generate binary water masks, followed by fast human visual QA and brush touch-ups on reflections/pool edges.

### Stage 4 — Domain-Safe Augmentation Strategy
| Augmentation | Apply To | Purpose & Constraint |
| :--- | :--- | :--- |
| **Horizontal Flip (`p=0.5`)** | Detector + Segmenter | Doubles shoreline/approach geometry symmetrically |
| **Brightness / Contrast / HSV Jitter** | Detector + Segmenter | Simulates cloud cover, morning vs. noon glare |
| **Small Rotation ($\pm 6^\circ$) + Vertical Shift ($\pm 5\%$)** | Detector + Segmenter | Mimics gentle water pitch/roll bobbing |
| **Synthetic Sun Glare / Blur** | Detector + Segmenter | Improves robustness to water specular highlights |
| **Vertical Flip** | **FORBIDDEN** | Sky/horizon must always remain at the top and intake at the bottom |

### Stage 5 — Export, Calibration & Edge Verification
1. Train both models on **Google Colab / Kaggle GPU** with early stopping on combined Lake+Pool validation metrics.
2. Generate **INT8 calibration subset** (250 representative frames balanced 60% lake / 40% pool) for Sony MCT (`network.rpk`) and optional **ONNX Runtime** INT8 quantization of `water_best.onnx`.
3. Deploy `network.rpk` + `water_best.onnx` (plus the matching `pool_vision/pool.json` or `pool_vision/lake.json` calibration profile) to Pi 5 and run a **15-minute thermal/latency soak test** verifying:
   - Combined loop rate $\ge 8\text{ Hz}$ (`worst_sample_ms <= 125 ms`)
   - Pi 5 CPU temperature $< 75^\circ\text{C}$ inside the electronics enclosure
   - `/proc/net/wireless` RSSI telemetry populates the `-72 dBm` Wi-Fi soft geofence on Linux
   - Visual HUD overlay alignment on live lake & pool test clips.
