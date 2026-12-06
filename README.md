# Smart Posture Monitor (V03)

Real-time webcam posture monitoring application built with **FastAPI**, **WebSockets**, **YOLO Pose**, **Personal Calibration**, **REP13** relative geometric features, **SVM (RBF)** classification, and **Temporal Smoothing + Yaw Gating**.

> Tiếng Việt: Xem [README.vi.md](README.vi.md) cho tài liệu tiếng Việt trước đó.

---

## Role & Ownership

- **Role:** **Backend & Real-Time Application Engineer (Team of 3)**
- **Direct Ownership:**
  - FastAPI + WebSocket real-time streaming server (`app/app.py`) with per-connection `PostureSessionState` isolation, `asyncio.to_thread` non-blocking inference offloading, payload size capping (`2 MB`), restricted CORS, and safe server-side error handling.
  - Real-time post-processing and tracking modules: `TemporalMonitor` (sliding-window majority vote, hysteresis, conservative Yaw Gating) and monotonic wall-clock `SessionStatistics` (`src/temporal_monitor.py`, `src/session_statistics.py`).
  - One-frame-in-flight / latest-frame-wins browser client & dashboard (`app/templates/index.html`) plus unit, contract, and WebSocket concurrency tests (`tests/`).
- **Collaborative Team Scope (Team of 3):**
  - Experimental dataset collection across 14 subjects (16 recordings), RAW12/REP13 geometric feature design, and nested Leave-One-Person-Out (LOPO) cross-validation experiments (`notebooks/01_eda_dataset.ipynb`, `notebooks/02_training_experiments.ipynb`).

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
| **Pooled OOF Macro-F1** | **93.7%** *(exact: `93.63%` OOF Macro-F1 / `93.69%` OOF Accuracy)* | Aggregated out-of-fold predictions (`N = 3,976`) |

### Per-Class OOF Performance (`SVM_RBF`)

| Class | Precision | Recall | F1 | Support |
|---|---:|---:|---:|---:|
| `correct` | 0.8973 | 0.9828 | 0.9381 | 987 |
| `forward_slouch` | 0.8960 | 0.9200 | 0.9078 | 937 |
| `lean_left` | 0.9841 | 0.9648 | 0.9744 | 1,024 |
| `lean_right` | 0.9742 | 0.8804 | 0.9249 | 1,028 |

![SVM RBF Normalized OOF Confusion Matrix](results/v03_lopo/confusion_matrix_normalized_svm_rbf.png)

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

Optional environment variable:
- `ALLOWED_ORIGINS`: comma-separated CORS origins (defaults to `http://localhost:8000,http://127.0.0.1:8000`).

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
