import numpy as np
import pytest

from src.feature_extractor import FeatureExtractor
from src.personal_calibration import PersonalCalibration
from src.representation_builder import RepresentationBuilder


def _raw12_sample(
    angle_val: float = 0.0,
    spatial_val: float = 100.0,
    scale_val: float = 50.0,
) -> np.ndarray:
    vec = np.zeros(PersonalCalibration.FEATURE_DIM, dtype=np.float64)
    vec[:4] = angle_val
    vec[4:9] = spatial_val
    vec[9:] = scale_val
    return vec


def test_personal_calibration_median_and_circular_angles() -> None:
    calibration = PersonalCalibration(target_samples=3)
    s1 = _raw12_sample(angle_val=179.0, spatial_val=10.0, scale_val=100.0)
    s2 = _raw12_sample(angle_val=-179.0, spatial_val=30.0, scale_val=100.0)
    s3 = _raw12_sample(angle_val=178.0, spatial_val=50.0, scale_val=100.0)

    assert calibration.add_sample(s1) is True
    assert calibration.add_sample(s2) is True
    assert not calibration.is_ready
    assert calibration.add_sample(s3) is True

    assert calibration.is_ready is True
    assert calibration.sample_count == 3
    assert calibration.progress == 1.0
    assert calibration.baseline_shoulder_width == pytest.approx(100.0)

    baseline = calibration.baseline
    assert baseline is not None
    # Circular median of [179, -179, 178] must stay near ±180°, not 0°.
    assert abs(abs(baseline[0]) - 179.0) <= 1.0
    np.testing.assert_allclose(baseline[4:9], 30.0)
    np.testing.assert_allclose(baseline[9:], 100.0)


def test_personal_calibration_reset_and_validation() -> None:
    calibration = PersonalCalibration(target_samples=1)
    assert calibration.add_sample(_raw12_sample()) is True
    assert calibration.is_ready is True

    # Already calibrated -> rejects extra samples until reset.
    assert calibration.add_sample(_raw12_sample()) is False

    calibration.reset()
    assert calibration.sample_count == 0
    assert not calibration.is_ready
    assert calibration.baseline is None

    for bad in (
        None,
        np.array([1.0, 2.0]),
        np.full(PersonalCalibration.FEATURE_DIM, np.nan),
        np.full(PersonalCalibration.FEATURE_DIM, np.inf),
    ):
        assert calibration.add_sample(bad) is False
    assert calibration.sample_count == 0


def test_personal_calibration_fit_requires_enough_samples() -> None:
    calibration = PersonalCalibration(target_samples=3)
    with pytest.raises(ValueError):
        calibration.fit(np.vstack([_raw12_sample(), _raw12_sample()]))

    baseline = calibration.fit(
        np.vstack([
            _raw12_sample(spatial_val=10.0),
            _raw12_sample(spatial_val=20.0),
            _raw12_sample(spatial_val=30.0),
            _raw12_sample(spatial_val=999.0),  # beyond target_samples=3, ignored
        ])
    )
    np.testing.assert_allclose(baseline[4:9], 20.0)


def test_representation_builder_produces_rep13() -> None:
    builder = RepresentationBuilder()
    assert builder.output_feature_count == 13
    assert len(RepresentationBuilder.OUTPUT_FEATURE_NAMES) == 13
    assert len(FeatureExtractor.FEATURE_NAMES) == 12

    baseline = _raw12_sample(angle_val=179.0, spatial_val=100.0, scale_val=50.0)
    current = _raw12_sample(angle_val=-179.0, spatial_val=150.0, scale_val=100.0)

    rep = builder.transform(current, baseline)
    assert rep.shape == (13,)
    # Wrapped delta from 179° to -179° is +2°
    np.testing.assert_allclose(rep[:4], 2.0, atol=1e-5)
    # Spatial delta: (150 - 100) / baseline_shoulder_width(50) = 1.0
    np.testing.assert_allclose(rep[4:9], 1.0, atol=1e-5)
    # Scale log-ratio: ln(100 / 50) = ln(2)
    np.testing.assert_allclose(rep[9:12], np.log(2.0), atol=1e-5)
    # head_drift_magnitude = hypot(1.0, 1.0) = sqrt(2)
    assert rep[12] == pytest.approx(np.hypot(1.0, 1.0), rel=1e-5)

    batch = builder.transform_batch(np.vstack([baseline, current]), baseline)
    assert batch.shape == (2, 13)
    np.testing.assert_allclose(batch[0], 0.0, atol=1e-5)
    np.testing.assert_allclose(batch[1], rep, atol=1e-5)
