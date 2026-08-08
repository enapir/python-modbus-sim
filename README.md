# python-modbus-sim

YAML 設定ファイルを読み込んで Modbus スレーブ（サーバー）をエミュレートする CLI ツール。  
TCP と RTU（シリアル）の両モードに対応しています。

---

## 必要環境

- Python 3.10 以上
- 依存パッケージ

```
pip install -r requirements.txt
```

`requirements.txt`:

```
pymodbus>=3.6.0
pyserial>=3.5
pyyaml>=6.0
```

---

## 使い方

```
python modbus_sim.py <FILE.yaml> [オプション]
```

### 基本例

```bash
# TCP サーバー（デフォルトポート 502）
python modbus_sim.py sample_config.yaml

# ポートを指定して起動
python modbus_sim.py sample_config.yaml --host 127.0.0.1 --port 5020

# 起動時にレジスタ一覧を表示
python modbus_sim.py sample_config.yaml --verbose

# RTU（シリアル）モード
python modbus_sim.py sample_config.yaml --mode rtu --serial-port COM3 --baudrate 9600
```

---

## オプション一覧

| オプション | デフォルト | 説明 |
|---|---|---|
| `FILE.yaml` | （必須） | スレーブ設定ファイル |
| `--mode` | `tcp` | 通信モード: `tcp` / `rtu` |
| `-v`, `--verbose` | — | 起動時にレジスタ一覧を表示 |
| `--log-level` | `INFO` | ログレベル: `DEBUG` / `INFO` / `WARNING` / `ERROR` |

### TCP オプション

| オプション | デフォルト | 説明 |
|---|---|---|
| `--host` | `0.0.0.0` | バインドアドレス |
| `--port` | `502` | TCP ポート番号 |

### RTU オプション

| オプション | デフォルト | 説明 |
|---|---|---|
| `--serial-port` | `/dev/ttyS0` | シリアルポート（例: `COM3`、`/dev/ttyUSB0`） |
| `--baudrate` | `9600` | ボーレート |
| `--bytesize` | `8` | データビット: `5` / `6` / `7` / `8` |
| `--parity` | `N` | パリティ: `N`=なし / `E`=偶数 / `O`=奇数 |
| `--stopbits` | `1` | ストップビット: `1` / `2` |
| `--timeout` | `3.0` | シリアル読み取りタイムアウト（秒） |
| `--rtu-framer` | `rtu` | フレーミング: `rtu` / `ascii` |
| `--handle-local-echo` | — | ローカルエコーを破棄（RS-485 半二重アダプター用） |
| `--reconnect-delay` | `2.0` | 切断後の再接続待機時間（秒） |
| `--allow-multiple-devices` | — | RS-485 バス上の複数デバイスを許可 |

---

## YAML 設定ファイル

### 構造

```yaml
slaves:
  <スレーブID>:
    holding_registers:      # FC3（読み書き可）
      <アドレス>: <値>
    input_registers:        # FC4（読み取り専用）
      <アドレス>: <値>
```

- アドレス・値は `0x6000` のような 16 進数表記が使えます（PyYAML が自動変換）
- スレーブ ID は複数定義できます
- **FC03/FC04 統一**：実機 PCS は holding/input を同一アドレス空間で扱い、FC03（Read Holding）でも FC04（Read Input）でも同じデータを返す。本シミュレータも `holding_registers` と `input_registers` の**和集合を両 FC で配信**する（YAML 上は設定=holding / 監視=input と分けて記述するが、読み出し時はどちらの FC でも全アドレスにアクセス可能）

### 最小構成例

```yaml
slaves:
  1:
    holding_registers:
      0x0000: 100
      0x0001: 200
    input_registers:
      0x0000: 1234
```

### int16 負値の扱い

Modbus は 16 ビット符号なし整数でレジスタを転送します。  
負の値は二の補数（uint16）でエンコードして YAML に記述します。

```
実値 -500 W  →  raw = 65536 - 500 = 65036
実値 -10.0°C (scale=0.1) →  raw = 65536 - 100 = 65436
```

`modbus_sim.py` はこの変換を自動で行います。

### uint32（32ビット）値の扱い

日/積算電力量などの uint32 項目は連続2レジスタにまたがります。  
上位ワードを先頭アドレス、下位ワードを次アドレスに記述します（ビッグエンディアン・ワード順）。

```
12345.6 kWh (scale=0.1) → raw = 123456 = 上位 1 (0x8610) + 下位 57920 (0x8611)
```

`sample_config.yaml` は通信規約 **V14** のレジスタ配置に準拠しています。

---

## 動作確認

[pymodbus](https://github.com/pymodbus-dev/pymodbus) の CLI クライアントで動作を確認できます。

```bash
# FC3 保持レジスタ読み取り（アドレス 0x6000 から 16 点）
pymodbus.console tcp --host 127.0.0.1 --port 5020
> client.read_holding_registers address=24576 count=16 slave=1

# FC4 入力レジスタ読み取り（アドレス 0x8000 から 10 点）
> client.read_input_registers address=32768 count=10 slave=1
```
