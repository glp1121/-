from __future__ import annotations

import argparse
import os
import json
from pathlib import Path
from typing import Dict, Iterable

import numpy as np
import pandas as pd


REQUIRED_COLUMNS = ("timestamp", "elapsed_seconds", "sound_level_dba", "unit")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Analyze sound level CSV data.")
    parser.add_argument("--input", required=True, type=Path, help="輸入 CSV 路徑。")
    parser.add_argument("--plot", required=True, type=Path, help="輸出 PNG 圖表路徑。")
    parser.add_argument("--summary", required=True, type=Path, help="輸出 JSON 摘要路徑。")
    return parser.parse_args()


def load_sound_csv(input_path: Path) -> pd.DataFrame:
    return pd.read_csv(input_path)


def validate_sound_dataframe(data: pd.DataFrame, required_columns: Iterable[str] = REQUIRED_COLUMNS) -> None:
    missing = [column for column in required_columns if column not in data.columns]
    if missing:
        raise ValueError(f"CSV 缺少必要欄位：{', '.join(missing)}")

    required = list(required_columns)
    null_counts = data[required].isna().sum()
    null_columns = [column for column, count in null_counts.items() if count > 0]
    if null_columns:
        raise ValueError(f"必要欄位含有遺漏值：{', '.join(null_columns)}")

    if data.empty:
        raise ValueError("CSV 沒有任何資料列。")


def calculate_leq(levels: pd.Series) -> float:
    values = levels.astype(float).to_numpy()
    if values.size == 0:
        raise ValueError("無法用空資料計算 Leq。")
    return float(10 * np.log10(np.mean(10 ** (values / 10))))


def calculate_summary(data: pd.DataFrame) -> Dict[str, float]:
    levels = data["sound_level_dba"].astype(float)
    return {
        "sample_count": int(levels.count()),
        "min": float(levels.min()),
        "max": float(levels.max()),
        "median": float(levels.median()),
        "mean": float(levels.mean()),
        "std": float(levels.std(ddof=1)) if len(levels) > 1 else 0.0,
        "p25": float(levels.quantile(0.25)),
        "p75": float(levels.quantile(0.75)),
        "p90": float(levels.quantile(0.90)),
        "p95": float(levels.quantile(0.95)),
        "leq": calculate_leq(levels),
        "exceedance_count": int(data["exceeded_threshold"].sum()) if "exceeded_threshold" in data.columns else 0,
        "alert_count": int(data["alert_triggered"].sum()) if "alert_triggered" in data.columns else 0,
    }


def add_five_second_moving_average(data: pd.DataFrame) -> pd.DataFrame:
    result = data.copy()
    result = result.sort_values("elapsed_seconds")
    timedeltas = pd.to_timedelta(result["elapsed_seconds"], unit="s")
    rolling_source = pd.Series(result["sound_level_dba"].astype(float).to_numpy(), index=timedeltas)
    result["moving_average_5s"] = rolling_source.rolling("5s", min_periods=1).mean().to_numpy()
    return result


def save_plot(data: pd.DataFrame, plot_path: Path) -> None:
    plt = import_pyplot()
    plot_path.parent.mkdir(parents=True, exist_ok=True)
    plt.figure(figsize=(10, 5))
    plt.plot(data["elapsed_seconds"], data["sound_level_dba"], label="Raw dBA", linewidth=1.2)
    plt.plot(data["elapsed_seconds"], data["moving_average_5s"], label="5-second moving average", linewidth=2)
    plt.xlabel("Elapsed seconds")
    plt.ylabel("Sound level (dBA)")
    plt.title("A-weighted Sound Level")
    plt.grid(True, alpha=0.3)
    plt.legend()
    plt.tight_layout()
    plt.savefig(plot_path, dpi=150)
    plt.close()


def import_pyplot():
    """Import matplotlib lazily and avoid broken fontconfig helpers in sandboxed shells."""
    matplotlib_cache = Path(".matplotlib-cache").resolve()
    matplotlib_cache.mkdir(exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(matplotlib_cache))

    original_path = os.environ.get("PATH", "")
    blocked_dirs = {"/usr/local/bin", "/opt/homebrew/bin"}
    path_parts = [part for part in original_path.split(os.pathsep) if part not in blocked_dirs]
    os.environ["PATH"] = os.pathsep.join(path_parts)
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    finally:
        os.environ["PATH"] = original_path
    return plt


def save_summary(summary: Dict[str, float], summary_path: Path) -> None:
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def analyze_file(input_path: Path, plot_path: Path, summary_path: Path) -> Dict[str, float]:
    data = load_sound_csv(input_path)
    validate_sound_dataframe(data)
    data_with_average = add_five_second_moving_average(data)
    summary = calculate_summary(data_with_average)
    save_plot(data_with_average, plot_path)
    save_summary(summary, summary_path)
    return summary


def main() -> int:
    args = parse_args()
    try:
        summary = analyze_file(args.input, args.plot, args.summary)
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        print(f"分析失敗：{exc}")
        return 1

    print(f"分析完成：樣本數 {summary['sample_count']}，超過閾值 {summary['exceedance_count']} 次。")
    print(f"圖表：{args.plot}")
    print(f"摘要：{args.summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
