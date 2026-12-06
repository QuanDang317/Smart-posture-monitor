"""
Smart Posture Monitor - Shadcn UI Dashboard
Web Application built with FastAPI, YOLO Pose, SVM RBF, and Temporal Smoothing (V03).
python -m uvicorn app.app:app --reload
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import math
import os
import sys
import threading
import time
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import cv2
import numpy as np
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ------------------------------------------------------------
# 1. Project paths setup
# ------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.inference import PostureInferenceEngine, PostureSessionState  # noqa: E402

logger = logging.getLogger(__name__)

MODEL_PATH = PROJECT_ROOT / "models" / "best_model.joblib"
METADATA_PATH = PROJECT_ROOT / "models" / "training_metadata.json"
YOLO_MODEL_PATH = PROJECT_ROOT / "models" / "yolo26n-pose.pt"

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = APP_DIR / "templates"
INDEX_HTML_PATH = TEMPLATES_DIR / "index.html"
STATIC_DIR = APP_DIR / "static"

DEFAULT_ALLOWED_ORIGINS = "http://localhost:8000,http://127.0.0.1:8000"
MAX_WS_FRAME_BYTES = 2 * 1024 * 1024  # 2 MB
MAX_DECODED_PIXELS = 3840 * 2160
MAX_WS_CONNECTIONS = max(1, int(os.environ.get("MAX_WS_CONNECTIONS", "16")))
MAX_CONCURRENT_INFERENCES = max(1, int(os.environ.get("MAX_CONCURRENT_INFERENCES", "4")))
INFERENCE_TIMEOUT_SECONDS = max(0.5, float(os.environ.get("INFERENCE_TIMEOUT_SECONDS", "10.0")))
YOLO_IMGSZ = max(160, int(os.environ.get("YOLO_IMGSZ", "640")))


def get_allowed_origins() -> list[str]:
    raw = os.environ.get("ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS)
    origins = [
        origin.strip()
        for origin in raw.split(",")
        if origin.strip() and origin.strip() != "*"
    ]
    return origins or ["http://localhost:8000", "http://127.0.0.1:8000"]


def is_allowed_ws_origin(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    if origin in get_allowed_origins():
        return True
    parsed = urlparse(origin)
    req_host = (websocket.headers.get("host") or "").strip().lower()
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and parsed.netloc.lower() == req_host
    )


# ------------------------------------------------------------
# 2. Engine Singleton & Lifespan Handler
# ------------------------------------------------------------
engine: Optional[PostureInferenceEngine] = None
_engine_lock = threading.Lock()
_ws_conn_lock = threading.Lock()
_active_ws_connections = 0
_loop_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.BoundedSemaphore] = (
    weakref.WeakKeyDictionary()
)


def _get_inference_semaphore() -> asyncio.BoundedSemaphore:
    loop = asyncio.get_running_loop()
    sem = _loop_semaphores.get(loop)
    if sem is None:
        sem = asyncio.BoundedSemaphore(MAX_CONCURRENT_INFERENCES)
        _loop_semaphores[loop] = sem
    return sem


def get_engine() -> PostureInferenceEngine:
    global engine
    if engine is None:
        with _engine_lock:
            if engine is None:
                engine = PostureInferenceEngine(
                    model_path=MODEL_PATH,
                    metadata_path=METADATA_PATH,
                    yolo_path=YOLO_MODEL_PATH,
                    calibration_samples=30,
                    yolo_imgsz=YOLO_IMGSZ,
                )
    return engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize shared read-only model assets and warm up detector once on startup
    eng = get_engine()
    await asyncio.to_thread(eng.warmup)
    yield


# ------------------------------------------------------------
# 3. FastAPI App Initialization
# ------------------------------------------------------------
app = FastAPI(
    title="Smart Posture Monitor - Dashboard",
    version="3.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_allowed_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)

# Frontend dependencies are vendored here so localhost keeps working offline.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class AlertThresholdPayload(BaseModel):
    seconds: int


def _decode_and_process_frame(
    eng: PostureInferenceEngine,
    session: PostureSessionState,
    img_data: str,
) -> Optional[dict[str, Any]]:
    payload = img_data.split(",", 1)[1] if "," in img_data else img_data
    try:
        img_bytes = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None

    if not img_bytes or len(img_bytes) > MAX_WS_FRAME_BYTES:
        return None

    np_arr = np.frombuffer(img_bytes, dtype=np.uint8)
    frame = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
    if frame is None or frame.shape[0] * frame.shape[1] > MAX_DECODED_PIXELS:
        return None

    processing_started = time.perf_counter()
    result = eng.process_frame(frame, session=session)
    result["server_processing_ms"] = round(
        (time.perf_counter() - processing_started) * 1000.0,
        1,
    )
    return result


# ------------------------------------------------------------
# 4. HTTP & WebSocket Routes
# ------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def index_view(request: Request):
    if INDEX_HTML_PATH.exists():
        return HTMLResponse(content=INDEX_HTML_PATH.read_text(encoding="utf-8"))
    return HTMLResponse("<h1>index.html not found</h1>", status_code=404)


@app.post("/api/reset_session")
async def reset_session_api():
    eng = get_engine()
    if hasattr(eng, "reset_session"):
        eng.reset_session()
    return JSONResponse({"status": "OK", "message": "Session reset successful"})


@app.post("/api/calibrate")
async def start_calibration_api():
    """Endpoint HTTP hỗ trợ kích hoạt hiệu chuẩn dáng ngồi chuẩn."""
    eng = get_engine()
    if hasattr(eng, "start_calibration"):
        eng.start_calibration()
    return JSONResponse({"status": "OK", "message": "Calibration started"})


@app.post("/api/set_alert_threshold")
async def set_alert_threshold(payload: AlertThresholdPayload):
    eng = get_engine()
    # 1. Giới hạn số giây hợp lệ (từ 1 đến 60 giây)
    seconds = max(1, min(payload.seconds, 60))
    # The setting is wall-clock time; inference throughput is intentionally
    # irrelevant here.
    if hasattr(eng, "stats"):
        eng.stats.alert_threshold_seconds = float(seconds)
    return {
        "status": "OK",
        "seconds": seconds,
        "message": f"Cảnh báo sau {seconds} giây",
    }


@app.get("/api/info")
async def get_system_info():
    eng = get_engine()
    metadata = getattr(eng.predictor, "metadata", {})
    with _ws_conn_lock:
        active_connections = _active_ws_connections
    return {
        "model_name": metadata.get("model_name", "SVM Classifier (RBF) - REP13"),
        "yolo_model": "YOLO Pose (yolo26n-pose.pt)",
        "yolo_imgsz": getattr(eng.detector, "imgsz", YOLO_IMGSZ),
        "features_count": len(getattr(eng.predictor, "feature_columns", [])),
        "classes": metadata.get("classes", list(getattr(eng.predictor, "id_to_label", {}).values())),
        "is_calibrated": getattr(eng, "is_calibrated", False),
        "active_ws_connections": active_connections,
        "max_ws_connections": MAX_WS_CONNECTIONS,
    }


@app.websocket("/ws/stream")
async def websocket_stream(websocket: WebSocket):
    global _active_ws_connections
    if not is_allowed_ws_origin(websocket):
        await websocket.close(code=1008, reason="Origin not allowed")
        return

    with _ws_conn_lock:
        if _active_ws_connections >= MAX_WS_CONNECTIONS:
            rejected = True
        else:
            _active_ws_connections += 1
            rejected = False

    if rejected:
        await websocket.close(code=1013, reason="Server busy: max WebSocket connections reached")
        return

    try:
        eng = get_engine()
        session = eng.create_session()
        inference_sem = _get_inference_semaphore()
        await websocket.accept()
        while True:
            data = await websocket.receive_text()
            if len(data.encode("utf-8")) > MAX_WS_FRAME_BYTES:
                await websocket.send_json({
                    "status": "ERROR",
                    "code": "PAYLOAD_TOO_LARGE",
                    "message": "Frame payload exceeds maximum allowed size (2 MB).",
                })
                continue

            client_time = None
            try:
                msg = json.loads(data)
                if not isinstance(msg, dict):
                    await websocket.send_json({
                        "status": "ERROR",
                        "code": "INVALID_PAYLOAD",
                        "message": "Invalid WebSocket message payload.",
                    })
                    continue

                # 1. Lấy mốc thời gian client gửi lên
                client_time = msg.get("client_time")

                # Bắt tín hiệu điều khiển phiên từ frontend
                action = msg.get("action", "")
                if action:
                    if action == "calibrate":
                        session.start_calibration()
                        await websocket.send_json({
                            "status": "CALIBRATING",
                            "message": "Đang bắt đầu thu thập mốc chuẩn cá nhân...",
                            "calibrated": False,
                            "calibration_progress": 0.0,
                        })
                    elif action == "reset_calibration":
                        session.reset_calibration()
                        await websocket.send_json({
                            "status": "CALIBRATION_REQUIRED",
                            "message": "Đã xóa mốc chuẩn cá nhân",
                            "calibrated": False,
                            "calibration_progress": 0.0,
                        })
                    elif action == "reset_session":
                        session.reset_session()
                        await websocket.send_json({
                            "status": "OK",
                            "message": "Session reset successful",
                            "stats": session.stats.to_dict(),
                        })
                    elif action == "set_alert_threshold":
                        try:
                            raw_seconds = float(msg.get("seconds", 2))
                            if not math.isfinite(raw_seconds):
                                raise ValueError("Non-finite alert threshold")
                            seconds = session.set_alert_threshold(raw_seconds)
                        except (TypeError, ValueError, OverflowError):
                            await websocket.send_json({
                                "status": "ERROR",
                                "code": "INVALID_PAYLOAD",
                                "message": "Invalid alert threshold value.",
                            })
                            continue
                        await websocket.send_json({
                            "status": "OK",
                            "seconds": seconds,
                            "message": f"Cảnh báo sau {seconds} giây",
                        })
                    elif action == "set_min_confidence":
                        try:
                            raw_conf = float(msg.get("confidence", 0.35))
                            if not math.isfinite(raw_conf):
                                raise ValueError("Non-finite confidence")
                            conf = session.set_min_keypoint_confidence(raw_conf)
                        except (TypeError, ValueError, OverflowError):
                            await websocket.send_json({
                                "status": "ERROR",
                                "code": "INVALID_PAYLOAD",
                                "message": "Invalid keypoint confidence value.",
                            })
                            continue
                        await websocket.send_json({
                            "status": "OK",
                            "confidence": conf,
                            "message": f"Ngưỡng tin cậy keypoint: {conf:.2f}",
                        })
                    else:
                        await websocket.send_json({
                            "status": "ERROR",
                            "code": "UNKNOWN_ACTION",
                            "message": "Unsupported WebSocket action.",
                        })
                    # Action-only messages are not image frames.
                    continue

                img_data = msg.get("image")
                if not isinstance(img_data, str) or not img_data.strip():
                    await websocket.send_json({
                        "status": "ERROR",
                        "code": "MISSING_IMAGE",
                        "message": "Missing image data",
                        "client_time": client_time,
                    })
                    continue

                if not session.try_begin_frame():
                    await websocket.send_json({
                        "status": "ERROR",
                        "code": "FRAME_IN_FLIGHT",
                        "message": "Previous frame still processing.",
                        "client_time": client_time,
                    })
                    continue

                try:
                    await asyncio.wait_for(inference_sem.acquire(), timeout=INFERENCE_TIMEOUT_SECONDS)
                except asyncio.TimeoutError:
                    session.end_frame()
                    await websocket.send_json({
                        "status": "ERROR",
                        "code": "SERVER_BUSY",
                        "message": "Server inference queue is busy; try again.",
                        "client_time": client_time,
                    })
                    continue
                except Exception:
                    session.end_frame()
                    raise

                def _run_frame_worker() -> Optional[dict[str, Any]]:
                    try:
                        return _decode_and_process_frame(eng, session, img_data)
                    finally:
                        session.end_frame()

                loop = asyncio.get_running_loop()
                try:
                    future = loop.run_in_executor(None, _run_frame_worker)
                except Exception:
                    session.end_frame()
                    inference_sem.release()
                    raise

                sem_released = False

                def _release_sem(_fut: asyncio.Future[Any]) -> None:
                    nonlocal sem_released
                    if sem_released:
                        return
                    sem_released = True
                    if not _fut.cancelled():
                        exc = _fut.exception()
                        if exc is not None:
                            logger.warning(
                                "Background frame worker failed: %s: %s",
                                type(exc).__name__,
                                exc,
                            )
                    try:
                        inference_sem.release()
                    except ValueError:
                        pass

                future.add_done_callback(_release_sem)

                try:
                    result = await asyncio.wait_for(
                        asyncio.shield(future),
                        timeout=INFERENCE_TIMEOUT_SECONDS,
                    )
                except asyncio.TimeoutError:
                    await websocket.send_json({
                        "status": "ERROR",
                        "code": "INFERENCE_TIMEOUT",
                        "message": "Frame inference timed out.",
                        "client_time": client_time,
                    })
                    continue

                if result is not None:
                    # 2. Gắn ngược lại client_time vào kết quả trước khi gửi đi
                    if client_time is not None:
                        result["client_time"] = client_time
                    await websocket.send_json(result)
                else:
                    await websocket.send_json({
                        "status": "ERROR",
                        "code": "DECODE_FAILED",
                        "message": "Frame decode failed",
                        "client_time": client_time,
                    })
            except json.JSONDecodeError:
                await websocket.send_json({
                    "status": "ERROR",
                    "code": "INVALID_PAYLOAD",
                    "message": "Invalid JSON message.",
                })
            except WebSocketDisconnect:
                raise
            except Exception:
                logger.exception("Unhandled error processing WebSocket message")
                error_result: dict[str, Any] = {
                    "status": "ERROR",
                    "code": "PROCESSING_ERROR",
                    "message": "Unable to process frame.",
                }
                if client_time is not None:
                    error_result["client_time"] = client_time
                try:
                    await websocket.send_json(error_result)
                except (WebSocketDisconnect, RuntimeError):
                    break
    except WebSocketDisconnect:
        pass
    finally:
        with _ws_conn_lock:
            _active_ws_connections = max(0, _active_ws_connections - 1)


# ------------------------------------------------------------
# 5. Entry point
# ------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    print("Khởi chạy ứng dụng tại http://localhost:8000 ...")
    uvicorn.run(app, host="0.0.0.0", port=8000)
