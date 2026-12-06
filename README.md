# Smart Posture Monitor (V03)

Real-time webcam posture monitoring application built with **FastAPI**, **WebSockets**, **YOLO Pose**, **Personal Calibration**, **REP13** relative geometric features, **SVM (RBF)** classification, and **Temporal Smoothing + Yaw Gating**.

> Tiếng Việt: Xem [README.vi.md](README.vi.md) cho tài liệu tiếng Việt trước đó.

---

## Role & Ownership

- **Role:** **Backend & Real-Time Application Engineer (Team of 3)**
- **Direct Ownership:**
  - FastAPI + WebSocket real-time streaming server (`app/app.py`) with per-connection `PostureSessionState` isolation, startup model warm-up, bounded concurrent inference semaphore & timeouts, connection capping (`MAX_WS_CONNECTIONS`), `asyncio.to_thread` offloading, payload size capping (`2 MB`), restricted CORS, and safe server-side error handling.
  - Real-time post-processing, calibration sanity checks, and tracking modules (`src/inference.py`, `src/posture_predictor.py`, `src/temporal_monitor.py`, `src/session_statistics.py`).
  - One-frame-in-flight / latest-frame-wins bilingual (`VI`/`EN`) responsive dashboard (`app/templates/index.html`) plus unit, robustness, contract, and WebSocket concurrency tests (`tests/`).
- **Collaborative Team Scope (Team of 3):**
  - Experimental dataset collection across 14 subjects (16 recordings), RAW12/REP13 geometric feature design, and nested Leave-One-Person-Out (LOPO) cross-validation experiments (`notebooks/01_eda_dataset.ipynb`, `notebooks/02_training_experiments.ipynb`).

---

## Dashboard Preview & Demo Workflow

![Smart Posture Monitor Dashboard](docs/dashboard_preview.png)

1. Start the FastAPI server and open `http://127.0.0.1:8000` (toggle `VI`/`EN` and Light/Dark mode in the top bar).
2. Click **Start Webcam** (does **not** persist webcam frames to disk by default).
3. Sit upright facing the ~45° left-side camera and press **`C`** (or click **Calibrate (C)**) to record 30 valid `correct` frames (head turns and tilted shoulders are automatically rejected during calibration).
4. Monitor live posture badge, ergonomics score, 3 ergonomic angles, **Camera FPS vs AI Inference FPS**, Server/E2E latency, and export session summaries/history to CSV.
5. Press **Reset Baseline** (`reset_calibration`) to re-calibrate or **Reset Session** (`R`) to clear counters while preserving your personal baseline.

---

## Architecture

```mermaid
flowchart LR
    C["Browser Client<br/>One-Frame-in-Flight"] -->|"WebSocket JSON<br/>(<= 2 MB payload cap)"| WS["FastAPI /ws/stream"]
    WS -->|"asyncio.to_thread()"| LOCK["SharedPostureAssets<br/>(Read-Only YOLO Pose + SVM RBF<br/>+ Threading Lock)"]
    LOCK -->|"RAW12 -> REP13 -> Raw Label"| SESS["Per-Connection<br/>PostureSessionState<br/>(PersonalCalibration +<br/>TemporalMonitor +<br/>SessionStatistics)"]
    SESS -->|"Smoothed Posture +<br/>Angles + KPIs JSON"| C
```

### Key Runtime Design Decisions
1. **Per-Session Isolation (`PostureSessionState`):** Read-only ML weights (`PoseDetector`, `PosturePredictor`) are loaded once in `SharedPostureAssets`, while every WebSocket connection receives an isolated `PostureSessionState` owning its own `PersonalCalibration`, `TemporalMonitor`, and `SessionStatistics`.
2. **No Frame Backlog (`One-Frame-in-Flight`):** The browser sends the newest frame only after receiving the server response for the previous frame, preventing queue buildup when CPU inference slows down.
3. **Personal Calibration + REP13:** Each user calibrates on 30 valid `correct` frames (using circular median for angles and median for spatial/scale features) so classification operates on relative `REP13` deltas rather than raw pixel coordinates.
4. **Temporal Smoothing & Yaw Gating:** Invalid/control states (`no_person`, `low_confidence`, `head_turned`) are excluded from the vote window; valid labels pass through majority vote + hysteresis before updating wall-clock `SessionStatistics`.

---

## Honest Evaluation Metrics (V03 — 14 Subjects / 4 Classes)

Evaluated via **nested Leave-One-Person-Out (LOPO)** CV (`person_id` grouping, 0 subject overlap, 480 calibration frames excluded from scoring; **3,976** scored REP13 samples across 14 subjects and 4 classes: `correct`, `forward_slouch`, `lean_left`, `lean_right`).

| Metric | Value | Notes |
|---|---:|---|
| **Selected Model** | `SVM_RBF` | `C=1`, `gamma=0.01`, `class_weight="balanced"`, `StandardScaler` |
| **Unweighted LOPO Macro-F1 (Mean)** | **92.0%** (`0.9199`) | Std `0.1100` across 14 person folds |
| **Worst-Subject LOPO Macro-F1** | **0.67** (`0.6719`) | Reflects cross-subject variance on edge subjects (`person02`, `person13`) |
| **Pooled OOF Macro-F1** | **93.6%** *(exact: `93.63%` OOF Macro-F1 / `93.69%` OOF Accuracy)* | Aggregated out-of-fold predictions (`N = 3,976`) |

### Per-Class OOF Performance (`SVM_RBF`)

| Class | Precision | Recall | F1 | Support |
|---|---:|---:|---:|---:|
| `correct` | 0.8973 | 0.9828 | 0.9381 | 987 |
| `forward_slouch` | 0.8960 | 0.9200 | 0.9078 | 937 |
| `lean_left` | 0.9841 | 0.9648 | 0.9744 | 1,024 |
| `lean_right` | 0.9742 | 0.8804 | 0.9249 | 1,028 |

![SVM RBF Normalized OOF Confusion Matrix](results/v03_lopo/confusion_matrix_normalized_svm_rbf.png)

### Runtime Benchmark Summary (CPU, `640x480` JPEG)

Full methodology, `imgsz` sweep, `1/2/4/8` WebSocket concurrency metrics, and LOPO weak-subject error analysis are documented in [docs/BENCHMARK_REPORT.md](docs/BENCHMARK_REPORT.md).

| Benchmark | BEFORE (`64bbd8a`) | AFTER (Clean Host) | AFTER (Final + Locks, WSL2 Active) |
|---|---:|---:|---:|
| First-frame cold inference | `6,497.6 ms` | **`200.3 ms`** | **`770.8 ms`** *(RSS `490.7 MB`)* |
| First WebSocket frame (fresh `uvicorn`) | `19,825.0 ms` | **`103.8 ms`** | **`139.0 ms`** |
| `PosturePredictor.predict()` p50 | `11.43 ms` | **`3.48 ms`** | **`4.11 ms`** |
| Single-frame E2E p50 / p95 | `202.4 ms` / `467.2 ms` (`4.94 FPS`) | **`148.5 ms` / `211.3 ms`** (`6.73 FPS`) | `685.7 ms` / `1,844.3 ms` (`1.46 FPS`) |
| 8 concurrent WS sessions (p50 / agg FPS) | `2,233.5 ms` / `3.48 FPS` | **`1,201.2 ms` / `6.42 FPS`** | `3,085.8 ms` / `2.34 FPS` |

Verified end-to-end with **56/56 pytest**, headless Chrome fake-webcam E2E, and non-root Docker build/smoke test (`2.89 GB`, `uid=10001(appuser)`).

---

## Quickstart

### 1. Local Setup (Windows / Linux / macOS)

Required artifacts in `models/`:
- `models/best_model.joblib`
- `models/training_metadata.json`
- `models/yolo26n-pose.pt`

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python -m uvicorn app.app:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser, start the webcam, sit upright, and press **`C`** to collect 30 `correct` calibration frames.

Optional environment variables:
- `ALLOWED_ORIGINS`: comma-separated CORS origins (defaults to `http://localhost:8000,http://127.0.0.1:8000`).
- `YOLO_IMGSZ`: YOLO inference resolution (defaults to `640`; e.g., `320` for higher CPU FPS).
- `MAX_WS_CONNECTIONS`, `MAX_CONCURRENT_INFERENCES`, `INFERENCE_TIMEOUT_SECONDS`: server concurrency and backpressure limits.

### 2. Docker (CPU)

```bash
docker build -t smart-posture-monitor:v03 .
docker run --rm -p 8000:8000 \
  -e ALLOWED_ORIGINS="http://localhost:8000,http://127.0.0.1:8000" \
  smart-posture-monitor:v03
```

---

## Testing

All unit, preprocessing, calibration/REP13, training contract, frontend contract, and WebSocket multi-session isolation/security tests run completely offline without a physical webcam:

```bash
python -m pytest tests/ -q
```

---

## Limitations & Non-Medical Disclaimer

- **Camera Angle Dependency:** Data collection and feature geometry (`left_ear` -> `nose` neck pitch proxy) assume a ~45° left-side camera placement; mirroring frames flips `lean_left` and `lean_right`.
- **Cross-Subject Variance:** While mean LOPO Macro-F1 is **92.0%**, edge subjects drop to **0.67** Macro-F1, and `lean_right` has the lowest class recall (`88.0%`, with 69 samples confused with `forward_slouch`).
- **2D Pose Only:** Uses 2D upper-body keypoints without depth sensing; users must complete an initial 30-frame `correct` calibration at session start.
- **Non-Medical Disclaimer:** This project is an academic ergonomics & computer-vision prototype for posture awareness. It is **not** a medical device and must not be used for clinical diagnosis or treatment.
