from __future__ import annotations

import time

from collect_sound import should_alert, validate_collection_options
from monitor_sound import cooldown_remaining, format_seconds, status_label
from web_monitor import WebMonitorState, current_status, output_path_from_filename, parse_start_payload, play_server_alarm

import pytest


def test_should_alert_respects_threshold_and_cooldown() -> None:
    assert should_alert(value=84.9, threshold=85.0, now=100.0, last_alert_at=None, cooldown=10.0) is False
    assert should_alert(value=85.0, threshold=85.0, now=100.0, last_alert_at=None, cooldown=10.0) is True
    assert should_alert(value=90.0, threshold=85.0, now=105.0, last_alert_at=100.0, cooldown=10.0) is False
    assert should_alert(value=90.0, threshold=85.0, now=111.0, last_alert_at=100.0, cooldown=10.0) is True


def test_validate_collection_options_rejects_invalid_values() -> None:
    with pytest.raises(ValueError):
        validate_collection_options(duration=0, interval=1, threshold=85, cooldown=10)
    with pytest.raises(ValueError):
        validate_collection_options(duration=60, interval=0, threshold=85, cooldown=10)
    with pytest.raises(ValueError):
        validate_collection_options(duration=60, interval=1, threshold=0, cooldown=10)
    with pytest.raises(ValueError):
        validate_collection_options(duration=60, interval=1, threshold=85, cooldown=-1)


def test_dashboard_status_label() -> None:
    assert status_label(None, 85.0) == "WAITING"
    assert status_label(84.99, 85.0) == "OK"
    assert status_label(85.0, 85.0) == "ALERT"


def test_dashboard_cooldown_remaining() -> None:
    assert cooldown_remaining(now=100.0, last_alert_at=None, cooldown=10.0) == 0.0
    assert cooldown_remaining(now=104.0, last_alert_at=100.0, cooldown=10.0) == 6.0
    assert cooldown_remaining(now=111.0, last_alert_at=100.0, cooldown=10.0) == 0.0


def test_format_seconds() -> None:
    assert format_seconds(0) == "00:00"
    assert format_seconds(61) == "01:01"


def test_web_current_status() -> None:
    assert current_status(None, 85.0) == "WAITING"
    assert current_status(84.0, 85.0) == "OK"
    assert current_status(85.0, 85.0) == "ALERT"
    assert current_status(80.0, 85.0, finished=True) == "DONE"
    assert current_status(80.0, 85.0, error="boom") == "ERROR"


def test_web_monitor_initial_snapshot_is_idle(tmp_path) -> None:
    state = WebMonitorState(
        duration=60,
        interval=1,
        threshold=85,
        cooldown=10,
        output_path=tmp_path / "session.csv",
        connection="ble",
    )
    snapshot = state.snapshot()
    assert snapshot["status"] == "IDLE"
    assert snapshot["sample_rate"] == 1


def test_web_monitor_state_snapshot_counts_records(tmp_path) -> None:
    state = WebMonitorState(
        duration=60,
        interval=1,
        threshold=85,
        cooldown=10,
        output_path=tmp_path / "session.csv",
        connection="ble",
    )
    state.mark_started("GDX-SND", "Sound level A-weighted", "dB")
    state.add_reading(82.0, False)
    state.add_reading(86.0, True)
    snapshot = state.snapshot()
    assert snapshot["sample_count"] == 2
    assert snapshot["exceedance_count"] == 1
    assert snapshot["status"] == "ALERT"
    assert len(snapshot["history"]) == 2


def test_web_monitor_state_reports_cooldown_status(tmp_path) -> None:
    state = WebMonitorState(
        duration=60,
        interval=1,
        threshold=85,
        cooldown=5,
        output_path=tmp_path / "session.csv",
        connection="ble",
    )
    state.mark_started("GDX-SND", "Sound level A-weighted", "dB")
    state.add_reading(90.0, True)
    state.set_alert_time(time.monotonic())
    state.add_reading(80.0, False)
    snapshot = state.snapshot()
    assert snapshot["status"] == "COOLDOWN"


def test_web_monitor_state_preserves_error_message(tmp_path) -> None:
    state = WebMonitorState(
        duration=60,
        interval=1,
        threshold=85,
        cooldown=10,
        output_path=tmp_path / "session.csv",
        connection="ble",
    )
    state.mark_error("找不到 BLE Go Direct 裝置")
    state.mark_finished("Stopped because of an error.")
    snapshot = state.snapshot()
    assert snapshot["status"] == "ERROR"
    assert snapshot["message"] == "找不到 BLE Go Direct 裝置"
    assert snapshot["error"] == "找不到 BLE Go Direct 裝置"


def test_parse_start_payload_converts_sample_rate_to_interval(tmp_path) -> None:
    config = parse_start_payload(
        {"sample_rate": 2, "duration": 30, "threshold": 80, "filename": "classroom01"},
        tmp_path / "session.csv",
    )
    assert config["sample_rate"] == 2
    assert config["interval"] == 0.5
    assert config["duration"] == 30
    assert config["threshold"] == 80
    assert config["output_path"] == tmp_path / "classroom01.csv"


def test_parse_start_payload_rejects_invalid_sample_rate(tmp_path) -> None:
    with pytest.raises(ValueError, match="採樣率"):
        parse_start_payload({"sample_rate": 0, "duration": 30, "threshold": 80}, tmp_path / "session.csv")


def test_output_path_from_filename_rejects_paths(tmp_path) -> None:
    assert output_path_from_filename("session02", tmp_path / "session.csv") == tmp_path / "session02.csv"
    with pytest.raises(ValueError, match="檔案名稱"):
        output_path_from_filename("../session02.csv", tmp_path / "session.csv")


def test_play_server_alarm_returns_without_sound_file(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr("web_monitor.MAC_ALERT_SOUND", tmp_path / "missing.aiff")
    play_server_alarm()
