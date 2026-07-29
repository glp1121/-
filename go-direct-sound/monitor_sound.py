from __future__ import annotations

import argparse
import curses
import logging
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional

from collect_sound import (
    DEFAULT_COOLDOWN_SECONDS,
    DEFAULT_DURATION_SECONDS,
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_THRESHOLD_DBA,
    NOTIFY_MODES,
    make_record,
    save_records_csv,
    should_alert,
    validate_collection_options,
)
from sound_sensor import (
    CONNECTION_MODES,
    ChannelNotFoundError,
    GoDirectSoundSensor,
    NoSensorDataError,
    SensorError,
)


LOGGER = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Show a live terminal dashboard for GDX-SND sound levels.")
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_SECONDS, help="監測時間，單位秒。")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SECONDS, help="取樣間隔，單位秒。")
    parser.add_argument("--output", type=Path, default=Path("data/session.csv"), help="輸出 CSV 路徑。")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD_DBA, help="警戒閾值，單位 dBA。")
    parser.add_argument("--cooldown", type=float, default=DEFAULT_COOLDOWN_SECONDS, help="警示冷卻時間，單位秒。")
    parser.add_argument("--notify", choices=NOTIFY_MODES, default="terminal", help="警示模式：terminal、macos 或 none。")
    parser.add_argument("--connection", choices=CONNECTION_MODES, default="ble", help="連線方式：ble 或 usb。預設 ble。")
    return parser.parse_args()


def status_label(value: Optional[float], threshold: float) -> str:
    if value is None:
        return "WAITING"
    if value >= threshold:
        return "ALERT"
    return "OK"


def cooldown_remaining(now: float, last_alert_at: Optional[float], cooldown: float) -> float:
    if last_alert_at is None:
        return 0.0
    return max(0.0, cooldown - (now - last_alert_at))


def format_seconds(seconds: float) -> str:
    rounded = max(0, int(round(seconds)))
    minutes, remaining_seconds = divmod(rounded, 60)
    return f"{minutes:02d}:{remaining_seconds:02d}"


def color_pair_for_status(status: str) -> int:
    if status == "ALERT":
        return curses.color_pair(1)
    if status == "OK":
        return curses.color_pair(2)
    return curses.color_pair(3)


def trigger_dashboard_alert(value: float, unit: str, threshold: float, notify_mode: str) -> None:
    if notify_mode == "none":
        return
    curses.beep()
    if notify_mode == "macos":
        message = f"超過閾值：{value:.2f} {unit} >= {threshold:.2f} dBA"
        safe_message = message.replace('"', "'")
        script = f'display notification "{safe_message}" with title "Sound Level Alert"'
        try:
            subprocess.run(["osascript", "-e", script], check=False, timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass


def setup_curses() -> None:
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    curses.use_default_colors()
    if curses.has_colors():
        curses.start_color()
        curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_RED)
        curses.init_pair(2, curses.COLOR_BLACK, curses.COLOR_GREEN)
        curses.init_pair(3, curses.COLOR_BLACK, curses.COLOR_YELLOW)


def add_line(stdscr: curses.window, row: int, col: int, text: str, attr: int = 0) -> None:
    height, width = stdscr.getmaxyx()
    if row >= height:
        return
    clipped = text[: max(0, width - col - 1)]
    stdscr.addstr(row, col, clipped, attr)


def draw_dashboard(
    stdscr: curses.window,
    *,
    device_name: str,
    channel_name: str,
    connection: str,
    current_value: Optional[float],
    unit: str,
    threshold: float,
    elapsed: float,
    remaining: float,
    sample_count: int,
    exceedance_count: int,
    alert_count: int,
    cooldown_left: float,
    output_path: Path,
    message: str,
) -> None:
    status = status_label(current_value, threshold)
    stdscr.erase()
    add_line(stdscr, 0, 2, "Go Direct Sound Monitor", curses.A_BOLD)
    add_line(stdscr, 1, 2, f"Device: {device_name}")
    add_line(stdscr, 2, 2, f"Channel: {channel_name} | Connection: {connection.upper()}")

    value_text = "--.--" if current_value is None else f"{current_value:6.2f}"
    add_line(stdscr, 4, 2, f"{value_text} {unit}", curses.A_BOLD)
    add_line(stdscr, 5, 2, f"Status: {status}", color_pair_for_status(status) | curses.A_BOLD)

    add_line(stdscr, 7, 2, f"Threshold: {threshold:.2f} dBA")
    add_line(stdscr, 8, 2, f"Elapsed: {format_seconds(elapsed)} | Remaining: {format_seconds(remaining)}")
    add_line(stdscr, 9, 2, f"Samples: {sample_count}")
    add_line(stdscr, 10, 2, f"Exceeded threshold: {exceedance_count}")
    add_line(stdscr, 11, 2, f"Alerts triggered: {alert_count}")
    add_line(stdscr, 12, 2, f"Cooldown left: {cooldown_left:0.1f}s")
    add_line(stdscr, 14, 2, f"CSV output: {output_path}")
    add_line(stdscr, 16, 2, message)
    add_line(stdscr, 18, 2, "Press q to stop and save.", curses.A_DIM)
    stdscr.refresh()


def run_dashboard(
    stdscr: curses.window,
    *,
    sensor: GoDirectSoundSensor,
    device_name: str,
    duration: float,
    interval: float,
    output_path: Path,
    threshold: float,
    cooldown: float,
    notify_mode: str,
) -> Dict[str, int]:
    setup_curses()
    stdscr.nodelay(True)
    stdscr.timeout(100)

    records: List[Dict[str, object]] = []
    last_alert_at: Optional[float] = None
    alert_count = 0
    current_value: Optional[float] = None
    message = "Starting sensor..."

    channel = sensor.select_a_weighted_channel()
    sensor.start(interval_seconds=interval)
    started_at = time.monotonic()
    deadline = started_at + duration

    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                message = "Finished duration. Saving CSV..."
                break

            key = stdscr.getch()
            if key in (ord("q"), ord("Q")):
                message = "Stopped by user. Saving CSV..."
                break

            try:
                value = sensor.read_value()
                current_value = value
                alert = should_alert(value, threshold, now, last_alert_at, cooldown)
                if alert:
                    last_alert_at = now
                    alert_count += 1
                    trigger_dashboard_alert(value, channel.unit, threshold, notify_mode)
                    message = "Threshold exceeded."
                else:
                    message = "Reading..."
                records.append(make_record(started_at, value, channel.unit, threshold, alert))
            except NoSensorDataError as exc:
                message = str(exc)

            elapsed = time.monotonic() - started_at
            exceedance_count = sum(1 for record in records if bool(record["exceeded_threshold"]))
            draw_dashboard(
                stdscr,
                device_name=device_name,
                channel_name=channel.name,
                connection=sensor.connection,
                current_value=current_value,
                unit=channel.unit,
                threshold=threshold,
                elapsed=elapsed,
                remaining=deadline - time.monotonic(),
                sample_count=len(records),
                exceedance_count=exceedance_count,
                alert_count=alert_count,
                cooldown_left=cooldown_remaining(time.monotonic(), last_alert_at, cooldown),
                output_path=output_path,
                message=message,
            )
    finally:
        save_records_csv(records, output_path)

    return {
        "sample_count": len(records),
        "exceedance_count": sum(1 for record in records if bool(record["exceeded_threshold"])),
        "alert_count": alert_count,
    }


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    try:
        validate_collection_options(args.duration, args.interval, args.threshold, args.cooldown)
    except ValueError as exc:
        print(f"參數錯誤：{exc}")
        return 2

    sensor = GoDirectSoundSensor(connection=args.connection)
    try:
        details = sensor.connect()
        summary = curses.wrapper(
            run_dashboard,
            sensor=sensor,
            device_name=details.name,
            duration=args.duration,
            interval=args.interval,
            output_path=args.output,
            threshold=args.threshold,
            cooldown=args.cooldown,
            notify_mode=args.notify,
        )
        print(
            f"完成：共 {summary['sample_count']} 筆，"
            f"超過閾值 {summary['exceedance_count']} 次，"
            f"觸發警示 {summary['alert_count']} 次。"
        )
        print(f"CSV 已儲存：{args.output}")
        return 0
    except KeyboardInterrupt:
        print("使用者中斷，正在關閉感測器。")
        return 130
    except ChannelNotFoundError as exc:
        print(f"{exc} 請先執行 inspect_sensor.py 確認實際通道名稱。")
        return 1
    except SensorError as exc:
        print(str(exc))
        return 1
    finally:
        sensor.close()


if __name__ == "__main__":
    raise SystemExit(main())
