# Go Direct Sound

這是一個用 Python 從 Vernier Go Direct Sound Sensor（GDX-SND）透過 Bluetooth Low Energy（BLE）或 USB 即時收集 A-weighted 分貝資料的終端機專案。它可以即時顯示音量、在超過閾值時發出終端機警示、用冷卻時間避免警示過於頻繁，最後輸出 CSV 並分析超標次數與基本統計。

> 注意：本專案是教學與一般觀察用途，不是符合職業安全、環境噪音或法規認證的專業噪音計系統。

## 支援環境

- 感測器：Vernier Go Direct Sound Sensor，型號 GDX-SND
- 作業系統：macOS，Apple Silicon
- Python：目標 Python 3.11
- Python 環境：conda
- 連線方式：預設使用 Bluetooth Low Energy（BLE），也可用 `--connection usb` 切回 USB

## 建立 conda 環境

```bash
conda create -n go-direct-sound python=3.11
conda activate go-direct-sound
```

## 安裝套件

```bash
python -m pip install -r requirements.txt
```

本專案使用：

- `godirect`：Vernier 官方 Python 套件，用於 BLE 或 USB 連接 Go Direct 裝置
- `bleak`：原生 Bluetooth Low Energy 後端；macOS BLE 連線疑難排除時建議更新
- `pandas`：CSV 儲存與讀取
- `numpy`：Leq 與統計計算
- `matplotlib`：PNG 圖表輸出
- `pytest`：不需硬體的自動測試

## Vernier godirect 與 gdx wrapper

Vernier 官方 Python guide 說明 `godirect` 可以透過 USB 或 BLE 與 Go Direct 裝置溝通。此專案直接使用官方 `godirect` API，預設 `use_ble=True, use_usb=False`。若使用 `--connection usb`，則切換成 `use_ble=False, use_usb=True`。

官方 `gdx` wrapper 是 Vernier `godirect-examples` repository 裡的簡化 wrapper，不是 `pip install godirect` 會自動安裝的套件。本專案目前沒有內嵌 `gdx` 原始碼，避免在沒有必要時複製外部程式碼。若之後需要採用 `gdx`，請從 Vernier 官方 repository 取得：

```bash
git clone https://github.com/VernierST/godirect-examples.git
```

來源：

- https://vernierst.github.io/godirect-examples/python/
- https://github.com/VernierST/godirect-examples

## Bluetooth 連線步驟

1. 啟動 GDX-SND，確認電量足夠。
2. 讓感測器靠近 Mac。
3. 不要先在 macOS Bluetooth 設定中手動配對。Vernier 官方文件建議由 `godirect` 程式進行連線；手動配對反而可能造成問題。
4. 關閉可能正在佔用感測器的 Vernier Graphical Analysis 或其他程式。
5. 若 macOS 詢問終端機、Python 或 IDE 的 Bluetooth 權限，請允許。
6. 進入 conda 環境。
7. 先執行 `inspect_sensor.py` 確認通道。

若 BLE 找不到裝置，可以先用 Vernier Graphical Analysis 4 測試是否能透過 Bluetooth 連線。若 Graphical Analysis 能連而 Python 不能，請更新：

```bash
python -m pip install --upgrade godirect bleak
```

## USB 連線步驟

1. 啟動 GDX-SND。
2. 使用可傳輸資料的 USB 線連接感測器與 Mac。
3. 關閉可能正在佔用感測器的 Vernier Graphical Analysis 或其他程式。
4. 進入 conda 環境。
5. 執行 `inspect_sensor.py --connection usb` 確認通道。

macOS 通常不需要 Linux udev 規則。若找不到裝置，請先換 USB 線、換連接埠，並用 Vernier Graphical Analysis 確認硬體本身可連線。

## 第一次檢查感測器

```bash
python inspect_sensor.py
```

預設會透過 BLE 連線。如要改用 USB：

```bash
python inspect_sensor.py --connection usb
```

這個程式會：

- 透過 BLE 或 USB 尋找 Go Direct 裝置
- 顯示裝置名稱與序號
- 列出所有通道的編號、名稱與單位
- 依通道名稱推測 Sound Level A-weighted，但不硬編碼通道編號
- 讓你確認實際通道
- 讀取 10 筆資料
- 即使 Ctrl+C 也會停止並關閉感測器

## 即時收集與警示

預設每 1 秒讀一筆、收集 60 秒、閾值 85 dBA、警示冷卻 10 秒：

```bash
python collect_sound.py
```

預設使用 BLE。如要改用 USB：

```bash
python collect_sound.py --connection usb
```

指定時間、間隔、輸出檔、閾值、冷卻與警示模式：

```bash
python collect_sound.py --connection ble --duration 120 --interval 1 --threshold 85 --cooldown 10 --notify terminal --output data/session01.csv
```

當讀值超過閾值時，程式會用 logging 印出警示。`--notify terminal` 會送出終端機 bell，`--notify macos` 會嘗試使用 macOS 通知中心，`--notify none` 只記錄警示。冷卻時間內仍會記錄每一次讀值是否超標，但不會重複觸發警示。

若程式提前中斷，已成功取得的資料仍會保存到 CSV。

## 終端機即時介面

若想要看到類似儀表板的介面，執行：

```bash
python monitor_sound.py --duration 120 --interval 1 --threshold 85 --cooldown 10 --output data/session01.csv
```

畫面會顯示：

- 目前分貝
- 是否超過警戒值
- 超標次數
- 實際觸發警示次數
- 警示冷卻倒數
- 已收集筆數
- 剩餘時間

按 `q` 可以提早結束，程式仍會保存已取得的 CSV。預設使用 BLE；如要使用 USB：

```bash
python monitor_sound.py --connection usb --output data/session01.csv
```

## 本機網頁即時介面

若想要開一個比較漂亮的網頁儀表板，執行：

```bash
python web_monitor.py --output data/session01.csv
```

然後用瀏覽器打開終端機顯示的網址，預設是：

```text
http://127.0.0.1:8000/
```

在網頁上輸入：

- Samples per second：每秒採集幾筆資料，例如 `1` 或 `2`
- Total seconds：總共採集幾秒，例如 `120`
- Threshold dBA：警戒分貝，例如 `85`
- CSV file name：輸出的 CSV 檔名，例如 `session01.csv`

按 `Start` 後才會開始連接感測器並採集資料。網頁會顯示目前分貝、OK/ALERT/COOLDOWN 狀態、警戒值、警報觸發次數、超閾值資料筆數、冷卻倒數、剩餘時間和即時走勢圖。超過閾值時會閃紅燈並播放 3 秒警示音；觸發後 5 秒內為冷卻狀態，不會再次觸發警報，這樣算一次警報觸發。若瀏覽器沒有聲音，先按 `Test Alarm`；它會同時測試瀏覽器音效與 Mac 本機系統音效。按頁面上的 `Stop & Save` 可以提早停止收集並保存 CSV。

若想自動開啟瀏覽器：

```bash
python web_monitor.py --open --output data/session01.csv
```

若只是想先預覽介面、不連接實體感測器：

```bash
python web_monitor.py --simulate --output data/demo_web.csv
```

這個網頁只跑在你的 Mac 本機，感測器資料不會送到雲端。

## 分析資料

```bash
python analyze_sound.py \
  --input data/session01.csv \
  --plot results/session01.png \
  --summary results/session01.json
```

分析會輸出：

- PNG：原始 dBA 時間序列與 5 秒移動平均
- JSON：樣本數、最小值、最大值、中位數、平均、標準差、百分位數、Leq、超標次數、警示次數

## CSV 欄位

| 欄位 | 說明 |
| --- | --- |
| `timestamp` | ISO 8601 時間戳記 |
| `elapsed_seconds` | 從開始收集起算的秒數 |
| `sound_level_dba` | A-weighted sound level 讀值 |
| `unit` | 感測器回報的單位，通常是 dBA 或 dB |
| `threshold_dba` | 本次收集使用的警示閾值 |
| `exceeded_threshold` | 該筆讀值是否超過閾值 |
| `alert_triggered` | 該筆讀值是否真的觸發警示，會受到冷卻時間影響 |

## A-weighted dBA 與 Leq

A-weighted dBA 是加權後的分貝讀值，近似人耳對不同頻率的敏感度。它適合用來觀察一般環境噪音趨勢，但不能取代認證噪音計。

Leq 是等效連續音量。本專案使用能量平均，不直接對分貝做算術平均：

```python
leq = 10 * np.log10(np.mean(10 ** (levels / 10)))
```

## 常見錯誤排除

### 找不到感測器

- 確認 GDX-SND 已開機
- 若使用 BLE，確認感測器靠近 Mac、電量足夠，且沒有被 Graphical Analysis 連線
- 若使用 BLE，不要先在 macOS Bluetooth 設定中手動配對
- 確認 USB 線支援資料傳輸，不只是充電線
- 換 USB-C hub、連接埠或線材
- 關閉 Graphical Analysis 或其他可能佔用裝置的程式
- 先用 Graphical Analysis 測試硬體是否能被 Mac 偵測

### Bluetooth 權限或連線問題

- 允許終端機、Python 或 IDE 使用 Bluetooth
- 重新啟動 GDX-SND
- 確認沒有其他程式正在連接同一台感測器
- 更新 BLE 相關套件：

```bash
python -m pip install --upgrade godirect bleak
```

### USB 權限或連線問題

- 重新插拔感測器
- 避免經過不穩定的 USB hub
- 重新啟動終端機與 conda 環境
- 確認 `godirect` 和 `hidapi` 安裝成功

### 找不到 A-weighted 通道

先執行：

```bash
python inspect_sensor.py
```

查看實際通道名稱。程式會依名稱尋找 `Sound Level A-weighted`、`dBA` 或相近文字，不假設固定通道編號。

### 感測器沒有傳回資料

- 確認已選擇正確通道
- 加大取樣間隔，例如 `--interval 1`
- 重新插拔裝置
- 用官方 Graphical Analysis 檢查裝置是否正常回傳

## 測試

不接感測器也可以執行分析與資料處理測試：

```bash
pytest
```

語法檢查：

```bash
python -m py_compile inspect_sensor.py collect_sound.py monitor_sound.py web_monitor.py analyze_sound.py sound_sensor.py
```
