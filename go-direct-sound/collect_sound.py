from __future__ import annotations

import argparse
import logging
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from sound_sensor import (
    ChannelNotFoundError,
    CONNECTION_MODES,
    GoDirectSoundSensor,
    NoSensorDataError,
    SensorError,
)


DEFAULT_DURATION_SECONDS = 60.0
DEFAULT_INTERVAL_SECONDS = 1.0
DEFAULT_THRESHOLD_DBA = 85.0
DEFAULT_COOLDOWN_SECONDS = 10.0
NOTIFY_MODES = ("terminal", "macos", "none")

LOGGER = logging.getLogger(__name__)


@dataclass
class CollectionResult:
    records: List[Dict[str, object]]
    exceedance_count: int
    alert_count: int


def configure_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s: %(message)s")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect A-weighted sound level data from GDX-SND.")
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_SECONDS, help="收集時間，單位秒。")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SECONDS, help="取樣間隔，單位秒。")
    parser.add_argument("--output", type=Path, default=Path("data/session.csv"), help="輸出 CSV 路徑。")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD_DBA, help="警示閾值，單位 dBA。")
    parser.add_argument("--cooldown", type=float, default=DEFAULT_COOLDOWN_SECONDS, help="警示冷卻時間，單位秒。")
    parser.add_argument("--notify", choices=NOTIFY_MODES, default="terminal", help="警示模式：terminal、macos 或 none。")
    parser.add_argument("--connection", choices=CONNECTION_MODES, default="ble", help="連線方式：ble 或 usb。預設 ble。")
    parser.add_argument("--verbose", action="store_true", help="顯示較詳細的除錯訊息。")
    return parser.parse_args()


def validate_collection_options(duration: float, interval: float, threshold: float, cooldown: float) -> None:
    if duration <= 0:
        raise ValueError("--duration 必須大於 0。")
    if interval <= 0:
        raise ValueError("--interval 必須大於 0。")
    if threshold <= 0:
        raise ValueError("--threshold 必須大於 0。")
    if cooldown < 0:
        raise ValueError("--cooldown 不能小於 0。")


def make_record(
    started_at: float,
    value: float,
    unit: str,
    threshold: float,
    alert_triggered: bool,
) -> Dict[str, object]:
    elapsed = time.monotonic() - started_at
    exceeded = value >= threshold
    return {
        "timestamp": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "elapsed_seconds": round(elapsed, 3),
        "sound_level_dba": round(value, 3),
        "unit": unit,
        "threshold_dba": threshold,
        "exceeded_threshold": exceeded,
        "alert_triggered": alert_triggered,
    }


def save_records_csv(records: List[Dict[str, object]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    columns = [
        "timestamp",
        "elapsed_seconds",
        "sound_level_dba",
        "unit",
        "threshold_dba",
        "exceeded_threshold",
        "alert_triggered",
    ]
    pd.DataFrame(records, columns=columns).to_csv(output_path, index=False, encoding="utf-8")


def should_alert(value: float, threshold: float, now: float, last_alert_at: Optional[float], cooldown: float) -> bool:
    if value < threshold:
        return False
    if last_alert_at is None:
        return True
    return now - last_alert_at >= cooldown


def send_alert_notification(value: float, unit: str, threshold: float, notify_mode: str) -> None:
    message = f"超過閾值：{value:.2f} {unit} >= {threshold:.2f} dBA"
    if notify_mode == "none":
        LOGGER.warning("%s", message)
        return
    if notify_mode == "terminal":
        LOGGER.warning("\a%s", message)
        return
    if notify_mode == "macos":
        LOGGER.warning("\a%s", message)
        script = f'display notification "{message}" with title "Sound Level Alert"'
        try:
            subprocess.run(["osascript", "-e", script], check=False, timeout=2)
        except (OSError, subprocess.TimeoutExpired) as exc:
            LOGGER.warning("macOS 通知送出失敗：%s", exc)


def collect_readings(
    sensor: GoDirectSoundSensor,
    duration: float,
    interval: float,
    output_path: Path,
    threshold: float,
    cooldown: float,
    notify_mode: str,
) -> CollectionResult:
    records: List[Dict[str, object]] = []
    last_alert_at: Optional[float] = None
    alert_count = 0

    channel = sensor.select_a_weighted_channel()
    LOGGER.info("使用通道 %s - %s (%s)", channel.number, channel.name, channel.unit)
    sensor.start(interval_seconds=interval)

    started_at = time.monotonic()
    deadline = started_at + duration
    try:
        while time.monotonic() < deadline:
            value = sensor.read_value()
            now = time.monotonic()
            alert = should_alert(value, threshold, now, last_alert_at, cooldown)
            if alert:
                last_alert_at = now
                alert_count += 1
                send_alert_notification(value, channel.unit, threshold, notify_mode)
            else:
                LOGGER.info("即時讀值：%.2f %s", value, channel.unit)
            records.append(make_record(started_at, value, channel.unit, threshold, alert))
    except KeyboardInterrupt:
        LOGGER.warning("使用者中斷，會保存已成功取得的 %s 筆資料。", len(records))
    except NoSensorDataError as exc:
        LOGGER.error("%s", exc)
        if not records:
            raise
    finally:
        save_records_csv(records, output_path)
        LOGGER.info("CSV 已儲存：%s", output_path)

    exceedance_count = sum(1 for record in records if bool(record["exceeded_threshold"]))
    return CollectionResult(records=records, exceedance_count=exceedance_count, alert_count=alert_count)


def main() -> int:
    args = parse_args()
    configure_logging(args.verbose)

    try:
        validate_collection_options(args.duration, args.interval, args.threshold, args.cooldown)
    except ValueError as exc:
        LOGGER.error("%s", exc)
        return 2

    sensor = GoDirectSoundSensor(connection=args.connection)
    try:
        details = sensor.connect()
        LOGGER.info("已透過 %s 連接：%s，序號：%s", args.connection.upper(), details.name, details.serial_number)
        result = collect_readings(
            sensor=sensor,
            duration=args.duration,
            interval=args.interval,
            output_path=args.output,
            threshold=args.threshold,
            cooldown=args.cooldown,
            notify_mode=args.notify,
        )
        LOGGER.info("完成：共 %s 筆，超過閾值 %s 次，觸發警示 %s 次。", len(result.records), result.exceedance_count, result.alert_count)
        return 0
    except ChannelNotFoundError as exc:
        LOGGER.error("%s 請先執行 inspect_sensor.py 確認實際通道名稱。", exc)
        return 1
    except SensorError as exc:
        LOGGER.error("%s", exc)
        return 1
    finally:
        sensor.close()


if __name__ == "__main__":
    raise SystemExit(main())
