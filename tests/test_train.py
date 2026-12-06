from pathlib import Path

import pandas as pd

from src import evaluate, train
from src.preprocessing import (
    EXPECTED_CLASSES,
    LABEL_TO_ID,
    RAW_FEATURE_COLUMNS,
    PreparedRawDataset,
)


def _fake_prepared_raw_dataset(cal_samples: int = 3) -> PreparedRawDataset:
    rows = []
    persons = ["person01", "person02", "person03", "person04", "person05"]
    frame_idx = 0

    for person_index, person_id in enumerate(persons):
        # Provide enough `correct` frames for calibration + scored frames
        for _ in range(cal_samples + 1):
            values = {
                feature: float(person_index + 50.0 + feature_index / 100.0)
                for feature_index, feature in enumerate(RAW_FEATURE_COLUMNS)
            }
            rows.append(
                {
                    "image_path": f"data/raw/correct/{person_id}_session01/frame_{frame_idx:04d}.jpg",
                    "session_id": "session01",
                    "person_id": person_id,
                    "recording_id": f"{person_id}__session01",
                    "label": "correct",
                    "frame_index": frame_idx,
                    **values,
                }
            )
            frame_idx += 1

        for label_index, label in enumerate(EXPECTED_CLASSES[1:], start=1):
            values = {
                feature: float(person_index + 50.0 + label_index * 2.0 + feature_index / 100.0)
                for feature_index, feature in enumerate(RAW_FEATURE_COLUMNS)
            }
            rows.append(
                {
                    "image_path": f"data/raw/{label}/{person_id}_session01/frame_{frame_idx:04d}.jpg",
                    "session_id": "session01",
                    "person_id": person_id,
                    "recording_id": f"{person_id}__session01",
                    "label": label,
                    "frame_index": frame_idx,
                    **values,
                }
            )
            frame_idx += 1

    df = pd.DataFrame(rows)
    X_raw = df[list(RAW_FEATURE_COLUMNS)].copy()
    y = df["label"].map(LABEL_TO_ID).astype(int)
    groups = df["person_id"].astype(str)
    metadata = df[
        ["image_path", "session_id", "person_id", "recording_id", "label", "frame_index"]
    ].copy()

    return PreparedRawDataset(
        df=df,
        X_raw=X_raw,
        y=y,
        groups=groups,
        metadata=metadata,
        raw_feature_columns=list(RAW_FEATURE_COLUMNS),
    )


def test_build_model_uses_v03_svm_rbf_pipeline() -> None:
    pipeline = train.build_model()
    assert "scale" in pipeline.named_steps
    assert "model" in pipeline.named_steps

    svc_params = pipeline.named_steps["model"].get_params()
    for name, value in train.SVM_PARAMS.items():
        assert svc_params[name] == value
    assert svc_params["kernel"] == "rbf"
    assert svc_params["random_state"] == train.RANDOM_STATE


def test_create_or_load_person_split_has_no_leakage(tmp_path: Path) -> None:
    prepared = _fake_prepared_raw_dataset(cal_samples=3)
    split = train.create_or_load_person_split(
        prepared=prepared,
        dataset_sha256="fake-sha",
        split_manifest_path=tmp_path / "split_manifest.json",
    )

    train_persons = set(split.manifest["train_persons"])
    test_persons = set(split.manifest["test_persons"])
    train_recordings = set(split.manifest["train_recording_ids"])
    test_recordings = set(split.manifest["test_recording_ids"])

    assert train_persons
    assert test_persons
    assert train_persons.isdisjoint(test_persons)
    assert train_recordings.isdisjoint(test_recordings)
    assert len(split.train_indices) + len(split.test_indices) == len(prepared.X_raw)


def test_build_rep13_split_and_contract_validation(tmp_path: Path) -> None:
    prepared = _fake_prepared_raw_dataset(cal_samples=3)
    split = train.create_or_load_person_split(
        prepared=prepared,
        dataset_sha256="fake-sha",
        split_manifest_path=tmp_path / "split_manifest.json",
    )
    raw_split = train.slice_raw_split(prepared, split)
    rep_split = train.build_rep13_split(raw_split, calibration_samples=3)

    assert rep_split.X_rep.shape[1] == 13
    assert list(rep_split.X_rep.columns) == train.REP_FEATURE_COLUMNS
    assert (rep_split.calibration_audit["removed_samples"] == 3).all()

    model = train.build_model()
    model.fit(rep_split.X_rep, rep_split.y_rep)
    metadata = train.build_training_metadata(
        prepared=prepared,
        raw_split=raw_split,
        rep_split=rep_split,
        split_manifest=split.manifest,
        dataset_sha256="fake-sha",
    )

    validated = evaluate.validate_training_contract(
        model=model,
        raw_feature_columns=list(RAW_FEATURE_COLUMNS),
        training_metadata=metadata,
    )
    assert validated == train.REP_FEATURE_COLUMNS


def test_canonical_calibration_audit_columns() -> None:
    audit = pd.DataFrame(
        [
            {
                "recording_id": "person01__session01",
                "person_id": "person01",
                "total_samples": 100,
                "correct_samples": 40,
                "calibration_samples": 30,
                "remaining_correct": 10,
                "remaining_total": 70,
                "baseline_created": True,
                "order_source": "frame_index",
                "skip_reason": "",
            }
        ]
    )

    canonical = train._canonical_calibration_audit(audit)
    assert canonical.loc[0, "removed_samples"] == 30
    assert canonical.loc[0, "remaining_samples"] == 70
    assert list(canonical.columns) == [
        "recording_id",
        "person_id",
        "total_samples",
        "correct_samples",
        "calibration_samples",
        "removed_samples",
        "remaining_samples",
        "remaining_correct",
        "baseline_created",
        "order_source",
        "skip_reason",
    ]
