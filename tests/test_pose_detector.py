from pathlib import Path

import numpy as np
import pytest

from src import pose_detector as pd_mod


class _TensorWrapper:
    def __init__(self, arr: np.ndarray) -> None:
        self._arr = np.asarray(arr, dtype=np.float32)

    def detach(self):
        return self

    def cpu(self):
        return self

    def numpy(self) -> np.ndarray:
        return self._arr

    def __getitem__(self, idx):
        return _TensorWrapper(self._arr[idx])


class _FakeBoxes:
    def __init__(self, xyxy: np.ndarray, conf: np.ndarray) -> None:
        self.xyxy = _TensorWrapper(xyxy)
        self.conf = _TensorWrapper(conf)

    def __len__(self) -> int:
        return len(self.conf.numpy())


class _FakeKeypoints:
    def __init__(self, xy: np.ndarray, conf: np.ndarray) -> None:
        self.xy = _TensorWrapper(xy)
        self.conf = _TensorWrapper(conf)


class _FakeResult:
    def __init__(self, xyxy: np.ndarray, box_conf: np.ndarray, kp_xy: np.ndarray, kp_conf: np.ndarray) -> None:
        self.boxes = _FakeBoxes(xyxy, box_conf)
        self.keypoints = _FakeKeypoints(kp_xy, kp_conf)


class _FakeYOLO:
    def __init__(self, _model_path: str) -> None:
        pass

    def predict(self, **kwargs):
        # Two persons: person 0 is far corner high conf; person 1 is centered
        xyxy = np.array(
            [
                [0.0, 0.0, 60.0, 60.0],
                [240.0, 160.0, 400.0, 400.0],
            ],
            dtype=np.float32,
        )
        box_conf = np.array([0.95, 0.85], dtype=np.float32)
        kp_xy = np.zeros((2, 17, 2), dtype=np.float32)
        kp_xy[1, 0] = [320.0, 200.0]
        kp_xy[1, 1] = [340.0, 180.0]
        kp_xy[1, 2] = [300.0, 180.0]
        kp_xy[1, 3] = [360.0, 190.0]
        kp_xy[1, 5] = [390.0, 300.0]
        kp_xy[1, 6] = [250.0, 300.0]
        kp_conf = np.full((2, 17), 0.9, dtype=np.float32)
        return [_FakeResult(xyxy, box_conf, kp_xy, kp_conf)]


def test_pose_detector_offline_selection_and_6_keypoints(
    monkeypatch, tmp_path: Path
) -> None:
    fake_pt = tmp_path / "yolo26n-pose.pt"
    fake_pt.write_bytes(b"fake")

    monkeypatch.setattr(pd_mod, "YOLO", _FakeYOLO)
    monkeypatch.setattr(pd_mod, "_resolve_device", lambda _d=None: "cpu")

    detector = pd_mod.PoseDetector(model_path=fake_pt, person_conf_threshold=0.45)

    assert detector.detect(None) is None
    with pytest.raises(TypeError):
        detector.detect("not-an-image")  # type: ignore[arg-type]

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    pose = detector.detect(frame)

    assert pose is not None
    assert set(pose["keypoints"].keys()) == {
        "nose",
        "left_eye",
        "right_eye",
        "left_ear",
        "left_shoulder",
        "right_shoulder",
    }
    assert "right_ear" not in pose["keypoints"]
    np.testing.assert_allclose(pose["keypoints"]["nose"][:2], [320.0, 200.0])
