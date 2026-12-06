import base64
import json
from pathlib import Path

import cv2
import numpy as np
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app import app as app_module
from src.inference import PostureInferenceEngine, SharedPostureAssets


def _make_jpeg_data_url(fill_value: int = 0) -> str:
    img = np.full((16, 16, 3), fill_value, dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    b64 = base64.b64encode(buf.tobytes()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


class _MockDetector:
    """Returns pose geometry shifted by frame brightness so clients get distinct baselines."""

    def detect(self, frame: np.ndarray):
        shift = float(np.mean(frame)) / 20.0
        return {
            "person_confidence": 0.95,
            "bbox": [100.0, 80.0, 500.0, 460.0],
            "keypoints": {
                "nose": [320.0 + shift, 200.0, 0.95],
                "left_eye": [340.0 + shift, 180.0, 0.95],
                "right_eye": [300.0 + shift, 180.0, 0.95],
                "left_ear": [370.0 + shift, 190.0, 0.95],
                "left_shoulder": [390.0, 300.0, 0.95],
                "right_shoulder": [250.0, 300.0, 0.95],
            },
        }


class _MockPredictor:
    metadata = {"model_name": "MockSVM", "classes": ["correct", "forward_slouch", "lean_left", "lean_right"]}
    feature_columns = ["f"] * 13
    id_to_label = {0: "correct", 1: "forward_slouch", 2: "lean_left", 3: "lean_right"}

    def __init__(self, raise_on_predict: bool = False) -> None:
        self.raise_on_predict = raise_on_predict

    def predict(self, rep_features: np.ndarray):
        if self.raise_on_predict:
            raise RuntimeError("INTERNAL_SECRET_STACK_TRACE_DO_NOT_LEAK")
        # Return lean_left if head shifted horizontally, otherwise correct
        delta_eye_x = float(rep_features[4])
        if abs(delta_eye_x) > 0.03:
            return {"status": "OK", "raw_label": "lean_left", "label_id": 2, "probability": 0.91}
        return {"status": "OK", "raw_label": "correct", "label_id": 0, "probability": 0.98}


def _make_test_engine(
    calibration_samples: int = 2,
    raise_on_predict: bool = False,
) -> PostureInferenceEngine:
    assets = SharedPostureAssets(
        detector=_MockDetector(),
        predictor=_MockPredictor(raise_on_predict=raise_on_predict),
    )
    return PostureInferenceEngine(
        calibration_samples=calibration_samples,
        fps=15,
        assets=assets,
    )


def test_multi_session_websocket_isolation(monkeypatch) -> None:
    eng = _make_test_engine(calibration_samples=2)
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)

    frame_a = _make_jpeg_data_url(fill_value=10)
    frame_b = _make_jpeg_data_url(fill_value=220)

    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws/stream") as ws_a, client.websocket_connect("/ws/stream") as ws_b:
            # Calibrate Client A only
            ws_a.send_text(json.dumps({"action": "calibrate"}))
            ack_a = ws_a.receive_json()
            assert ack_a["status"] == "CALIBRATING"

            ws_a.send_text(json.dumps({"image": frame_a, "client_time": 1}))
            r_a1 = ws_a.receive_json()
            assert r_a1["status"] == "CALIBRATING"
            assert r_a1["calibrated"] is False

            # Client B stays uncalibrated even while A calibrates
            ws_b.send_text(json.dumps({"image": frame_b, "client_time": 10}))
            r_b1 = ws_b.receive_json()
            assert r_b1["status"] == "CALIBRATION_REQUIRED"
            assert r_b1["calibrated"] is False

            # Finish Client A calibration
            ws_a.send_text(json.dumps({"image": frame_a, "client_time": 2}))
            r_a2 = ws_a.receive_json()
            assert r_a2["status"] == "CALIBRATED"
            assert r_a2["calibrated"] is True

            # Client A runs 3 frames -> reaches OK / correct on 3rd valid sample (min_samples=3)
            for idx in range(3, 6):
                ws_a.send_text(json.dumps({"image": frame_a, "client_time": idx}))
                res_a = ws_a.receive_json()
            assert res_a["status"] == "OK"
            assert res_a["smoothed_label"] == "correct"
            assert res_a["stats"]["correct_frames"] == 1

            # Client B is STILL uncalibrated with 0 frames scored
            ws_b.send_text(json.dumps({"image": frame_b, "client_time": 11}))
            r_b2 = ws_b.receive_json()
            assert r_b2["status"] == "CALIBRATION_REQUIRED"
            assert r_b2["stats"]["correct_frames"] == 0
            assert r_b2["stats"]["total_frames"] == 0

            # Now Client B calibrates with its own distinct baseline (frame_b)
            ws_b.send_text(json.dumps({"action": "calibrate"}))
            assert ws_b.receive_json()["status"] == "CALIBRATING"
            ws_b.send_text(json.dumps({"image": frame_b, "client_time": 12}))
            assert ws_b.receive_json()["status"] == "CALIBRATING"
            ws_b.send_text(json.dumps({"image": frame_b, "client_time": 13}))
            assert ws_b.receive_json()["status"] == "CALIBRATED"

            # Client B sees frame_b as "correct"
            for idx in range(14, 17):
                ws_b.send_text(json.dumps({"image": frame_b, "client_time": idx}))
                res_b = ws_b.receive_json()
            assert res_b["status"] == "OK"
            assert res_b["smoothed_label"] == "correct"
            assert res_b["stats"]["correct_frames"] == 1

            # Client A's baseline must remain isolated (frame_b is shifted relative to frame_a)
            ws_a.send_text(json.dumps({"image": frame_b, "client_time": 6}))
            res_a_shifted = ws_a.receive_json()
            assert res_a_shifted["raw_label"] == "lean_left"
            assert res_a_shifted["smoothed_label"] == "correct"  # temporal smoothing holds steady

            # Resetting Client B's session must not affect Client A's baseline or stats
            ws_b.send_text(json.dumps({"action": "reset_session"}))
            reset_b = ws_b.receive_json()
            assert reset_b["status"] == "OK"
            assert reset_b["stats"]["correct_frames"] == 0

            ws_a.send_text(json.dumps({"image": frame_a, "client_time": 7}))
            res_a_after = ws_a.receive_json()
            assert res_a_after["status"] == "OK"
            assert res_a_after["stats"]["correct_frames"] == 3


def test_oversize_websocket_frame_rejected_safely(monkeypatch) -> None:
    eng = _make_test_engine(calibration_samples=2)
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)

    oversize_payload = json.dumps({"image": "A" * (app_module.MAX_WS_FRAME_BYTES + 1024)})
    valid_frame = _make_jpeg_data_url(fill_value=10)

    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_text(oversize_payload)
            err = ws.receive_json()
            assert err["status"] == "ERROR"
            assert err["code"] == "PAYLOAD_TOO_LARGE"
            assert "2 MB" in err["message"]

            # Connection remains alive and processes subsequent valid frame
            ws.send_text(json.dumps({"image": valid_frame, "client_time": 99}))
            ok_res = ws.receive_json()
            assert ok_res["status"] == "CALIBRATION_REQUIRED"
            assert ok_res["client_time"] == 99


def test_internal_error_does_not_leak_to_ws_client(monkeypatch) -> None:
    eng = _make_test_engine(calibration_samples=1, raise_on_predict=True)
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)

    frame = _make_jpeg_data_url(fill_value=10)

    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_text(json.dumps({"action": "calibrate"}))
            assert ws.receive_json()["status"] == "CALIBRATING"

            ws.send_text(json.dumps({"image": frame, "client_time": 1}))
            assert ws.receive_json()["status"] == "CALIBRATED"

            ws.send_text(json.dumps({"image": frame, "client_time": 2}))
            err = ws.receive_json()
            assert err["status"] == "ERROR"
            assert err["code"] == "PROCESSING_ERROR"
            assert err["client_time"] == 2
            assert "INTERNAL_SECRET_STACK_TRACE_DO_NOT_LEAK" not in json.dumps(err)


def test_cors_configuration_and_no_unsafe_innerhtml(monkeypatch) -> None:
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)
    assert app_module.get_allowed_origins() == [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]

    monkeypatch.setenv("ALLOWED_ORIGINS", "https://posture.example.com, *")
    assert app_module.get_allowed_origins() == ["https://posture.example.com"]

    cors_middlewares = [
        mw for mw in app_module.app.user_middleware if mw.cls is CORSMiddleware
    ]
    assert len(cors_middlewares) == 1
    assert cors_middlewares[0].kwargs["allow_credentials"] is False
    assert "*" not in cors_middlewares[0].kwargs["allow_origins"]

    index_html = (
        Path(__file__).resolve().parents[1] / "app" / "templates" / "index.html"
    ).read_text(encoding="utf-8")
    assert ".innerHTML" not in index_html


def test_http_alert_threshold_does_not_leak_to_new_ws_session(monkeypatch) -> None:
    eng = _make_test_engine(calibration_samples=2)
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)

    created_sessions = []
    orig_create_session = eng.create_session

    def _capture_session(*args, **kwargs):
        sess = orig_create_session(*args, **kwargs)
        created_sessions.append(sess)
        return sess

    monkeypatch.setattr(eng, "create_session", _capture_session)

    with TestClient(app_module.app) as client:
        resp = client.post("/api/set_alert_threshold", json={"seconds": 25})
        assert resp.status_code == 200
        assert eng.stats.alert_threshold_seconds == 25.0

        with client.websocket_connect("/ws/stream") as ws:
            assert len(created_sessions) == 1
            assert created_sessions[0].stats.alert_threshold_seconds == 2.0

            # Non-finite threshold over WS must be rejected cleanly
            ws.send_text(json.dumps({"action": "set_alert_threshold", "seconds": "inf"}))
            err = ws.receive_json()
            assert err["status"] == "ERROR"
            assert err["code"] == "INVALID_PAYLOAD"


def test_cors_rejects_untrusted_origin_on_http_request(monkeypatch) -> None:
    eng = _make_test_engine(calibration_samples=2)
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)

    with TestClient(app_module.app) as client:
        disallowed_preflight = client.options(
            "/api/info",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert disallowed_preflight.status_code == 400
        assert "access-control-allow-origin" not in disallowed_preflight.headers

        disallowed_get = client.get(
            "/api/info",
            headers={"Origin": "https://evil.example"},
        )
        assert "access-control-allow-origin" not in disallowed_get.headers

        allowed_get = client.get(
            "/api/info",
            headers={"Origin": "http://localhost:8000"},
        )
        assert allowed_get.status_code == 200
        assert allowed_get.headers.get("access-control-allow-origin") == "http://localhost:8000"
