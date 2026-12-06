import numpy as np

from src.feature_extractor import FeatureExtractor


def _sample_pose(conf: float = 0.95) -> dict:
    return {
        "keypoints": {
            "nose": [320.0, 200.0, conf],
            "left_eye": [340.0, 180.0, conf],
            "right_eye": [300.0, 180.0, conf],
            "left_ear": [370.0, 190.0, conf],
            "left_shoulder": [390.0, 300.0, conf],
            "right_shoulder": [250.0, 300.0, conf],
        }
    }


def test_feature_extractor_returns_12_raw_features() -> None:
    extractor = FeatureExtractor(min_keypoint_confidence=0.35)
    features = extractor.extract(_sample_pose())

    assert features is not None
    assert features.shape == (12,)
    assert np.isfinite(features).all()

    as_dict = extractor.as_dict(features)
    assert list(as_dict.keys()) == list(FeatureExtractor.FEATURE_NAMES)
    assert as_dict["inter_eye_distance_px"] == 40.0
    assert as_dict["shoulder_width_px"] == 140.0
    assert as_dict["eye_shoulder_vertical_gap_px"] == 120.0


def test_feature_extractor_rejects_low_confidence_and_invalid_geometry() -> None:
    extractor = FeatureExtractor(min_keypoint_confidence=0.35)

    assert extractor.extract(None) is None
    assert extractor.extract(_sample_pose(conf=0.20)) is None

    coincident_eyes = _sample_pose()
    coincident_eyes["keypoints"]["right_eye"] = [340.0, 180.0, 0.95]
    assert extractor.extract(coincident_eyes) is None

    missing_kp = _sample_pose()
    del missing_kp["keypoints"]["left_ear"]
    assert extractor.extract(missing_kp) is None
