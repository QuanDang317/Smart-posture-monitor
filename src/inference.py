from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Optional

import numpy as np

from src.feature_extractor import FeatureExtractor
from src.personal_calibration import PersonalCalibration
from src.pose_detector import PoseDetector
from src.posture_predictor import PosturePredictor
from src.representation_builder import RepresentationBuilder
from src.session_statistics import SessionStatistics
from src.temporal_monitor import VALID_LABELS, TemporalMonitor


class SharedPostureAssets:
    """Read-only shared ML/CV model assets guarded by a lock for thread-safe inference."""

    def __init__(
        self,
        model_path: Optional[Path] = None,
        metadata_path: Optional[Path] = None,
        yolo_path: Optional[Path] = None,
        detector: Optional[Any] = None,
        extractor: Optional[FeatureExtractor] = None,
        representation_builder: Optional[RepresentationBuilder] = None,
        predictor: Optional[Any] = None,
    ) -> None:
        self.extractor = extractor or FeatureExtractor(min_keypoint_confidence=0.35)
        if len(FeatureExtractor.FEATURE_NAMES) != PersonalCalibration.FEATURE_DIM:
            raise RuntimeError(
                f"FeatureExtractor ({len(FeatureExtractor.FEATURE_NAMES)}) "
                f"không khớp PersonalCalibration ({PersonalCalibration.FEATURE_DIM})"
            )
        self.representation_builder = representation_builder or RepresentationBuilder()
        self.detector = detector or PoseDetector(model_path=yolo_path, person_conf_threshold=0.45)
        if predictor is not None:
            self.predictor = predictor
        else:
            if model_path is None or metadata_path is None:
                raise ValueError("model_path and metadata_path are required when predictor is not provided.")
            self.predictor = PosturePredictor(model_path=model_path, metadata_path=metadata_path)
        self.lock = threading.Lock()


class PostureSessionState:
    """Mutable per-connection session state isolated from other WebSocket clients."""

    def __init__(
        self,
        calibration_samples: int = 30,
        fps: int = 15,
        alert_threshold_seconds: float = 2.0,
    ) -> None:
        if calibration_samples <= 0:
            raise ValueError("calibration_samples phải lớn hơn 0.")
        self.calibration_samples = int(calibration_samples)
        self.fps = int(fps)
        self.calibrator = PersonalCalibration(target_samples=self.calibration_samples)
        self.temporal_monitor = TemporalMonitor(
            fps=self.fps,
            window_size=7,
            min_samples=3,
            hysteresis_frames=2,
            yaw_mode="conservative",
        )
        self.stats = SessionStatistics(alert_threshold_seconds=float(alert_threshold_seconds))
        self._is_calibrating = False

    @property
    def is_calibrated(self) -> bool:
        return self.calibrator.is_ready

    @property
    def is_calibrating(self) -> bool:
        return self._is_calibrating

    @property
    def calibration_progress(self) -> float:
        return self.calibrator.progress

    def start_calibration(self) -> None:
        """Bắt đầu thu mẫu Personal Baseline mới cho session hiện tại."""
        self.calibrator.reset()
        self.temporal_monitor.reset()
        self.stats.update(None, status="CALIBRATING")
        self._is_calibrating = True

    def reset_calibration(self) -> None:
        """Xóa baseline và dừng calibration cho session hiện tại."""
        self.calibrator.reset()
        self.temporal_monitor.reset()
        self.stats.update(None, status="CALIBRATION_REQUIRED")
        self._is_calibrating = False

    def reset_session(self) -> None:
        """Đặt lại số liệu thống kê và temporal window mà không xóa baseline."""
        self.temporal_monitor.reset()
        self.stats.reset()

    def set_alert_threshold(self, seconds: float) -> int:
        clamped = max(1, min(int(seconds), 60))
        self.stats.alert_threshold_seconds = float(clamped)
        return clamped


class PostureInferenceEngine:
    """
    Điều phối pipeline inference cho Smart Posture Monitor V03.
    Tách biệt shared read-only model assets và per-connection PostureSessionState.
    """

    RAW_FEATURE_COUNT = PersonalCalibration.FEATURE_DIM
    REP_FEATURE_COUNT = len(RepresentationBuilder.OUTPUT_FEATURE_NAMES)

    def __init__(
        self,
        model_path: Optional[Path] = None,
        metadata_path: Optional[Path] = None,
        yolo_path: Optional[Path] = None,
        calibration_samples: int = 30,
        fps: int = 15,
        assets: Optional[SharedPostureAssets] = None,
    ) -> None:
        if calibration_samples <= 0:
            raise ValueError("calibration_samples phải lớn hơn 0.")

        self.assets = assets or SharedPostureAssets(
            model_path=model_path,
            metadata_path=metadata_path,
            yolo_path=yolo_path,
        )
        self.detector = self.assets.detector
        self.extractor = self.assets.extractor
        self.representation_builder = self.assets.representation_builder
        self.predictor = self.assets.predictor

        self.calibration_samples = calibration_samples
        self.fps = fps
        self.default_session = self.create_session()

    def create_session(
        self,
        calibration_samples: Optional[int] = None,
        alert_threshold_seconds: Optional[float] = None,
    ) -> PostureSessionState:
        """Tạo trạng thái phiên độc lập cho một kết nối WebSocket mới."""
        default_threshold = (
            self.default_session.stats.alert_threshold_seconds
            if hasattr(self, "default_session")
            else 2.0
        )
        return PostureSessionState(
            calibration_samples=calibration_samples or self.calibration_samples,
            fps=self.fps,
            alert_threshold_seconds=(
                default_threshold
                if alert_threshold_seconds is None
                else alert_threshold_seconds
            ),
        )

    @property
    def calibrator(self) -> PersonalCalibration:
        return self.default_session.calibrator

    @property
    def temporal_monitor(self) -> TemporalMonitor:
        return self.default_session.temporal_monitor

    @property
    def stats(self) -> SessionStatistics:
        return self.default_session.stats

    # ============================================================
    # Calibration state (default session compatibility)
    # ============================================================

    @property
    def is_calibrated(self) -> bool:
        return self.default_session.is_calibrated

    @property
    def is_calibrating(self) -> bool:
        return self.default_session.is_calibrating

    @property
    def calibration_progress(self) -> float:
        return self.default_session.calibration_progress

    def start_calibration(self) -> None:
        """Bắt đầu thu 30 mẫu Personal Baseline mới."""
        self.default_session.start_calibration()

    def reset_calibration(self) -> None:
        """Xóa baseline và dừng calibration."""
        self.default_session.reset_calibration()

    def reset_session(self) -> None:
        """Đặt lại số liệu thống kê phiên làm việc."""
        self.default_session.reset_session()

    # ============================================================
    # Main inference flow
    # ============================================================

    def process_frame(
        self,
        frame_bgr: np.ndarray,
        session: Optional[PostureSessionState] = None,
    ) -> dict[str, Any]:
        sess = session if session is not None else self.default_session

        with self.assets.lock:
            pose = self.assets.detector.detect(frame_bgr)

        # 1. Không tìm thấy người
        if pose is None:
            sess.stats.update("no_person", status="NO_PERSON")
            return self._build_no_person_result(sess)

        keypoints = self._extract_keypoints(pose)
        bbox = self._extract_bbox(pose)
        raw_features = self.assets.extractor.extract(pose)

        # 2. Keypoints không đủ độ tin cậy
        if raw_features is None:
            sess.stats.update("evaluating", status="LOW_CONFIDENCE")
            return self._build_low_confidence_result(sess, bbox=bbox, keypoints=keypoints)

        raw_features = self._validate_raw_features(raw_features)
        angles = self._extract_angles(raw_features)

        # Tính proxy quay đầu (face_rotation_proxy): dist(left_eye, nose) / dist(right_eye, nose)
        face_rotation_proxy = self._calculate_face_rotation_proxy(pose)

        # 3. Đang thu 30 mẫu mốc chuẩn Baseline
        if sess.is_calibrating:
            return self._process_calibration_frame(
                sess=sess,
                raw_features=raw_features,
                bbox=bbox,
                keypoints=keypoints,
                angles=angles,
            )

        # 4. Chưa hiệu chuẩn Baseline
        if not sess.is_calibrated:
            sess.stats.update(None, status="CALIBRATION_REQUIRED")
            return self._build_calibration_required_result(
                sess=sess,
                bbox=bbox,
                keypoints=keypoints,
                angles=angles,
            )

        # 5. Đã có baseline: RAW12 -> REP13 -> Predict
        baseline = sess.calibrator.baseline
        if baseline is None:
            raise RuntimeError("Baseline RAW12 không tồn tại dù đã sẵn sàng.")

        rep_features = self.assets.representation_builder.transform(raw_features, baseline)
        with self.assets.lock:
            prediction = self.assets.predictor.predict(rep_features)
        raw_label = prediction["raw_label"]

        if raw_label not in VALID_LABELS:
            sess.stats.update(None, status="LOW_CONFIDENCE")
            return self._build_low_confidence_result(
                sess=sess,
                bbox=bbox,
                keypoints=keypoints,
            )

        # 6. Làm mượt bằng Temporal Smoothing + Yaw Gating
        smoothed_label = sess.temporal_monitor.update(
            raw_prediction=raw_label,
            face_rotation_proxy=face_rotation_proxy,
        )
        temporal_stats = sess.temporal_monitor.get_stats()

        # 7. Thống kê phiên & Kích hoạt chuông còi cảnh báo
        if (
            smoothed_label in VALID_LABELS
            and not temporal_stats["yaw_gated"]
        ):
            trigger_alert = sess.stats.update(label=smoothed_label, status="OK")
        else:
            trigger_alert = sess.stats.update(None, status="LOW_CONFIDENCE")

        return {
            "has_person": True,
            "status": "OK",
            "message": "Phát hiện tư thế thành công",
            "bbox": bbox,
            "keypoints": keypoints,
            "angles": angles,
            "raw_label": raw_label,
            "smoothed_label": smoothed_label,
            "label_id": prediction["label_id"],
            "probability": prediction["probability"],
            "display_confidence": temporal_stats["display_confidence"],
            "trigger_alert": trigger_alert,
            "calibrated": True,
            "calibration_progress": 1.0,
            "stats": sess.stats.to_dict(),
        }

    # ============================================================
    # Helpers
    # ============================================================

    def _process_calibration_frame(
        self,
        sess: PostureSessionState,
        raw_features: np.ndarray,
        bbox: list[int] | None,
        keypoints: dict[str, list[float]],
        angles: dict[str, float],
    ) -> dict[str, Any]:
        accepted = sess.calibrator.add_sample(raw_features)

        if not accepted:
            sess.stats.update(None, status="CALIBRATION_SAMPLE_REJECTED")
            return {
                "has_person": True,
                "status": "CALIBRATION_SAMPLE_REJECTED",
                "message": "Mẫu calibration không hợp lệ",
                "bbox": bbox,
                "keypoints": keypoints,
                "angles": angles,
                "raw_label": None,
                "smoothed_label": "evaluating",
                "label_id": None,
                "probability": None,
                "display_confidence": None,
                "trigger_alert": False,
                "calibrated": sess.is_calibrated,
                "calibration_progress": sess.calibration_progress,
                "stats": sess.stats.to_dict(),
            }

        if sess.calibrator.is_ready:
            sess._is_calibrating = False
            sess.stats.update(None, status="CALIBRATED")
            return {
                "has_person": True,
                "status": "CALIBRATED",
                "message": "Calibration hoàn thành",
                "bbox": bbox,
                "keypoints": keypoints,
                "angles": angles,
                "raw_label": None,
                "smoothed_label": "evaluating",
                "label_id": None,
                "probability": None,
                "display_confidence": None,
                "trigger_alert": False,
                "calibrated": True,
                "calibration_progress": 1.0,
                "stats": sess.stats.to_dict(),
            }

        sess.stats.update(None, status="CALIBRATING")
        return {
            "has_person": True,
            "status": "CALIBRATING",
            "message": f"Đang hiệu chuẩn: {sess.calibrator.sample_count}/{sess.calibration_samples}",
            "bbox": bbox,
            "keypoints": keypoints,
            "angles": angles,
            "raw_label": None,
            "smoothed_label": "evaluating",
            "label_id": None,
            "probability": None,
            "display_confidence": None,
            "trigger_alert": False,
            "calibrated": False,
            "calibration_progress": sess.calibration_progress,
            "stats": sess.stats.to_dict(),
        }

    @staticmethod
    def _calculate_face_rotation_proxy(pose: dict[str, Any]) -> Optional[float]:
        try:
            kps = pose.get("keypoints", {})
            nose = np.asarray(kps["nose"][:2], dtype=float)
            left_eye = np.asarray(kps["left_eye"][:2], dtype=float)
            right_eye = np.asarray(kps["right_eye"][:2], dtype=float)

            dist_left = float(np.linalg.norm(nose - left_eye))
            dist_right = float(np.linalg.norm(nose - right_eye))

            if dist_right <= 1e-5:
                return None
            return dist_left / dist_right
        except Exception:
            return None

    def _validate_raw_features(self, features: np.ndarray | list[float]) -> np.ndarray:
        array = np.asarray(features, dtype=np.float64)
        if array.ndim != 1 or array.shape != (self.RAW_FEATURE_COUNT,) or not np.isfinite(array).all():
            raise ValueError(f"RAW features không hợp lệ: shape {array.shape}")
        return array

    @staticmethod
    def _extract_keypoints(pose: dict[str, Any]) -> dict[str, list[float]]:
        output: dict[str, list[float]] = {}
        for name, value in pose.get("keypoints", {}).items():
            array = np.asarray(value, dtype=float).reshape(-1)
            if len(array) >= 2 and np.isfinite(array[:2]).all():
                conf = float(array[2]) if len(array) >= 3 else 1.0
                output[name] = [round(float(array[0]), 1), round(float(array[1]), 1), round(conf, 2)]
        return output

    @staticmethod
    def _extract_bbox(pose: dict[str, Any]) -> list[int] | None:
        bbox = pose.get("bbox")
        if bbox is None:
            return None
        array = np.asarray(bbox, dtype=float).reshape(-1)
        if len(array) >= 4 and np.isfinite(array[:4]).all():
            return [int(array[0]), int(array[1]), int(array[2]), int(array[3])]
        return None

    @staticmethod
    def _extract_angles(raw_features: np.ndarray) -> dict[str, float]:
        """
        Quy đổi các góc RAW12 sang chuẩn hiển thị công thái học trên giao diện:
        - Vai: Đưa về quanh mốc 0° (thay vì +-180° do ngược chiều trục X).
        - Đầu - Trọng lực: Quy đổi sang độ lệch góc so với phương thẳng đứng (0° - 45°).
        - Đầu - Thân: Giữ nguyên độ lệch quanh mốc 0°.
        """
        feature_map = dict(zip(FeatureExtractor.FEATURE_NAMES, raw_features))

        raw_sh = float(feature_map.get("shoulder_roll_deg", 0.0))
        raw_neck = float(feature_map.get("neck_pitch_deg", 0.0))
        raw_diff = float(feature_map.get("head_shoulder_roll_diff_deg", 0.0))

        # 1. Chuẩn hóa góc vai về quanh mốc 0°:
        # Trong FeatureExtractor: arctan2(left -> right) dao động quanh +-180°
        sh = raw_sh - 180.0 if raw_sh > 0 else raw_sh + 180.0

        # 2. Chuẩn hóa góc gập cổ (neck pitch) sang góc so với trọng lực (0° - 45°):
        # raw_neck tính so với phương ngang ảnh (~150° - 165° lúc ngồi thẳng)
        neck = abs(180.0 - raw_neck)

        # 3. Chuẩn hóa góc lệch đầu - thân về [-90°, 90°]:
        diff = (raw_diff + 180.0) % 360.0 - 180.0

        sh_clean = round(sh, 1)
        neck_clean = round(neck, 1)
        diff_clean = round(diff, 1)

        return {
            # Key theo giao diện Frontend (index.html)
            "shoulder_angle": sh_clean,
            "head_gravity_angle": neck_clean,
            "head_body_angle": diff_clean,

            # Key theo tên biến V03
            "shoulder_roll_deg": sh_clean,
            "neck_pitch_deg": neck_clean,
            "head_shoulder_roll_diff_deg": diff_clean,
        }

    def _build_no_person_result(self, sess: PostureSessionState) -> dict[str, Any]:
        return {
            "has_person": False,
            "status": "NO_PERSON",
            "message": "Không tìm thấy người trong camera",
            "bbox": None,
            "keypoints": {},
            "angles": {},
            "raw_label": "no_person",
            "smoothed_label": "no_person",
            "label_id": None,
            "probability": None,
            "display_confidence": None,
            "trigger_alert": False,
            "calibrated": sess.is_calibrated,
            "calibration_progress": sess.calibration_progress,
            "stats": sess.stats.to_dict(),
        }

    def _build_low_confidence_result(
        self,
        sess: PostureSessionState,
        bbox: list[int] | None,
        keypoints: dict[str, list[float]],
    ) -> dict[str, Any]:
        return {
            "has_person": True,
            "status": "LOW_CONFIDENCE",
            "message": "Keypoint bị che khuất hoặc không rõ",
            "bbox": bbox,
            "keypoints": keypoints,
            "angles": {},
            "raw_label": None,
            "smoothed_label": "evaluating",
            "label_id": None,
            "probability": None,
            "display_confidence": None,
            "trigger_alert": False,
            "calibrated": sess.is_calibrated,
            "calibration_progress": sess.calibration_progress,
            "stats": sess.stats.to_dict(),
        }

    def _build_calibration_required_result(
        self,
        sess: PostureSessionState,
        bbox: list[int] | None,
        keypoints: dict[str, list[float]],
        angles: dict[str, float],
    ) -> dict[str, Any]:
        return {
            "has_person": True,
            "status": "CALIBRATION_REQUIRED",
            "message": "Cần calibration trước khi dự đoán tư thế",
            "bbox": bbox,
            "keypoints": keypoints,
            "angles": angles,
            "raw_label": None,
            "smoothed_label": "evaluating",
            "label_id": None,
            "probability": None,
            "display_confidence": None,
            "trigger_alert": False,
            "calibrated": False,
            "calibration_progress": sess.calibration_progress,
            "stats": sess.stats.to_dict(),
        }
