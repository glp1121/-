from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from analyze_sound import (
    add_five_second_moving_average,
    analyze_file,
    calculate_leq,
    calculate_summary,
    validate_sound_dataframe,
)


def sample_data() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "timestamp": [
                "2026-07-29T10:00:00+08:00",
                "2026-07-29T10:00:01+08:00",
                "2026-07-29T10:00:02+08:00",
                "2026-07-29T10:00:03+08:00",
            ],
            "elapsed_seconds": [0.0, 1.0, 2.0, 3.0],
            "sound_level_dba": [60.0, 70.0, 80.0, 90.0],
            "unit": ["dBA", "dBA", "dBA", "dBA"],
            "threshold_dba": [85.0, 85.0, 85.0, 85.0],
            "exceeded_threshold": [False, False, False, True],
            "alert_triggered": [False, False, False, True],
        }
    )


def test_calculate_leq_uses_energy_average() -> None:
    levels = pd.Series([60.0, 70.0])
    expected = 10 * np.log10(np.mean(10 ** (levels / 10)))
    assert calculate_leq(levels) == pytest.approx(expected)
    assert calculate_leq(levels) != pytest.approx(levels.mean())


def test_validate_sound_dataframe_rejects_missing_columns() -> None:
    data = sample_data().drop(columns=["unit"])
    with pytest.raises(ValueError, match="缺少必要欄位"):
        validate_sound_dataframe(data)


def test_validate_sound_dataframe_rejects_missing_values() -> None:
    data = sample_data()
    data.loc[0, "sound_level_dba"] = np.nan
    with pytest.raises(ValueError, match="遺漏值"):
        validate_sound_dataframe(data)


def test_calculate_summary_includes_threshold_counts() -> None:
    summary = calculate_summary(sample_data())
    assert summary["sample_count"] == 4
    assert summary["min"] == 60.0
    assert summary["max"] == 90.0
    assert summary["exceedance_count"] == 1
    assert summary["alert_count"] == 1
    assert "leq" in summary


def test_add_five_second_moving_average_adds_column() -> None:
    result = add_five_second_moving_average(sample_data())
    assert "moving_average_5s" in result.columns
    assert result.loc[0, "moving_average_5s"] == 60.0
    assert result.loc[3, "moving_average_5s"] == pytest.approx(75.0)


def test_analyze_file_writes_plot_and_summary(tmp_path: Path) -> None:
    csv_path = tmp_path / "input.csv"
    plot_path = tmp_path / "plot.png"
    summary_path = tmp_path / "summary.json"
    sample_data().to_csv(csv_path, index=False, encoding="utf-8")

    summary = analyze_file(csv_path, plot_path, summary_path)

    assert plot_path.exists()
    assert plot_path.stat().st_size > 0
    assert summary_path.exists()
    saved = json.loads(summary_path.read_text(encoding="utf-8"))
    assert saved["sample_count"] == summary["sample_count"]
