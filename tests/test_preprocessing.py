from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from src import preprocessing as prep


@pytest.fixture
def valid_df() -> pd.DataFrame:
    rows = []
    person_sessions = [
        ("person01", "session01"),
        ("person02", "session01"),
        ("person05", "session01"),
        ("person07", "session01"),
        ("person07", "session02"),
    ]
    sample_id = 0

    for person_id, session_id in person_sessions:
        for label in prep.EXPECTED_CLASSES:
            feature_values = {
                feature_name: float(sample_id + feature_index / 100.0 + 1.0)
                for feature_index, feature_name in enumerate(prep.RAW_FEATURE_COLUMNS)
            }
            rows.append(
                {
                    "image_path": f"data/raw/{label}/{person_id}_{session_id}/frame_{sample_id:04d}.jpg",
                    "session_id": session_id,
                    "person_id": person_id,
                    "label": label,
                    "frame_index": sample_id,
                    **feature_values,
                }
            )
            sample_id += 1

    return pd.DataFrame(rows)


def test_load_dataset_success(tmp_path: Path, valid_df: pd.DataFrame) -> None:
    csv_path = tmp_path / "features.csv"
    valid_df.to_csv(csv_path, index=False)

    loaded_df = prep.load_dataset(csv_path)
    assert len(loaded_df) == len(valid_df)
    assert list(loaded_df.columns) == list(valid_df.columns)


def test_load_dataset_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        prep.load_dataset(tmp_path / "missing.csv")


def test_load_dataset_empty_csv_raises(tmp_path: Path) -> None:
    empty_df = pd.DataFrame(
        columns=[*prep.METADATA_COLUMNS, *prep.RAW_FEATURE_COLUMNS]
    )
    csv_path = tmp_path / "empty_features.csv"
    empty_df.to_csv(csv_path, index=False)

    with pytest.raises(ValueError):
        prep.load_dataset(csv_path)


def test_validate_schema_success_and_12_raw_features(valid_df: pd.DataFrame) -> None:
    assert prep.RAW_FEATURE_COUNT == 12
    prep.validate_schema(valid_df)


def test_validate_schema_missing_or_unexpected_column_raises(valid_df: pd.DataFrame) -> None:
    with pytest.raises(ValueError):
        prep.validate_schema(valid_df.drop(columns=["person_id"]))

    renamed = valid_df.rename(columns={prep.RAW_FEATURE_COLUMNS[0]: "unknown_feature"})
    with pytest.raises(ValueError):
        prep.validate_schema(renamed)


def test_validate_schema_invalid_label_raises(valid_df: pd.DataFrame) -> None:
    broken_df = valid_df.copy()
    broken_df.loc[broken_df.index[0], "label"] = "wrong_posture"

    with pytest.raises(ValueError):
        prep.validate_schema(broken_df)


def test_validate_schema_non_numeric_feature_raises(valid_df: pd.DataFrame) -> None:
    broken_df = valid_df.copy()
    feature_name = prep.RAW_FEATURE_COLUMNS[0]
    broken_df[feature_name] = broken_df[feature_name].astype(str)

    with pytest.raises(TypeError):
        prep.validate_schema(broken_df)


def test_validate_integrity_success(valid_df: pd.DataFrame) -> None:
    prep.validate_integrity(valid_df)


@pytest.mark.parametrize("bad_value", [np.nan, np.inf, -np.inf])
def test_validate_integrity_non_finite_raises(
    valid_df: pd.DataFrame, bad_value: float
) -> None:
    broken_df = valid_df.copy()
    broken_df.loc[broken_df.index[0], prep.RAW_FEATURE_COLUMNS[0]] = bad_value

    with pytest.raises(ValueError):
        prep.validate_integrity(broken_df)


def test_validate_integrity_invalid_frame_index_and_duplicates_raise(
    valid_df: pd.DataFrame,
) -> None:
    bad_frame_df = valid_df.copy()
    bad_frame_df.loc[bad_frame_df.index[0], "frame_index"] = -1
    with pytest.raises(ValueError):
        prep.validate_integrity(bad_frame_df)

    dup_row_df = pd.concat([valid_df, valid_df.iloc[[0]].copy()], ignore_index=True)
    with pytest.raises(ValueError):
        prep.validate_integrity(dup_row_df)

    dup_path_df = valid_df.copy()
    dup_path_df.loc[dup_path_df.index[1], "image_path"] = dup_path_df.loc[
        dup_path_df.index[0], "image_path"
    ]
    with pytest.raises(ValueError):
        prep.validate_integrity(dup_path_df)


def test_add_recording_id_does_not_mutate_input(valid_df: pd.DataFrame) -> None:
    original_df = valid_df.copy(deep=True)
    result = prep.add_recording_id(valid_df)

    pd.testing.assert_frame_equal(valid_df, original_df)
    assert "recording_id" not in valid_df.columns
    assert result.loc[0, "recording_id"] == f"{result.loc[0, 'person_id']}__{result.loc[0, 'session_id']}"


def test_filter_protocol_invalid(valid_df: pd.DataFrame) -> None:
    assert len(prep.filter_protocol_invalid(valid_df, excluded_persons=None)) == len(valid_df)
    assert len(prep.filter_protocol_invalid(valid_df, excluded_persons=())) == len(valid_df)

    filtered = prep.filter_protocol_invalid(valid_df, excluded_persons=("person02",))
    assert "person02" not in set(filtered["person_id"])
    assert "person05" in set(filtered["person_id"])

    with pytest.raises(ValueError):
        prep.filter_protocol_invalid(
            valid_df,
            excluded_persons=("person01", "person02", "person05", "person07"),
        )


def test_prepare_raw_dataset_end_to_end(tmp_path: Path, valid_df: pd.DataFrame) -> None:
    csv_path = tmp_path / "features.csv"
    valid_df.to_csv(csv_path, index=False)

    prepared = prep.prepare_raw_dataset(csv_path=csv_path, excluded_persons=())

    assert isinstance(prepared, prep.PreparedRawDataset)
    assert prepared.X_raw.shape == (len(valid_df), prep.RAW_FEATURE_COUNT)
    assert list(prepared.X_raw.columns) == list(prep.RAW_FEATURE_COLUMNS)
    assert prepared.y.tolist() == valid_df["label"].map(prep.LABEL_TO_ID).astype(int).tolist()
    assert prepared.groups.tolist() == valid_df["person_id"].astype(str).tolist()
    assert list(prepared.metadata.columns) == [
        "image_path",
        "session_id",
        "person_id",
        "recording_id",
        "label",
        "frame_index",
    ]
