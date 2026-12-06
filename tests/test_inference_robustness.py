from pathlib import Path
import json
import time

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import app as app_module
from src import inference as inference_mod
from src.inference import PostureInferenceEngine, SharedPostureAssets
from src.posture_predictor import PosturePredictor


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class _ConfigurableDetector:
    def __init__(self) -> None:
        self.pose = {
            "person_confidence": 0.95,
            "bbox": [100.0, 80.0, 500.0, 460.0],
            "keypoints": {
                "nose": [320.0, 200.0, 0.95],
                "left_eye": [340.0, 180.0, 0.95],
                "right_eye": [300.0, 180.0, 0.95],
                "left_ear": [370.0, 190.0, 0.95],
                "left_shoulder": [390.0, 300.0, 0.95],
                "right_shoulder": [250.0, 300.0, 0.95],
            },
        }
        self.warmed_up = False

    def warmup(self) -> None:
        self.warmed_up = True

    def detect(self, frame: np.ndarray):
        return self.pose


class _SimplePredictor:
    metadata = {"model_name": "MockSVM", "classes": ["correct", "forward_slouch", "lean_left", "lean_right"]}
    feature_columns = ["f"] * 13
    id_to_label = {0: "correct", 1: "forward_slouch", 2: "lean_left", 3: "lean_right"}

    def predict(self, rep_features: np.ndarray):
        return {"status": "OK", "raw_label": "correct", "label_id": 0, "probability": 0.99}


def test_calibration_rejects_head_turn_and_tilted_shoulders() -> None:
    detector = _ConfigurableDetector()
    eng = PostureInferenceEngine(
        calibration_samples=2,
        assets=SharedPostureAssets(detector=detector, predictor=_SimplePredictor()),
    )
    sess = eng.create_session()
    sess.start_calibration()
    frame = np.zeros((32, 32, 3), dtype=np.uint8)

    # Head turned sharply (nose far closer to right_eye than left_eye -> ratio >> 1.8)
    detector.pose["keypoints"]["nose"] = [302.0, 185.0, 0.95]
    res_yaw = eng.process_frame(frame, session=sess)
    assert res_yaw["status"] == "CALIBRATION_SAMPLE_REJECTED"
    assert sess.calibrator.sample_count == 0

    # Extreme head turn where nose == right_eye (dist_right == 0) must still be rejected
    detector.pose["keypoints"]["nose"] = [300.0, 180.0, 0.95]
    res_extreme_yaw = eng.process_frame(frame, session=sess)
    assert res_extreme_yaw["status"] == "CALIBRATION_SAMPLE_REJECTED"
    assert sess.calibrator.sample_count == 0

    # Restore centered nose, tilt shoulders > 20 deg
    detector.pose["keypoints"]["nose"] = [320.0, 200.0, 0.95]
    detector.pose["keypoints"]["left_shoulder"] = [390.0, 240.0, 0.95]
    detector.pose["keypoints"]["right_shoulder"] = [250.0, 340.0, 0.95]
    res_tilt = eng.process_frame(frame, session=sess)
    assert res_tilt["status"] == "CALIBRATION_SAMPLE_REJECTED"
    assert sess.calibrator.sample_count == 0

    # Level shoulders, but head tilted relative to shoulders (head_body_angle > 18 deg)
    detector.pose["keypoints"]["left_shoulder"] = [390.0, 300.0, 0.95]
    detector.pose["keypoints"]["right_shoulder"] = [250.0, 300.0, 0.95]
    detector.pose["keypoints"]["left_eye"] = [340.0, 165.0, 0.95]
    detector.pose["keypoints"]["right_eye"] = [300.0, 195.0, 0.95]
    res_head_tilt = eng.process_frame(frame, session=sess)
    assert res_head_tilt["status"] == "CALIBRATION_SAMPLE_REJECTED"
    assert sess.calibrator.sample_count == 0

    # Restore upright pose -> accepted and calibrated in 2 samples
    detector.pose["keypoints"]["left_eye"] = [340.0, 180.0, 0.95]
    detector.pose["keypoints"]["right_eye"] = [300.0, 180.0, 0.95]
    assert eng.process_frame(frame, session=sess)["status"] == "CALIBRATING"
    assert eng.process_frame(frame, session=sess)["status"] == "CALIBRATED"
    assert sess.is_calibrated is True


def test_prolonged_no_person_resets_temporal_window_only(monkeypatch) -> None:
    detector = _ConfigurableDetector()
    eng = PostureInferenceEngine(
        calibration_samples=1,
        assets=SharedPostureAssets(detector=detector, predictor=_SimplePredictor()),
    )
    sess = eng.create_session()
    sess.no_person_reset_seconds = 3.0
    frame = np.zeros((32, 32, 3), dtype=np.uint8)

    clock = {"t": 0.0}
    monkeypatch.setattr(inference_mod.time, "monotonic", lambda: clock["t"])

    sess.start_calibration()
    assert eng.process_frame(frame, session=sess)["status"] == "CALIBRATED"
    for _ in range(3):
        res = eng.process_frame(frame, session=sess)
    assert res["smoothed_label"] == "correct"
    assert sess.temporal_monitor.get_stats()["valid_samples"] == 3

    # Brief 1s absence keeps temporal window intact
    detector.pose = None
    assert eng.process_frame(frame, session=sess)["status"] == "NO_PERSON"
    clock["t"] = 1.0
    assert eng.process_frame(frame, session=sess)["status"] == "NO_PERSON"
    assert sess.temporal_monitor.get_stats()["valid_samples"] == 3

    # Prolonged absence (>= 3s) clears stale temporal window but keeps baseline
    clock["t"] = 3.5
    assert eng.process_frame(frame, session=sess)["status"] == "NO_PERSON"
    assert sess.temporal_monitor.get_stats()["valid_samples"] == 0
    assert sess.is_calibrated is True


def test_per_session_min_keypoint_confidence_isolation() -> None:
    detector = _ConfigurableDetector()
    detector.pose["keypoints"]["left_ear"] = [370.0, 190.0, 0.50]
    eng = PostureInferenceEngine(
        calibration_samples=1,
        assets=SharedPostureAssets(detector=detector, predictor=_SimplePredictor()),
    )
    sess_low = eng.create_session()
    sess_strict = eng.create_session()
    sess_strict.set_min_keypoint_confidence(0.75)

    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    sess_low.start_calibration()
    sess_strict.start_calibration()

    assert eng.process_frame(frame, session=sess_low)["status"] == "CALIBRATED"
    assert eng.process_frame(frame, session=sess_strict)["status"] == "LOW_CONFIDENCE"


def test_posture_predictor_fast_numpy_matches_dataframe() -> None:
    model_path = PROJECT_ROOT / "models" / "best_model.joblib"
    metadata_path = PROJECT_ROOT / "models" / "training_metadata.json"
    predictor = PosturePredictor(model_path=model_path, metadata_path=metadata_path)

    rng = np.random.default_rng(42)
    samples = rng.normal(loc=0.0, scale=0.5, size=(10, 13))
    for vec in samples:
        fast_out = predictor.predict(vec)
        df = pd.DataFrame([vec], columns=predictor.feature_columns)
        expected_id = int(predictor.model.predict(df)[0])
        assert fast_out["label_id"] == expected_id
        assert fast_out["raw_label"] == predictor.id_to_label[expected_id]


def test_ws_connection_limit_and_disconnect_cleanup(monkeypatch) -> None:
    detector = _ConfigurableDetector()
    eng = PostureInferenceEngine(
        calibration_samples=1,
        assets=SharedPostureAssets(detector=detector, predictor=_SimplePredictor()),
    )
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)
    monkeypatch.setattr(app_module, "MAX_WS_CONNECTIONS", 2)
    monkeypatch.setattr(app_module, "_active_ws_connections", 0)

    with TestClient(app_module.app) as client:
        assert detector.warmed_up is True
        with client.websocket_connect("/ws/stream") as ws1, client.websocket_connect("/ws/stream") as ws2:
            assert client.get("/api/info").json()["active_ws_connections"] == 2
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect("/ws/stream"):
                    pass
            assert exc_info.value.code == 1013

            ws1.send_text(json.dumps({"action": "set_min_confidence", "confidence": 0.6}))
            ack = ws1.receive_json()
            assert ack["status"] == "OK"
            assert ack["confidence"] == pytest.approx(0.6)

        # After both clients disconnect, slot count returns to 0 and new connections work
        assert client.get("/api/info").json()["active_ws_connections"] == 0
        with client.websocket_connect("/ws/stream") as ws3:
            ws3.send_text(json.dumps({"action": "calibrate"}))
            assert ws3.receive_json()["status"] == "CALIBRATING"


def test_raw_confidence_boundary_and_non_finite_handling() -> None:
    detector = _ConfigurableDetector()
    eng = PostureInferenceEngine(
        calibration_samples=1,
        assets=SharedPostureAssets(detector=detector, predictor=_SimplePredictor()),
    )
    sess = eng.create_session()
    frame = np.zeros((32, 32, 3), dtype=np.uint8)

    # 0.349 rounds to 0.35 in JSON, but raw threshold 0.35 must still reject it
    detector.pose["keypoints"]["left_ear"] = [370.0, 190.0, 0.349]
    assert eng.process_frame(frame, session=sess)["status"] == "LOW_CONFIDENCE"

    # NaN confidence must return LOW_CONFIDENCE cleanly instead of raising in round()
    detector.pose["keypoints"]["left_ear"] = [370.0, 190.0, float("nan")]
    res_nan = eng.process_frame(frame, session=sess)
    assert res_nan["status"] == "LOW_CONFIDENCE"
    assert "left_ear" not in res_nan["keypoints"]


def test_posture_predictor_rejects_mismatched_feature_order(tmp_path: Path) -> None:
    import joblib

    model_path = PROJECT_ROOT / "models" / "best_model.joblib"
    metadata_path = PROJECT_ROOT / "models" / "training_metadata.json"
    bad_meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    bad_meta["rep_feature_names"] = list(reversed(bad_meta["rep_feature_names"]))
    bad_meta_path = tmp_path / "bad_meta.json"
    bad_meta_path.write_text(json.dumps(bad_meta), encoding="utf-8")

    assert joblib.load(model_path) is not None
    with pytest.raises(RuntimeError, match="Thứ tự/tên feature"):
        PosturePredictor(model_path=model_path, metadata_path=bad_meta_path)


def test_ws_origin_check_accept_failure_cleanup_and_timeout(monkeypatch) -> None:
    import base64
    import cv2

    class _SlowDetector(_ConfigurableDetector):
        def detect(self, frame: np.ndarray):
            time.sleep(0.25)
            return super().detect(frame)

    eng = PostureInferenceEngine(
        calibration_samples=1,
        assets=SharedPostureAssets(detector=_SlowDetector(), predictor=_SimplePredictor()),
    )
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)
    monkeypatch.setattr(app_module, "_active_ws_connections", 0)
    monkeypatch.setattr(app_module, "INFERENCE_TIMEOUT_SECONDS", 0.05)

    img = np.zeros((16, 16, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    frame_url = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")

    with TestClient(app_module.app) as client:
        # 1. Untrusted cross-origin on WS must be rejected, while same-origin custom port works
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/stream", headers={"Origin": "https://evil.example"}):
                pass
        assert exc_info.value.code == 1008
        assert client.get("/api/info").json()["active_ws_connections"] == 0

        with client.websocket_connect(
            "/ws/stream",
            headers={"Host": "localhost:18000", "Origin": "http://localhost:18000"},
        ) as ws_same_origin:
            ws_same_origin.send_text(json.dumps({"action": "calibrate"}))
            assert ws_same_origin.receive_json()["status"] == "CALIBRATING"
        assert client.get("/api/info").json()["active_ws_connections"] == 0

        # 2. Timeout returns INFERENCE_TIMEOUT cleanly; immediate retry gets FRAME_IN_FLIGHT until worker ends
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_text(json.dumps({"image": frame_url, "client_time": 1}))
            res_timeout = ws.receive_json()
            assert res_timeout["status"] == "ERROR"
            assert res_timeout["code"] == "INFERENCE_TIMEOUT"
            time.sleep(0.3)

        assert client.get("/api/info").json()["active_ws_connections"] == 0

        # 3. Exception during create_session/accept must still clean up _active_ws_connections
        def _boom(*args, **kwargs):
            raise RuntimeError("session init failure")

        monkeypatch.setattr(eng, "create_session", _boom)
        with pytest.raises(RuntimeError):
            with client.websocket_connect("/ws/stream"):
                pass
        assert client.get("/api/info").json()["active_ws_connections"] == 0


def test_ws_worker_exception_after_timeout_releases_locks_once(monkeypatch) -> None:
    import base64
    import cv2

    class _ExplodingSlowDetector(_ConfigurableDetector):
        def __init__(self) -> None:
            super().__init__()
            self.fail_next = True

        def detect(self, frame: np.ndarray):
            if self.fail_next:
                self.fail_next = False
                time.sleep(0.18)
                raise RuntimeError("boom_after_timeout")
            return super().detect(frame)

    detector = _ExplodingSlowDetector()
    eng = PostureInferenceEngine(
        calibration_samples=1,
        assets=SharedPostureAssets(detector=detector, predictor=_SimplePredictor()),
    )
    monkeypatch.setattr(app_module, "engine", eng)
    monkeypatch.setattr(app_module, "get_engine", lambda: eng)
    monkeypatch.setattr(app_module, "_active_ws_connections", 0)
    monkeypatch.setattr(app_module, "MAX_CONCURRENT_INFERENCES", 1)
    monkeypatch.setattr(app_module, "INFERENCE_TIMEOUT_SECONDS", 0.05)

    img = np.zeros((16, 16, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    frame_url = "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("ascii")

    with TestClient(app_module.app) as client:
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_text(json.dumps({"image": frame_url, "client_time": 1}))
            err_timeout = ws.receive_json()
            assert err_timeout["status"] == "ERROR"
            assert err_timeout["code"] == "INFERENCE_TIMEOUT"

            # Wait for slow failing worker thread to exit and release both session lock + semaphore
            time.sleep(0.25)

            # Subsequent frame must succeed, proving semaphore & session locks were released cleanly
            ws.send_text(json.dumps({"image": frame_url, "client_time": 2}))
            ok_res = ws.receive_json()
            assert ok_res["status"] == "CALIBRATION_REQUIRED"
            assert ok_res["client_time"] == 2
