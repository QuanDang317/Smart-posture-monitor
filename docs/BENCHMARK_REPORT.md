# Smart Posture Monitor (V03) — Benchmark & Failure Analysis Report

## 1. Test Environment
- **OS:** Windows 10 (10.0.19045)
- **Python:** 3.13.7 (`uvicorn`, `FastAPI`, `ultralytics==8.4.164`, `scikit-learn==1.9.1`, `opencv-python==4.12.0.88`)
- **Inference Device:** `cpu`
- **Test Frame:** Synthetic `640x480` JPEG (quality `55`, WebSocket base64 payload `9,259` bytes)

---

## 2. Single-Frame Inference & Warm-Up (BEFORE vs AFTER)

| Metric | BEFORE (`64bbd8a`) | AFTER (Clean Host, Step 2) | AFTER (Final + Locks, WSL2/Docker Active) |
|---|---:|---:|---:|
| Engine init time | `2,968.1 ms` | `655.7 ms` (+ `4,816.6 ms` warmup) | `2,108.9 ms` (+ `12,659.1 ms` warmup) |
| **First-frame client latency** | **`6,497.6 ms`** | **`200.3 ms`** | **`770.8 ms`** |
| JPEG decode p50 | `1.788 ms` | `1.820 ms` | `1.891 ms` |
| `PosturePredictor.predict()` p50 | `11.427 ms` | `3.483 ms` | `4.108 ms` |
| YOLO Pose (`imgsz=640`) p50 / p95 | `197.46 ms` / `289.80 ms` | `147.58 ms` / `195.95 ms` | `561.38 ms` / `1,666.32 ms` |
| End-to-end `_decode_and_process_frame` p50 / p95 | `202.44 ms` / `467.24 ms` | `148.54 ms` / `211.32 ms` | `685.65 ms` / `1,844.29 ms` |
| Steady-state single-frame throughput | `4.94 FPS` | `6.73 FPS` | `1.46 FPS` *(CPU shared with Docker WSL2)* |
| Process RSS memory | `498.2 MB` | — | **`490.7 MB`** |

> Note: The Step 2 clean-host run executed before Docker Desktop WSL2 (`research_postgres`, `research_qdrant`) started on the same CPU; the final post-lock run captures steady-state RSS (`490.7 MB`) and lock behavior under concurrent host WSL2 background load.

### YOLO `imgsz` Sweep (CPU, BEFORE)
| `imgsz` | p50 Latency | p95 Latency | Throughput | Decision |
|---:|---:|---:|---:|---|
| `640` (default) | `219.96 ms` | `747.96 ms` | `4.55 FPS` | Kept as default (`YOLO_IMGSZ=640`) to avoid unvalidated keypoint accuracy regression |
| `480` | `257.63 ms` | `900.71 ms` | `3.88 FPS` | Slower/higher variance on tested CPU |
| `320` | `97.85 ms` | `217.81 ms` | `10.22 FPS` | Available opt-in via `YOLO_IMGSZ=320` for constrained edge CPUs |

---

## 3. Multi-Session WebSocket Concurrency (`1 / 2 / 4 / 8` Clients)

Measured against a live `uvicorn app.app:app` server using concurrent `websockets` clients sending `640x480` JPEG frames under the one-frame-in-flight protocol:

| Scenario | BEFORE (`64bbd8a`) | AFTER (Clean Host) | AFTER (Final + Locks, WSL2 Active) |
|---|---:|---:|---:|
| **First WS frame (fresh server)** | `19,825.0 ms` | `103.8 ms` | **`139.0 ms`** |
| **1 session** (8 frames) | `332.55 ms` / `2,681.47 ms` (`1.16 FPS`) | `116.23 ms` / `153.01 ms` (`7.95 FPS`) | `397.65 ms` / `686.47 ms` (`2.36 FPS`) |
| **2 sessions** (12 frames) | `624.54 ms` / `888.48 ms` (`2.87 FPS`) | `314.43 ms` / `336.62 ms` (`6.44 FPS`) | `604.18 ms` / `909.24 ms` (`2.96 FPS`) |
| **4 sessions** (16 frames) | `1,854.02 ms` / `4,152.67 ms` (`1.72 FPS`) | `628.56 ms` / `730.42 ms` (`6.06 FPS`) | `1,498.88 ms` / `1,696.27 ms` (`2.68 FPS`) |
| **8 sessions** (24 frames) | `2,233.45 ms` / `3,132.05 ms` (`3.48 FPS`) | `1,201.24 ms` / `1,305.31 ms` (`6.42 FPS`) | `3,085.76 ms` / `4,394.74 ms` (`2.34 FPS`) |

### Concurrency & Backpressure Safeguards Added
- `MAX_WS_CONNECTIONS` (default `16`): caps active WebSocket sessions (rejects overflow with close code `1013`), cleaned up in `finally:`.
- `MAX_CONCURRENT_INFERENCES` (default `4`): per-event-loop `asyncio.BoundedSemaphore` with `asyncio.shield(future)` + `add_done_callback` ensures semaphore release happens once after worker exit, even on `INFERENCE_TIMEOUT`.
- `PostureSessionState._state_lock` + `_in_flight_lock`: prevents concurrent mutation and overlapping frames per session.
- `INFERENCE_TIMEOUT_SECONDS` (default `10.0s`): returns structured `SERVER_BUSY` / `INFERENCE_TIMEOUT` JSON errors instead of hanging.

---

## 4. Browser E2E & Docker Verification (Final Code)

- **Headless Chrome E2E (`--use-fake-device-for-media-stream`, CDP):**
  - Verified live `Cam FPS` (`18.8`) vs `AI FPS` (`37.2` with deterministic pose stub), 30-frame calibration -> `correct`, `Reset Baseline` -> `[C]` prompt, `Reset Session` preserving baseline, WebSocket close -> auto-reconnect, `VI/EN` language switch, CSV summary export (`127` bytes), and `375x812` mobile drawer navigation.
- **Docker Build & Runtime Smoke Test (`python:3.12-slim` CPU-only PyTorch wheels, non-root `appuser`):**
  - Image `smart-posture-monitor:v03` built (`2.89 GB`), container verified running as `uid=10001(appuser)`, `GET /api/info` (`200 OK`), `GET /` (`200 OK`), and `/ws/stream` calibration + frame inference (`1,434.2 ms` server, `1,461.3 ms` E2E on port `18000`).

---

## 5. LOPO Weak-Subject Failure Analysis (From `results/v03_lopo/`)

No raw dataset (`data/`) is stored in this repository, so no model retraining or synthetic metric claims were performed. Analysis of the existing `SVM_RBF` out-of-fold predictions (`N = 3,976` scored samples across 14 subjects):

- **Overall:** Mean LOPO Macro-F1 = **0.9199** (`std = 0.1100`), Pooled OOF Macro-F1 = **0.9363**, Pooled OOF Accuracy = **0.9369**.
- **Lowest-performing subjects:**
  1. **`person02` (`Macro-F1 = 0.6719`, `271` samples):**
     - `27 / 60` `forward_slouch` frames and `29 / 61` `lean_right` frames misclassified as `correct` (plus `12` `forward_slouch` as `lean_right`).
     - Cause: smaller relative displacement amplitude compared to the global `SVM_RBF` margin after `REP13` normalization.
  2. **`person13` (`Macro-F1 = 0.6896`, `257` samples):**
     - `correct` (`62/62`), `forward_slouch` (`63/63`), and `lean_left` (`67/67`) are `100%` accurate, **but `62 / 65` `lean_right` frames are misclassified as `forward_slouch`**.
     - Cause: From a ~45° left-side camera, leaning right shifts the upper body *away and diagonally down* in 2D image coordinates (`delta_neck_pitch_deg` median `-12.70°` for `lean_right` vs `-12.94°` for `forward_slouch`; `delta_eye_center_y_body` median `+0.273` vs `+0.314` in `results/v03_lopo/rep13_feature_statistics.csv`), creating overlap along the 2D projection axis.
  3. **`person06` (`Macro-F1 = 0.8719`, `239` samples):** `12 / 35` `lean_left` misclassified as `forward_slouch` and `7 / 35` as `correct`.
  4. **`person04` (`Macro-F1 = 0.8787`, `274` samples):** `17 / 63` `forward_slouch` and `17 / 83` `lean_right` misclassified as `correct`.
