from __future__ import annotations

import argparse
import json
import logging
import math
import random
import subprocess
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from collect_sound import (
    DEFAULT_DURATION_SECONDS,
    DEFAULT_INTERVAL_SECONDS,
    DEFAULT_THRESHOLD_DBA,
    NOTIFY_MODES,
    make_record,
    save_records_csv,
    send_alert_notification,
    should_alert,
    validate_collection_options,
)
from sound_sensor import (
    CONNECTION_MODES,
    ChannelNotFoundError,
    DeviceDetails,
    GoDirectSoundSensor,
    NoSensorDataError,
    SensorChannel,
    SensorError,
)


LOGGER = logging.getLogger(__name__)
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_WEB_COOLDOWN_SECONDS = 5.0
MAC_ALERT_SOUND = Path("/System/Library/Sounds/Sosumi.aiff")


@dataclass
class WebMonitorState:
    duration: float
    interval: float
    threshold: float
    cooldown: float
    output_path: Path
    connection: str
    device_name: str = "Ready"
    channel_name: str = "Sound level A-weighted"
    unit: str = "dB"
    started_at: Optional[float] = None
    latest_value: Optional[float] = None
    latest_message: str = "Set sampling parameters and press Start."
    running: bool = False
    finished: bool = False
    error: Optional[str] = None
    last_alert_at: Optional[float] = None
    alert_count: int = 0
    records: List[Dict[str, object]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reset_for_run(
        self,
        *,
        duration: float,
        interval: float,
        threshold: float,
        output_path: Path,
        connection: str,
    ) -> None:
        with self.lock:
            self.duration = duration
            self.interval = interval
            self.threshold = threshold
            self.output_path = output_path
            self.connection = connection
            self.device_name = "Connecting..."
            self.channel_name = "Sound level A-weighted"
            self.unit = "dB"
            self.started_at = None
            self.latest_value = None
            self.latest_message = "Connecting to sensor..."
            self.running = False
            self.finished = False
            self.error = None
            self.last_alert_at = None
            self.alert_count = 0
            self.records = []

    def mark_started(self, device_name: str, channel_name: str, unit: str) -> None:
        with self.lock:
            self.device_name = device_name
            self.channel_name = channel_name
            self.unit = unit
            self.started_at = time.monotonic()
            self.running = True
            self.finished = False
            self.error = None
            self.latest_message = "Reading..."

    def add_reading(self, value: float, alert_triggered: bool) -> None:
        with self.lock:
            if self.started_at is None:
                self.started_at = time.monotonic()
            self.latest_value = value
            self.latest_message = "Threshold exceeded." if value >= self.threshold else "Reading..."
            self.records.append(make_record(self.started_at, value, self.unit, self.threshold, alert_triggered))

    def mark_error(self, message: str) -> None:
        with self.lock:
            self.error = message
            self.latest_message = message

    def mark_finished(self, message: str = "Finished.") -> None:
        with self.lock:
            self.running = False
            self.finished = True
            if self.error:
                self.latest_message = self.error
            else:
                self.latest_message = message

    def set_alert_time(self, alert_time: float) -> None:
        with self.lock:
            self.last_alert_at = alert_time
            self.alert_count += 1

    def snapshot(self) -> Dict[str, object]:
        with self.lock:
            now = time.monotonic()
            elapsed = 0.0 if self.started_at is None else now - self.started_at
            remaining = max(0.0, self.duration - elapsed)
            cooldown_left = 0.0
            if self.last_alert_at is not None:
                cooldown_left = max(0.0, self.cooldown - (now - self.last_alert_at))
            exceedance_count = sum(1 for record in self.records if bool(record["exceeded_threshold"]))
            if self.started_at is None and not self.running and not self.finished and not self.error:
                status = "IDLE"
            else:
                status = current_status(self.latest_value, self.threshold, self.error, self.finished)
                if status == "OK" and cooldown_left > 0:
                    status = "COOLDOWN"
            recent = self.records[-90:]
            return {
                "device_name": self.device_name,
                "channel_name": self.channel_name,
                "connection": self.connection,
                "unit": self.unit,
                "threshold": self.threshold,
                "duration": self.duration,
                "interval": self.interval,
                "sample_rate": round(1 / self.interval, 3),
                "elapsed": round(elapsed, 3),
                "remaining": round(remaining, 3),
                "cooldown_left": round(cooldown_left, 3),
                "latest_value": self.latest_value,
                "status": status,
                "message": self.latest_message,
                "running": self.running,
                "finished": self.finished,
                "error": self.error,
                "sample_count": len(self.records),
                "exceedance_count": exceedance_count,
                "alert_count": self.alert_count,
                "output_path": str(self.output_path),
                "history": [
                    {
                        "elapsed_seconds": record["elapsed_seconds"],
                        "sound_level_dba": record["sound_level_dba"],
                        "exceeded_threshold": record["exceeded_threshold"],
                    }
                    for record in recent
                ],
            }


class SimulatedSoundSensor:
    connection = "simulate"

    def __init__(self, threshold: float) -> None:
        self.threshold = threshold
        self.started_at = time.monotonic()
        self.channel = SensorChannel(2, "Sound level A-weighted", "dB")

    def connect(self) -> DeviceDetails:
        return DeviceDetails("Simulated GDX-SND", "SIMULATED", [self.channel])

    def select_a_weighted_channel(self) -> SensorChannel:
        return self.channel

    def start(self, interval_seconds: float) -> None:
        self.started_at = time.monotonic()

    def read_value(self) -> float:
        elapsed = time.monotonic() - self.started_at
        base = 63 + 6 * math.sin(elapsed / 4)
        burst = 24 if int(elapsed) % 19 in (11, 12, 13) else 0
        return round(base + burst + random.uniform(-2.0, 2.0), 2)

    def close(self) -> None:
        return


def current_status(
    value: Optional[float],
    threshold: float,
    error: Optional[str] = None,
    finished: bool = False,
) -> str:
    if error:
        return "ERROR"
    if finished:
        return "DONE"
    if value is None:
        return "WAITING"
    if value >= threshold:
        return "ALERT"
    return "OK"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Open a local web dashboard for GDX-SND sound monitoring.")
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_SECONDS, help="監測時間，單位秒。")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_SECONDS, help="取樣間隔，單位秒。")
    parser.add_argument("--output", type=Path, default=Path("data/session.csv"), help="輸出 CSV 路徑。")
    parser.add_argument("--threshold", type=float, default=DEFAULT_THRESHOLD_DBA, help="警戒閾值，單位 dBA。")
    parser.add_argument("--cooldown", type=float, default=DEFAULT_WEB_COOLDOWN_SECONDS, help="警示冷卻時間，單位秒。")
    parser.add_argument("--notify", choices=NOTIFY_MODES, default="none", help="額外系統警示模式：terminal、macos 或 none。網頁會自行播放警示音。")
    parser.add_argument("--connection", choices=CONNECTION_MODES, default="ble", help="連線方式：ble 或 usb。預設 ble。")
    parser.add_argument("--host", default=DEFAULT_HOST, help="本機網頁伺服器 host。")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="本機網頁伺服器 port。")
    parser.add_argument("--open", action="store_true", help="啟動後自動用預設瀏覽器開啟網頁。")
    parser.add_argument("--simulate", action="store_true", help="不連接實體感測器，使用模擬資料預覽介面。")
    return parser.parse_args()


def output_path_from_filename(filename: object, default_output_path: Path) -> Path:
    raw_name = str(filename or "").strip()
    if not raw_name:
        return default_output_path
    path = Path(raw_name)
    if path.is_absolute() or path.name != raw_name or raw_name in {".", ".."}:
        raise ValueError("檔案名稱不能包含資料夾路徑。")
    if path.suffix.lower() != ".csv":
        path = path.with_suffix(".csv")
    return default_output_path.parent / path.name


def parse_start_payload(
    payload: Dict[str, object],
    default_output_path: Path,
    default_cooldown: float = DEFAULT_WEB_COOLDOWN_SECONDS,
) -> Dict[str, object]:
    try:
        sample_rate = float(payload.get("sample_rate", 1.0))
        duration = float(payload.get("duration", DEFAULT_DURATION_SECONDS))
        threshold = float(payload.get("threshold", DEFAULT_THRESHOLD_DBA))
    except (TypeError, ValueError) as exc:
        raise ValueError("採樣率、總時間與分貝閾值都必須是數字。") from exc

    if sample_rate <= 0:
        raise ValueError("採樣率必須大於 0。")
    interval = 1 / sample_rate
    validate_collection_options(duration, interval, threshold, default_cooldown)
    output_path = output_path_from_filename(payload.get("filename"), default_output_path)
    return {
        "sample_rate": sample_rate,
        "duration": duration,
        "interval": interval,
        "threshold": threshold,
        "output_path": output_path,
    }


def create_sensor(connection: str, threshold: float, simulate: bool) -> object:
    if simulate:
        return SimulatedSoundSensor(threshold)
    return GoDirectSoundSensor(connection=connection)


def play_server_alarm(duration_seconds: float = 3.0) -> None:
    """Play a local macOS alert sound as a fallback when browser audio is blocked."""
    if not MAC_ALERT_SOUND.exists():
        LOGGER.warning("找不到 macOS 系統警示音：%s", MAC_ALERT_SOUND)
        return

    def worker() -> None:
        deadline = time.monotonic() + duration_seconds
        while time.monotonic() < deadline:
            try:
                subprocess.run(
                    ["afplay", str(MAC_ALERT_SOUND)],
                    check=False,
                    timeout=max(0.1, min(1.0, deadline - time.monotonic())),
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                LOGGER.warning("播放本機警示音失敗：%s", exc)
                return

    threading.Thread(target=worker, daemon=True).start()


def sensor_loop(
    *,
    sensor: object,
    state: WebMonitorState,
    stop_event: threading.Event,
    notify_mode: str,
) -> None:
    try:
        details = sensor.connect()
        channel = sensor.select_a_weighted_channel()
        state.mark_started(details.name, channel.name, channel.unit)
        sensor.start(interval_seconds=state.interval)
        deadline = time.monotonic() + state.duration

        while not stop_event.is_set() and time.monotonic() < deadline:
            started_read = time.monotonic()
            try:
                value = float(sensor.read_value())
            except NoSensorDataError as exc:
                state.mark_error(str(exc))
                time.sleep(min(state.interval, 1.0))
                continue

            now = time.monotonic()
            alert = should_alert(value, state.threshold, now, state.last_alert_at, state.cooldown)
            if alert:
                state.set_alert_time(now)
                play_server_alarm(duration_seconds=3.0)
                if notify_mode != "none":
                    send_alert_notification(value, state.unit, state.threshold, notify_mode)
            state.add_reading(value, alert)

            sleep_for = max(0.0, state.interval - (time.monotonic() - started_read))
            stop_event.wait(sleep_for)

        if stop_event.is_set():
            state.mark_finished("Stopped. CSV saved.")
        else:
            state.mark_finished("Finished. CSV saved.")
    except ChannelNotFoundError as exc:
        message = f"{exc} 請先執行 inspect_sensor.py 確認實際通道名稱。"
        LOGGER.error("%s", message)
        state.mark_error(message)
        state.mark_finished("Stopped because of an error.")
    except SensorError as exc:
        LOGGER.error("%s", exc)
        state.mark_error(str(exc))
        state.mark_finished("Stopped because of an error.")
    finally:
        save_records_csv(state.records, state.output_path)
        sensor.close()


def build_handler(
    state: WebMonitorState,
    stop_event: threading.Event,
    start_event: threading.Event,
    pending_run: Dict[str, object],
    pending_lock: threading.Lock,
    default_output_path: Path,
):
    class WebMonitorHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/" or self.path.startswith("/?"):
                self.respond_html(INDEX_HTML)
                return
            if self.path == "/api/status":
                self.respond_json(state.snapshot())
                return
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

        def do_POST(self) -> None:
            if self.path == "/api/stop":
                stop_event.set()
                self.respond_json({"ok": True})
                return
            if self.path == "/api/start":
                if state.snapshot()["running"]:
                    self.respond_json({"ok": False, "error": "正在採樣中，請先停止目前工作。"}, HTTPStatus.CONFLICT)
                    return
                try:
                    payload = self.read_json_body()
                    config = parse_start_payload(payload, default_output_path, state.cooldown)
                except ValueError as exc:
                    self.respond_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                with pending_lock:
                    pending_run.clear()
                    pending_run.update(config)
                stop_event.clear()
                start_event.set()
                self.respond_json({"ok": True})
                return
            if self.path == "/api/test-sound":
                play_server_alarm(duration_seconds=3.0)
                self.respond_json({"ok": True})
                return
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

        def read_json_body(self) -> Dict[str, object]:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length <= 0:
                return {}
            body = self.rfile.read(content_length).decode("utf-8")
            parsed = json.loads(body)
            if not isinstance(parsed, dict):
                raise ValueError("請送出 JSON 物件。")
            return parsed

        def respond_html(self, content: str) -> None:
            body = content.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def respond_json(self, payload: Dict[str, object], status: HTTPStatus = HTTPStatus.OK) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            LOGGER.debug(format, *args)

    return WebMonitorHandler


def start_server(
    state: WebMonitorState,
    stop_event: threading.Event,
    start_event: threading.Event,
    pending_run: Dict[str, object],
    pending_lock: threading.Lock,
    default_output_path: Path,
    host: str,
    port: int,
) -> Tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(
        (host, port),
        build_handler(state, stop_event, start_event, pending_run, pending_lock, default_output_path),
    )
    actual_host, actual_port = server.server_address
    url = f"http://{actual_host}:{actual_port}/"
    return server, url


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    try:
        validate_collection_options(args.duration, args.interval, args.threshold, args.cooldown)
    except ValueError as exc:
        print(f"參數錯誤：{exc}")
        return 2

    connection = "simulate" if args.simulate else args.connection
    state = WebMonitorState(
        duration=args.duration,
        interval=args.interval,
        threshold=args.threshold,
        cooldown=args.cooldown,
        output_path=args.output,
        connection=connection,
    )
    stop_event = threading.Event()
    start_event = threading.Event()
    shutdown_event = threading.Event()
    pending_run: Dict[str, object] = {}
    pending_lock = threading.Lock()

    server, url = start_server(
        state,
        stop_event,
        start_event,
        pending_run,
        pending_lock,
        args.output,
        args.host,
        args.port,
    )
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    print(f"Web dashboard: {url}")
    print("按 Ctrl+C 關閉本機網頁伺服器。頁面中的 Stop 會停止收集並保存 CSV。")
    if args.open:
        webbrowser.open(url)

    try:
        while not shutdown_event.is_set():
            if not start_event.wait(timeout=0.25):
                continue
            start_event.clear()
            with pending_lock:
                config = dict(pending_run)
            if not config:
                continue

            state.reset_for_run(
                duration=float(config["duration"]),
                interval=float(config["interval"]),
                threshold=float(config["threshold"]),
                output_path=Path(config["output_path"]),
                connection=connection,
            )
            sensor = create_sensor(args.connection, float(config["threshold"]), args.simulate)
            sensor_loop(sensor=sensor, state=state, stop_event=stop_event, notify_mode=args.notify)
    except KeyboardInterrupt:
        print("\n正在停止並保存資料...")
        stop_event.set()
    finally:
        shutdown_event.set()
        stop_event.set()
        server.shutdown()
        server_thread.join(timeout=5)
        server.server_close()
    return 0


INDEX_HTML = r"""<!doctype html>
<html lang="zh-Hant">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Sound Level Monitor</title>
  <style>
    :root {
      color-scheme: light;
      --ink: #17202a;
      --muted: #64748b;
      --line: #dbe3ef;
      --paper: #f7fafc;
      --panel: #ffffff;
      --ok: #16a34a;
      --warn: #d92d20;
      --wait: #d97706;
      --done: #2563eb;
      --shadow: 0 18px 45px rgba(15, 23, 42, 0.12);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      color: var(--ink);
      background:
        radial-gradient(circle at 20% 20%, rgba(14, 165, 233, 0.18), transparent 30%),
        linear-gradient(135deg, #eef7f1 0%, #f8fafc 42%, #eef2ff 100%);
      min-height: 100vh;
    }
    main {
      width: min(1180px, calc(100vw - 32px));
      margin: 0 auto;
      padding: 28px 0 36px;
    }
    header {
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 18px;
      margin-bottom: 22px;
    }
    h1 {
      margin: 0;
      font-size: clamp(28px, 4vw, 48px);
      line-height: 1;
      letter-spacing: 0;
    }
    .subtitle {
      margin: 10px 0 0;
      color: var(--muted);
      font-size: 15px;
    }
    .button {
      border: 1px solid #ef4444;
      background: #fff5f5;
      color: #b91c1c;
      border-radius: 8px;
      min-height: 40px;
      padding: 0 14px;
      font-weight: 700;
      cursor: pointer;
    }
    .button.primary {
      border-color: #2563eb;
      background: #eff6ff;
      color: #1d4ed8;
    }
    .button.sound {
      border-color: #94a3b8;
      background: #f8fafc;
      color: #334155;
    }
    .button:disabled {
      cursor: not-allowed;
      opacity: 0.55;
    }
    .controls {
      display: grid;
      grid-template-columns: repeat(4, minmax(135px, 1fr)) auto auto auto;
      gap: 12px;
      align-items: end;
      margin-bottom: 18px;
    }
    .field {
      display: grid;
      gap: 7px;
    }
    .field label {
      color: var(--muted);
      font-size: 13px;
      font-weight: 800;
    }
    .field input {
      width: 100%;
      min-height: 42px;
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 0 12px;
      color: var(--ink);
      background: #ffffff;
      font-size: 16px;
      font-variant-numeric: tabular-nums;
    }
    .layout {
      display: grid;
      grid-template-columns: minmax(300px, 0.9fr) minmax(360px, 1.35fr);
      gap: 18px;
    }
    .panel {
      background: rgba(255, 255, 255, 0.88);
      border: 1px solid rgba(219, 227, 239, 0.8);
      border-radius: 8px;
      box-shadow: var(--shadow);
      padding: 20px;
    }
    .meter {
      min-height: 440px;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
    }
    .reading {
      text-align: center;
      padding: 30px 0 18px;
    }
    .value {
      font-size: clamp(74px, 12vw, 132px);
      line-height: 0.92;
      font-weight: 850;
      font-variant-numeric: tabular-nums;
    }
    .unit {
      margin-top: 8px;
      color: var(--muted);
      font-weight: 700;
      font-size: 18px;
    }
    .status {
      width: fit-content;
      margin: 22px auto 0;
      padding: 12px 18px;
      border-radius: 8px;
      font-weight: 850;
      letter-spacing: 0;
      border: 1px solid transparent;
    }
    .status.ok { color: #064e3b; background: #dcfce7; border-color: #86efac; }
    .status.alert { color: #7f1d1d; background: #fee2e2; border-color: #fca5a5; }
    .status.waiting { color: #78350f; background: #fef3c7; border-color: #facc15; }
    .status.idle { color: #334155; background: #e2e8f0; border-color: #cbd5e1; }
    .status.cooldown { color: #1e3a8a; background: #dbeafe; border-color: #60a5fa; }
    .status.done { color: #1e3a8a; background: #dbeafe; border-color: #93c5fd; }
    .status.error { color: #7f1d1d; background: #fee2e2; border-color: #f87171; }
    .beaconWrap {
      display: flex;
      justify-content: center;
      margin-top: 18px;
    }
    .beacon {
      width: 54px;
      height: 54px;
      border-radius: 50%;
      border: 1px solid #cbd5e1;
      background: #e2e8f0;
      box-shadow: inset 0 3px 10px rgba(15, 23, 42, 0.12);
      transition: background 160ms ease, box-shadow 160ms ease, transform 160ms ease;
    }
    .beacon.alarm {
      border-color: #ef4444;
      background: #ef4444;
      animation: beaconPulse 500ms infinite;
    }
    @keyframes beaconPulse {
      0%, 100% { transform: scale(1); box-shadow: 0 0 0 0 rgba(239, 68, 68, 0.65), inset 0 4px 12px rgba(255,255,255,0.28); }
      50% { transform: scale(1.08); box-shadow: 0 0 0 18px rgba(239, 68, 68, 0), inset 0 4px 12px rgba(255,255,255,0.28); }
    }
    .thresholdBar {
      height: 16px;
      border-radius: 999px;
      background: #e2e8f0;
      overflow: hidden;
      border: 1px solid #cbd5e1;
    }
    .thresholdFill {
      height: 100%;
      width: 0%;
      background: linear-gradient(90deg, #22c55e 0%, #f59e0b 68%, #ef4444 100%);
      transition: width 260ms ease;
    }
    .stats {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
      margin-top: 18px;
    }
    .stat {
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
      background: #fbfdff;
      min-height: 86px;
    }
    .label {
      color: var(--muted);
      font-size: 13px;
      font-weight: 700;
    }
    .statValue {
      margin-top: 8px;
      font-size: 26px;
      font-weight: 800;
      font-variant-numeric: tabular-nums;
      word-break: break-word;
    }
    .wide {
      grid-column: 1 / -1;
    }
    canvas {
      width: 100%;
      height: 300px;
      display: block;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #ffffff;
    }
    .progress {
      margin-top: 16px;
      height: 12px;
      border-radius: 999px;
      background: #e2e8f0;
      overflow: hidden;
    }
    .progressFill {
      height: 100%;
      width: 0%;
      background: #2563eb;
      transition: width 260ms ease;
    }
    .meta {
      margin-top: 16px;
      display: grid;
      gap: 8px;
      color: var(--muted);
      font-size: 14px;
    }
    .message {
      margin-top: 16px;
      padding: 12px 14px;
      border-radius: 8px;
      background: #f8fafc;
      border: 1px solid var(--line);
      color: var(--ink);
      min-height: 46px;
    }
    @media (max-width: 840px) {
      header { flex-direction: column; }
      .controls { grid-template-columns: 1fr; }
      .layout { grid-template-columns: 1fr; }
      .meter { min-height: 360px; }
      .stats { grid-template-columns: 1fr; }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <div>
        <h1>Sound Level Monitor</h1>
        <p class="subtitle" id="device">Ready</p>
      </div>
    </header>

    <form class="panel controls" id="configForm">
      <div class="field">
        <label for="sampleRate">Samples per second</label>
        <input id="sampleRate" name="sample_rate" type="number" min="0.1" step="0.1" value="1">
      </div>
      <div class="field">
        <label for="durationInput">Total seconds</label>
        <input id="durationInput" name="duration" type="number" min="1" step="1" value="120">
      </div>
      <div class="field">
        <label for="thresholdInput">Threshold dBA</label>
        <input id="thresholdInput" name="threshold" type="number" min="1" step="0.1" value="85">
      </div>
      <div class="field">
        <label for="filenameInput">CSV file name</label>
        <input id="filenameInput" name="filename" type="text" value="session01.csv" maxlength="80">
      </div>
      <button class="button primary" id="startBtn" type="submit">Start</button>
      <button class="button sound" id="testAlarmBtn" type="button">Test Alarm</button>
      <button class="button" id="stopBtn" type="button">Stop & Save</button>
    </form>

    <section class="layout">
      <div class="panel meter">
        <div class="reading">
          <div class="value" id="value">--.-</div>
          <div class="unit" id="unit">dB</div>
          <div class="status waiting" id="status">WAITING</div>
          <div class="beaconWrap"><div class="beacon" id="alarmBeacon" aria-label="Alarm light"></div></div>
        </div>
        <div>
          <div class="label">Threshold position</div>
          <div class="thresholdBar"><div class="thresholdFill" id="thresholdFill"></div></div>
          <div class="stats">
            <div class="stat">
              <div class="label">Threshold</div>
              <div class="statValue" id="threshold">--</div>
            </div>
            <div class="stat">
              <div class="label">Cooldown</div>
              <div class="statValue" id="cooldown">--</div>
            </div>
            <div class="stat">
              <div class="label">Alarm triggers</div>
              <div class="statValue" id="alarmTriggers">0</div>
            </div>
            <div class="stat">
              <div class="label">Samples over</div>
              <div class="statValue" id="overSamples">0</div>
            </div>
          </div>
        </div>
      </div>

      <div class="panel">
        <canvas id="chart" width="900" height="360" aria-label="Live sound chart"></canvas>
        <div class="progress"><div class="progressFill" id="progressFill"></div></div>
        <div class="stats">
          <div class="stat">
            <div class="label">Samples</div>
            <div class="statValue" id="samples">0</div>
          </div>
          <div class="stat">
            <div class="label">Remaining</div>
            <div class="statValue" id="remaining">--:--</div>
          </div>
          <div class="stat wide">
            <div class="label">CSV output</div>
            <div class="statValue" id="output" style="font-size:16px;">--</div>
          </div>
        </div>
        <div class="meta">
          <div id="channel">Channel: --</div>
          <div id="connection">Connection: --</div>
          <div id="audioStatus">Audio: Test Alarm uses browser audio plus macOS system sound.</div>
        </div>
        <div class="message" id="message">Set sampling parameters and press Start.</div>
      </div>
    </section>
  </main>

  <script>
    const $ = (id) => document.getElementById(id);
    const chart = $("chart");
    const ctx = chart.getContext("2d");
    let previousAlertCount = 0;
    let alarmTimer = null;
    let audioContext = null;
    let audioReady = false;

    function formatSeconds(seconds) {
      const safe = Math.max(0, Math.round(seconds || 0));
      const minutes = String(Math.floor(safe / 60)).padStart(2, "0");
      const rest = String(safe % 60).padStart(2, "0");
      return `${minutes}:${rest}`;
    }

    function setStatus(status) {
      const node = $("status");
      node.textContent = status;
      node.className = `status ${String(status).toLowerCase()}`;
    }

    function setFormEnabled(enabled) {
      $("sampleRate").disabled = !enabled;
      $("durationInput").disabled = !enabled;
      $("thresholdInput").disabled = !enabled;
      $("filenameInput").disabled = !enabled;
      $("startBtn").disabled = !enabled;
      $("testAlarmBtn").disabled = false;
      $("stopBtn").disabled = enabled;
    }

    async function getAudioContext() {
      if (!audioContext) {
        const AudioCtor = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtor) return null;
        audioContext = new AudioCtor();
      }
      if (audioContext.state === "suspended") {
        await audioContext.resume();
      }
      audioReady = audioContext.state === "running";
      $("audioStatus").textContent = audioReady
        ? "Audio: enabled"
        : "Audio: blocked by browser. Press Test Alarm.";
      return audioContext;
    }

    async function unlockAudio() {
      const context = await getAudioContext();
      if (!context) return;
      const oscillator = context.createOscillator();
      const gain = context.createGain();
      oscillator.frequency.value = 880;
      oscillator.type = "sine";
      gain.gain.setValueAtTime(0.0001, context.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.06, context.currentTime + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0001, context.currentTime + 0.08);
      oscillator.connect(gain);
      gain.connect(context.destination);
      oscillator.start();
      oscillator.stop(context.currentTime + 0.09);
    }

    async function playAlarmSound(durationSeconds = 3) {
      const context = await getAudioContext();
      if (!context || context.state !== "running") {
        $("audioStatus").textContent = "Audio: blocked by browser. Press Test Alarm.";
        return;
      }
      const start = context.currentTime;
      const end = start + durationSeconds;
      let t = start;
      while (t < end) {
        const oscillator = context.createOscillator();
        const gain = context.createGain();
        oscillator.type = "sawtooth";
        oscillator.frequency.setValueAtTime(920, t);
        oscillator.frequency.setValueAtTime(620, t + 0.13);
        gain.gain.setValueAtTime(0.0001, t);
        gain.gain.exponentialRampToValueAtTime(0.28, t + 0.025);
        gain.gain.exponentialRampToValueAtTime(0.0001, Math.min(t + 0.28, end));
        oscillator.connect(gain);
        gain.connect(context.destination);
        oscillator.start(t);
        oscillator.stop(Math.min(t + 0.3, end));
        t += 0.45;
      }
      $("audioStatus").textContent = `Audio: alert sound played for ${durationSeconds}s`;
    }

    async function triggerPageAlarm() {
      $("alarmBeacon").classList.add("alarm");
      await playAlarmSound(3);
      if (alarmTimer) clearTimeout(alarmTimer);
      alarmTimer = setTimeout(() => {
        $("alarmBeacon").classList.remove("alarm");
      }, 3000);
    }

    function drawChart(history, threshold) {
      const width = chart.width;
      const height = chart.height;
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, width, height);

      const values = history.map((point) => Number(point.sound_level_dba));
      const minValue = Math.min(40, ...values, threshold - 8);
      const maxValue = Math.max(100, ...values, threshold + 8);
      const left = 54;
      const right = width - 20;
      const top = 22;
      const bottom = height - 42;

      ctx.strokeStyle = "#e2e8f0";
      ctx.lineWidth = 1;
      for (let i = 0; i <= 4; i += 1) {
        const y = top + ((bottom - top) * i) / 4;
        ctx.beginPath();
        ctx.moveTo(left, y);
        ctx.lineTo(right, y);
        ctx.stroke();
      }

      const yFor = (value) => bottom - ((value - minValue) / (maxValue - minValue)) * (bottom - top);
      const thresholdY = yFor(threshold);
      ctx.strokeStyle = "#ef4444";
      ctx.setLineDash([8, 8]);
      ctx.beginPath();
      ctx.moveTo(left, thresholdY);
      ctx.lineTo(right, thresholdY);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#b91c1c";
      ctx.font = "14px system-ui";
      ctx.fillText(`${threshold.toFixed(0)} dBA`, 8, thresholdY + 4);

      ctx.fillStyle = "#64748b";
      ctx.fillText(`${maxValue.toFixed(0)}`, 18, top + 6);
      ctx.fillText(`${minValue.toFixed(0)}`, 18, bottom);

      if (history.length < 2) return;
      const firstX = Number(history[0].elapsed_seconds);
      const lastX = Math.max(firstX + 1, Number(history[history.length - 1].elapsed_seconds));
      const xFor = (elapsed) => left + ((elapsed - firstX) / (lastX - firstX)) * (right - left);

      ctx.strokeStyle = "#2563eb";
      ctx.lineWidth = 3;
      ctx.beginPath();
      history.forEach((point, index) => {
        const x = xFor(Number(point.elapsed_seconds));
        const y = yFor(Number(point.sound_level_dba));
        if (index === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      });
      ctx.stroke();

      const latest = history[history.length - 1];
      const latestX = xFor(Number(latest.elapsed_seconds));
      const latestY = yFor(Number(latest.sound_level_dba));
      ctx.fillStyle = latest.exceeded_threshold ? "#ef4444" : "#2563eb";
      ctx.beginPath();
      ctx.arc(latestX, latestY, 6, 0, Math.PI * 2);
      ctx.fill();
    }

    async function refresh() {
      try {
        const response = await fetch("/api/status", { cache: "no-store" });
        const data = await response.json();
        const value = data.latest_value;
        $("value").textContent = value === null ? "--.-" : Number(value).toFixed(1);
        $("unit").textContent = data.unit || "dB";
        setStatus(data.status);
        $("threshold").textContent = `${Number(data.threshold).toFixed(1)} dBA`;
        $("cooldown").textContent = `${Number(data.cooldown_left).toFixed(1)}s`;
        $("alarmTriggers").textContent = data.alert_count;
        $("overSamples").textContent = data.exceedance_count;
        $("samples").textContent = data.sample_count;
        $("remaining").textContent = formatSeconds(data.remaining);
        $("output").textContent = data.output_path;
        $("device").textContent = data.device_name;
        $("channel").textContent = `Channel: ${data.channel_name}`;
        $("connection").textContent = `Connection: ${String(data.connection).toUpperCase()}`;
        $("message").textContent = data.error || data.message;
        const editingConfig = ["sampleRate", "durationInput", "thresholdInput", "filenameInput"].includes(document.activeElement.id);
        if (!data.running && !editingConfig) {
          $("sampleRate").value = Number(data.sample_rate || 1).toString();
          $("durationInput").value = Number(data.duration || 120).toString();
          $("thresholdInput").value = Number(data.threshold || 85).toString();
          const outputParts = String(data.output_path || "session01.csv").split("/");
          $("filenameInput").value = outputParts[outputParts.length - 1] || "session01.csv";
        }
        setFormEnabled(!data.running);
        if (Number(data.alert_count || 0) > previousAlertCount) {
          triggerPageAlarm();
        }
        previousAlertCount = Number(data.alert_count || 0);
        const progress = Math.min(100, Math.max(0, (Number(data.elapsed) / Number(data.duration)) * 100));
        $("progressFill").style.width = `${progress}%`;
        const meter = Math.min(100, Math.max(0, ((Number(value || 0) - 35) / 75) * 100));
        $("thresholdFill").style.width = `${meter}%`;
        drawChart(data.history || [], Number(data.threshold));
      } catch (error) {
        $("message").textContent = `Connection lost: ${error}`;
        setStatus("ERROR");
      }
    }

    $("stopBtn").addEventListener("click", async () => {
      await fetch("/api/stop", { method: "POST" });
      await refresh();
    });

    $("testAlarmBtn").addEventListener("click", async () => {
      $("message").textContent = "Testing alarm sound...";
      $("alarmBeacon").classList.add("alarm");
      fetch("/api/test-sound", { method: "POST" }).catch(() => {});
      await playAlarmSound(3);
      if (alarmTimer) clearTimeout(alarmTimer);
      alarmTimer = setTimeout(() => {
        $("alarmBeacon").classList.remove("alarm");
      }, 3000);
    });

    $("configForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      $("message").textContent = "Starting...";
      setFormEnabled(false);
      await unlockAudio();
      const payload = {
        sample_rate: Number($("sampleRate").value),
        duration: Number($("durationInput").value),
        threshold: Number($("thresholdInput").value),
        filename: $("filenameInput").value
      };
      previousAlertCount = 0;
      const response = await fetch("/api/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const result = await response.json();
      if (!result.ok) {
        $("message").textContent = result.error || "Unable to start.";
        setFormEnabled(true);
      }
      await refresh();
    });

    setFormEnabled(true);
    refresh();
    setInterval(refresh, 500);
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
