"""Modbus Slave (.mbs) → modbus_sim YAML コンバータ

Witte Software「Modbus Slave」(v9.5 系) が保存する .mbs バイナリを解析し、
modbus_sim.py 用の YAML 設定を生成する。

.mbs バイナリレイアウト (リバースエンジニアリング結果、GUI 表示と照合検証済み):
  dword   9500                       アプリバージョン (9.5)
  CString "9.5.0.2346"               (ff fe ff <len> + UTF-16LE)
  dword   0x60                       不明 (全ファイル共通)
  dword   function                   3 = Holding Registers
  dword   start address              表示上の開始アドレス
  dword   quantity                   レジスタ数
  dword   flag1 / dword flag2        不明 (表示設定と思われる。スレーブIDではない —
                                     GUI では全ファイル ID=1 と表示される)
  ~440B   表示設定 (列幅など)
  quantity × 行レコード: CString 名前 + 52B (行終端4B + 次行設定48B)
  quantity × uint16                  レジスタ値 (最終行の名前 + 4B 直後から)
  ...     行書式 double 群・色・ウィンドウ状態

使い方:
  python mbs2yaml.py            # mbs/*.mbs → clou_config.yml
  python mbs2yaml.py -o out.yml --mbs-dir mbs
"""
import argparse
import glob
import os
import struct


def _parse_cstring(data: bytes, pos: int) -> tuple[str, int]:
    if data[pos:pos + 3] != b"\xff\xfe\xff":
        raise ValueError(f"CString marker not found at offset {pos}")
    ln = data[pos + 3]
    if ln == 0xFF:  # extended length
        ln = struct.unpack_from("<H", data, pos + 4)[0]
        start = pos + 6
    else:
        start = pos + 4
    return data[start:start + ln * 2].decode("utf-16-le"), start + ln * 2


def parse_mbs(path: str) -> dict:
    data = open(path, "rb").read()
    _, pos = _parse_cstring(data, 4)  # version string
    _, func, addr, qty, flag1, flag2 = struct.unpack_from("<6I", data, pos)
    pos = data.find(b"\xff\xfe\xff", pos + 24)  # first row name
    names = []
    for _ in range(qty):
        name, pos = _parse_cstring(data, pos)
        names.append(name)
        pos += 52  # 行終端 4B + 次行設定 48B
    # 最終行の後ろは終端 4B のみなので、値テーブルは 48B 手前から始まる
    values = list(struct.unpack_from(f"<{qty}H", data, pos - 48))
    return {"file": os.path.basename(path), "func": func, "addr": addr,
            "qty": qty, "flag1": flag1, "flag2": flag2,
            "names": names, "values": values}


def generate_yaml(blocks: list[dict], out_path: str) -> tuple[int, int]:
    blocks = sorted(blocks, key=lambda b: b["addr"])

    # 同一開始アドレスのブロックは内容一致を確認して統合
    uniq: list[dict] = []
    by_addr: dict[int, dict] = {}
    for b in blocks:
        prev = by_addr.get(b["addr"])
        if prev is not None:
            if b["values"] != prev["values"] or b["names"] != prev["names"]:
                raise ValueError(
                    f'address clash with different content: {prev["file"]} vs {b["file"]}')
            prev["dup"] = b["file"]
            continue
        by_addr[b["addr"]] = b
        uniq.append(b)

    lines = []
    w = lines.append
    w("# CLOU 蓄電システム Modbus Slave シミュレータ設定")
    w("# Modbus Slave (Witte Software) の .mbs 定義から mbs2yaml.py で自動生成")
    w("#")
    w("# .mbs ファイルごとに 1 セクション (blc / bamu1-4 / spcs1-12)。")
    w("# modbus_sim.py はセクションを展開して単一アドレス空間に統合し、")
    w("# FC03/FC04 両方で配信する (全ブロック FC03 定義)。")
    w("# 値は .mbs に保存されていた uint16 生値 (負値は二の補数、例 65302 = -234)。")
    w("# 値 0 かつ名前なし/Reserved のレジスタは省略 (シミュレータが 0 埋めする)。")
    w("#")
    w("# 注意:")
    w("#   - spcs10.mbs は spcs9.mbs と同一内容・同一開始アドレス (22200) のため統合。")
    w("#     spcs ブロックは 100 刻みで 22300 が欠番 — spcs10.mbs の設定ミスの可能性あり。")
    w("#   - Modbus Slave 上のスレーブ ID は全ファイル 1 のため単一スレーブ 1 に統合。")
    w("#")
    w("# 起動例:")
    w("#   python modbus_sim.py clou_config.yml --mode tcp --port 5020 --verbose")
    w("")
    w("source: mbs/*.mbs (Modbus Slave 9.5.0.2346)")
    w("")
    w("slaves:")
    w("  1:")
    w("    holding_registers:")

    total = 0
    for b in uniq:
        end = b["addr"] + b["qty"] - 1
        section = os.path.splitext(b["file"])[0]
        dup = f'  ({b["dup"]} も同一内容のため統合)' if "dup" in b else ""
        w("")
        w(f'      # ── {b["file"]}   addr {b["addr"]}–{end}'
          f' (0x{b["addr"]:04X}–0x{end:04X}, {b["qty"]} regs){dup} ──')
        w(f"      {section}:")
        for i, (name, val) in enumerate(zip(b["names"], b["values"])):
            name = name.strip()
            if val == 0 and (not name or name == "Reserved"):
                continue
            comment = f"  # {name}" if name else ""
            w(f"        {b['addr'] + i}: {val}{comment}")
            total += 1

    w("")
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return total, len(uniq)


def main() -> None:
    ap = argparse.ArgumentParser(description=".mbs → modbus_sim YAML converter")
    ap.add_argument("--mbs-dir", default=os.path.join(os.path.dirname(__file__), "mbs"))
    ap.add_argument("-o", "--output",
                    default=os.path.join(os.path.dirname(__file__), "clou_config.yml"))
    args = ap.parse_args()

    paths = sorted(glob.glob(os.path.join(args.mbs_dir, "*.mbs")))
    if not paths:
        ap.error(f"no .mbs files in {args.mbs_dir}")
    blocks = [parse_mbs(p) for p in paths]
    for b in blocks:
        print(f'{b["file"]:12s} fc={b["func"]} addr={b["addr"]:5d} qty={b["qty"]:4d}')
    total, nblocks = generate_yaml(blocks, args.output)
    print(f"wrote {args.output}: {nblocks} blocks, {total} registers")


if __name__ == "__main__":
    main()
