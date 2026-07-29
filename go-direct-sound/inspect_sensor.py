from __future__ import annotations

import logging
import argparse
from typing import List

from sound_sensor import (
    ChannelNotFoundError,
    CONNECTION_MODES,
    GoDirectSoundSensor,
    SensorChannel,
    SensorError,
    choose_a_weighted_channel,
)


logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
LOGGER = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect a Vernier Go Direct Sound Sensor.")
    parser.add_argument(
        "--connection",
        choices=CONNECTION_MODES,
        default="ble",
        help="連線方式：ble 或 usb。預設 ble。",
    )
    return parser.parse_args()


def print_channels(channels: List[SensorChannel]) -> None:
    print("\n可用感測通道：")
    print("編號\t名稱\t單位")
    for channel in channels:
        print(f"{channel.number}\t{channel.name}\t{channel.unit}")


def prompt_for_channel(channels: List[SensorChannel]) -> SensorChannel:
    suggested = None
    try:
        suggested = choose_a_weighted_channel(channels)
        print(
            f"\n依通道名稱推測 A-weighted 通道可能是："
            f"{suggested.number} - {suggested.name} ({suggested.unit})"
        )
    except ChannelNotFoundError:
        print("\n無法自動推測 A-weighted 通道，請依上方列表手動選擇。")

    valid_numbers = {channel.number: channel for channel in channels}
    while True:
        suffix = f" [{suggested.number}]" if suggested else ""
        answer = input(f"請輸入 Sound Level A-weighted 通道編號{suffix}: ").strip()
        if not answer and suggested:
            return suggested
        try:
            number = int(answer)
        except ValueError:
            print("請輸入數字通道編號。")
            continue
        if number in valid_numbers:
            return valid_numbers[number]
        print("這個通道編號不在可用列表中，請再試一次。")


def read_preview(sensor: GoDirectSoundSensor, channel: SensorChannel, count: int = 10) -> None:
    sensor.select_channel(channel.number)
    sensor.start(interval_seconds=1.0)
    print(f"\n讀取 {count} 筆 {channel.name}：")
    for index in range(1, count + 1):
        value = sensor.read_value()
        print(f"{index:02d}: {value:.2f} {channel.unit}")


def main() -> int:
    args = parse_args()
    sensor = GoDirectSoundSensor(connection=args.connection)
    try:
        details = sensor.connect()
        print(f"已透過 {args.connection.upper()} 連接 Go Direct 裝置")
        print(f"裝置名稱：{details.name}")
        print(f"序號：{details.serial_number}")
        print_channels(details.channels)
        channel = prompt_for_channel(details.channels)
        read_preview(sensor, channel)
        return 0
    except KeyboardInterrupt:
        LOGGER.warning("使用者中斷，正在關閉感測器。")
        return 130
    except SensorError as exc:
        LOGGER.error("%s", exc)
        return 1
    finally:
        sensor.close()


if __name__ == "__main__":
    raise SystemExit(main())
