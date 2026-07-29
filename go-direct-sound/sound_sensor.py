from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional


LOGGER = logging.getLogger(__name__)


class SensorError(RuntimeError):
    """Base exception for sensor connection and reading problems."""


class SensorNotFoundError(SensorError):
    """Raised when no Go Direct device is found with the selected connection."""


class SensorConnectionError(SensorError):
    """Raised when a found device cannot be opened or used."""


class ChannelNotFoundError(SensorError):
    """Raised when the desired sound level channel is not available."""


class NoSensorDataError(SensorError):
    """Raised when the sensor does not return a usable reading."""


@dataclass(frozen=True)
class SensorChannel:
    number: int
    name: str
    unit: str


@dataclass(frozen=True)
class DeviceDetails:
    name: str
    serial_number: str
    channels: List[SensorChannel]


def normalize_sensor_collection(sensors: Any) -> List[Any]:
    """Handle both godirect lists and the dict shape used by Vernier's gdx wrapper."""
    if sensors is None:
        return []
    if hasattr(sensors, "values"):
        return list(sensors.values())
    if isinstance(sensors, Iterable) and not isinstance(sensors, (str, bytes)):
        return list(sensors)
    return []


def channel_from_sensor(sensor: Any) -> SensorChannel:
    try:
        number = int(getattr(sensor, "sensor_number"))
    except (TypeError, ValueError, AttributeError) as exc:
        raise SensorConnectionError("A sensor channel did not expose sensor_number.") from exc

    name = str(getattr(sensor, "sensor_description", "")).strip()
    unit = str(getattr(sensor, "sensor_units", "")).strip()
    return SensorChannel(number=number, name=name, unit=unit)


def choose_a_weighted_channel(channels: List[SensorChannel]) -> SensorChannel:
    """Find the best Sound Level A-weighted channel by name, not by channel number."""
    scored: List[tuple[int, SensorChannel]] = []
    for channel in channels:
        text = f"{channel.name} {channel.unit}".lower()
        score = 0
        if "sound" in text:
            score += 2
        if "level" in text:
            score += 2
        if "a-weight" in text or "a weighted" in text or "a-weighted" in text:
            score += 5
        if "dba" in text or "db a" in text:
            score += 4
        if "db" in text:
            score += 1
        if score >= 6:
            scored.append((score, channel))

    if not scored:
        raise ChannelNotFoundError(
            "找不到名稱看起來像 Sound Level A-weighted/dBA 的通道。"
        )
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def extract_serial_number(device: Any) -> str:
    for attr in ("serial_number", "_serial_number", "serial", "_serial"):
        value = getattr(device, attr, None)
        if value:
            return str(value)

    name = str(getattr(device, "name", "") or getattr(device, "_name", "")).strip()
    match = re.search(r"([A-Z0-9]{6,})$", name)
    if match:
        return match.group(1)
    return "unknown"


CONNECTION_MODES = ("ble", "usb")


def validate_connection_mode(connection: str) -> str:
    normalized = connection.lower().strip()
    if normalized not in CONNECTION_MODES:
        raise ValueError("connection 必須是 'ble' 或 'usb'。")
    return normalized


class GoDirectSoundSensor:
    """Small wrapper around Vernier's official godirect API."""

    def __init__(self, connection: str = "ble") -> None:
        self.connection = validate_connection_mode(connection)
        self.godirect: Any = None
        self.device: Any = None
        self.selected_channel: Optional[SensorChannel] = None
        self._started = False

    def connect(self) -> DeviceDetails:
        try:
            from godirect import GoDirect
        except ImportError as exc:
            raise SensorConnectionError(
                "找不到 godirect 套件。請先執行：pip install -r requirements.txt"
            ) from exc

        use_ble = self.connection == "ble"
        use_usb = self.connection == "usb"
        self.godirect = GoDirect(use_ble=use_ble, use_usb=use_usb)
        try:
            devices = list(self.godirect.list_devices())
        except Exception as exc:
            raise SensorConnectionError(
                f"無法列出 {self.connection.upper()} Go Direct 裝置；{self._connection_troubleshooting_hint()}"
            ) from exc

        if not devices:
            raise SensorNotFoundError(
                f"找不到 {self.connection.upper()} Go Direct 裝置。{self._connection_troubleshooting_hint()}"
            )

        opened_devices: List[Any] = []
        open_errors: List[str] = []
        for candidate in devices:
            try:
                if candidate.open():
                    opened_devices.append(candidate)
                else:
                    open_errors.append(f"{candidate}: open() returned False")
            except Exception as exc:
                open_errors.append(f"{candidate}: {exc}")

        if not opened_devices:
            raise SensorConnectionError(
                f"找到 {self.connection.upper()} 裝置但無法開啟。{self._connection_busy_hint()}\n"
                + "\n".join(open_errors)
            )

        self.device = self._select_sound_device(opened_devices)
        for candidate in opened_devices:
            if candidate is not self.device:
                self._close_device_quietly(candidate)

        return self.details()

    def details(self) -> DeviceDetails:
        if self.device is None:
            raise SensorConnectionError("尚未連接感測器。")
        name = str(getattr(self.device, "name", "") or getattr(self.device, "_name", "unknown"))
        channels = self.list_channels()
        return DeviceDetails(
            name=name,
            serial_number=extract_serial_number(self.device),
            channels=channels,
        )

    def list_channels(self) -> List[SensorChannel]:
        if self.device is None:
            raise SensorConnectionError("尚未連接感測器。")
        try:
            raw_sensors = normalize_sensor_collection(self.device.list_sensors())
            return [channel_from_sensor(sensor) for sensor in raw_sensors]
        except SensorConnectionError:
            raise
        except Exception as exc:
            raise SensorConnectionError("無法讀取感測器通道清單。") from exc

    def select_channel(self, channel_number: int) -> SensorChannel:
        channels = self.list_channels()
        matching = [channel for channel in channels if channel.number == channel_number]
        if not matching:
            raise ChannelNotFoundError(f"通道 {channel_number} 不在此裝置的可用通道中。")
        channel = matching[0]
        try:
            self.device.enable_sensors([channel.number])
            self.selected_channel = channel
            return channel
        except Exception as exc:
            raise SensorConnectionError(f"無法啟用通道 {channel.number}：{channel.name}") from exc

    def select_a_weighted_channel(self) -> SensorChannel:
        return self.select_channel(choose_a_weighted_channel(self.list_channels()).number)

    def start(self, interval_seconds: float) -> None:
        if self.device is None or self.selected_channel is None:
            raise SensorConnectionError("開始讀值前必須先連接裝置並選擇通道。")
        if interval_seconds <= 0:
            raise ValueError("取樣間隔必須大於 0 秒。")
        period_ms = max(10, int(round(interval_seconds * 1000)))
        try:
            started = self.device.start(period=period_ms)
        except Exception as exc:
            raise SensorConnectionError("感測器開始收集資料失敗。") from exc
        if started is False:
            raise SensorConnectionError("感測器 start() 回傳失敗。")
        self._started = True

    def read_value(self) -> float:
        if self.device is None:
            raise SensorConnectionError("尚未連接感測器。")
        try:
            has_data = self.device.read()
        except Exception as exc:
            raise NoSensorDataError("感測器讀值時發生錯誤。") from exc

        if not has_data:
            raise NoSensorDataError("感測器沒有傳回資料。")

        sensors = normalize_sensor_collection(self.device.get_enabled_sensors())
        if not sensors:
            raise NoSensorDataError("找不到已啟用的感測通道資料。")

        sensor = sensors[0]
        raw_value = getattr(sensor, "value", None)
        if raw_value is None:
            values = list(getattr(sensor, "values", []) or [])
            raw_value = values[-1] if values else None
        if raw_value is None:
            raise NoSensorDataError("感測器回傳空資料。")

        if hasattr(sensor, "clear"):
            sensor.clear()
        return float(raw_value)

    def stop(self) -> None:
        if self.device is not None and self._started:
            try:
                self.device.stop()
            except Exception as exc:
                LOGGER.warning("停止感測器時發生錯誤：%s", exc)
            finally:
                self._started = False

    def close(self) -> None:
        self.stop()
        if self.device is not None:
            self._close_device_quietly(self.device)
            self.device = None
        if self.godirect is not None:
            try:
                self.godirect.quit()
            except Exception as exc:
                LOGGER.warning("關閉 godirect 後端時發生錯誤：%s", exc)
            finally:
                self.godirect = None

    def _select_sound_device(self, opened_devices: List[Any]) -> Any:
        if len(opened_devices) == 1:
            return opened_devices[0]
        for device in opened_devices:
            name = str(getattr(device, "name", "") or getattr(device, "_name", "")).lower()
            description = str(getattr(device, "description", "") or getattr(device, "_description", "")).lower()
            if "gdx-snd" in name or "sound" in name or "sound" in description:
                return device
        raise SensorConnectionError(
            f"偵測到多個 {self.connection.upper()} Go Direct 裝置，但無法自動判斷哪一個是 GDX-SND。"
        )

    @staticmethod
    def _close_device_quietly(device: Any) -> None:
        try:
            device.close()
        except Exception as exc:
            LOGGER.debug("關閉未使用裝置時發生錯誤：%s", exc)

    def _connection_troubleshooting_hint(self) -> str:
        if self.connection == "ble":
            return (
                "請確認 GDX-SND 已開機、電量足夠、靠近 Mac、沒有被 Graphical Analysis 或其他程式連線，"
                "且不要先在 macOS Bluetooth 設定中手動配對。若 macOS 詢問 Bluetooth 權限，請允許終端機或 Python。"
            )
        return (
            "請確認 GDX-SND 已開機、使用可傳輸資料的 USB 線，並檢查 USB 線、連接埠與 macOS 權限。"
        )

    def _connection_busy_hint(self) -> str:
        if self.connection == "ble":
            return "可能是 Bluetooth 權限、距離、電量或裝置正被其他程式使用。"
        return "可能是 USB 權限、線材、連接埠或裝置正被其他程式使用。"


GoDirectUsbSoundSensor = GoDirectSoundSensor
