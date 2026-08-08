"""
Modbus Slave Simulator - CLI entrypoint

Loads a YAML config and starts a Modbus TCP or RTU slave server.

Usage examples:
  # TCP server (default port 502)
  python modbus_sim.py sample_config.yaml

  # TCP server on custom host/port
  python modbus_sim.py sample_config.yaml --host 127.0.0.1 --port 5020

  # RTU server on serial port
  python modbus_sim.py sample_config.yaml --mode rtu --serial-port COM3 --baudrate 9600

  # Verbose: show register dump on startup
  python modbus_sim.py sample_config.yaml --verbose
"""

import argparse
import asyncio
import logging
import sys
from pathlib import Path

import yaml

from pymodbus.framer import FramerType
from pymodbus.server import StartAsyncSerialServer, StartAsyncTcpServer
from pymodbus.simulator.simdata import DataType, SimData
from pymodbus.simulator.simdevice import SimDevice

log = logging.getLogger("modbus-sim")


# ---------------------------------------------------------------------------
# Data store helpers
# ---------------------------------------------------------------------------

def _flatten_sections(reg_cfg: dict) -> dict:
    """Flatten optional one-level named sections.

    holding_registers / input_registers accept either a flat {address: value}
    mapping or named sections {section: {address: value}} (e.g. one section
    per source .mbs file). Both styles can be mixed.
    """
    flat: dict = {}
    for key, val in (reg_cfg or {}).items():
        items = val.items() if isinstance(val, dict) else [(key, val)]
        for addr, v in items:
            addr = int(addr)
            if addr in flat:
                log.warning("Duplicate address %d overrides earlier value", addr)
            flat[addr] = v
    return flat


def _simdata_packs_signed() -> bool:
    """Detect how the installed pymodbus packs DataType.REGISTERS.

    pymodbus <= 3.13 packs registers as signed int16 ('h': -32768..32767),
    newer versions as unsigned uint16 ('H': 0..65535). Probe once so the
    YAML can always use raw uint16 wire values (e.g. 65036 = -500).
    """
    try:
        SimData(address=0, values=[65535], datatype=DataType.REGISTERS).build_registers(False)
        return False
    except Exception:
        return True


_PACKS_SIGNED = _simdata_packs_signed()


def _reg_dict_to_simdata(reg_dict: dict) -> list[SimData]:
    """Convert {address: value} → SimData list. Returns a placeholder if empty."""
    if not reg_dict:
        return [SimData(address=0, count=1, values=0, datatype=DataType.REGISTERS)]

    int_dict = {int(k): int(v) for k, v in reg_dict.items()}
    min_addr = min(int_dict)
    max_addr = max(int_dict)
    count = max_addr - min_addr + 1
    raw = [int_dict.get(min_addr + i, 0) & 0xFFFF for i in range(count)]
    if _PACKS_SIGNED:
        raw = [v - 65536 if v > 32767 else v for v in raw]
    return [SimData(address=min_addr, values=raw, datatype=DataType.REGISTERS)]


def build_sim_device(slave_id: int, slave_cfg: dict) -> SimDevice:
    if not isinstance(slave_cfg, dict):
        slave_cfg = {}
    hr = _flatten_sections(slave_cfg.get("holding_registers", {}))
    ir = _flatten_sections(slave_cfg.get("input_registers", {}))
    # 実機 PCS は holding/input を同一アドレス空間で扱い、FC03(ReadHolding) と
    # FC04(ReadInput) の双方で同じデータを返す（sim-pcs: ReadInputRegisters ->
    # ReadHoldingRegisters）。M100 は監視ブロックも FC03 で読みに来るため、
    # 設定(0x6000~)＋監視(0x8000~)の和集合を両 FC で配信する。
    # YAML 上は可読性のため holding_registers(設定) / input_registers(監視) に分けて記述。
    combined = {**hr, **ir}
    log.info("Slave %d: %d holding regs, %d input regs (combined %d, served on FC03+FC04)",
             slave_id, len(hr), len(ir), len(combined))
    return SimDevice(
        id=slave_id,
        simdata=(
            [SimData(address=0, count=1, values=False, datatype=DataType.BITS)],
            [SimData(address=0, count=1, values=False, datatype=DataType.BITS)],
            _reg_dict_to_simdata(combined),
            _reg_dict_to_simdata(combined),
        ),
    )


def build_sim_devices(config: dict) -> list[SimDevice]:
    devices = []
    for sid_key, slave_cfg in config.get("slaves", {}).items():
        try:
            sid = int(sid_key)
        except (ValueError, TypeError):
            log.warning("Skipping slave with non-integer ID %r", sid_key)
            continue
        devices.append(build_sim_device(sid, slave_cfg))

    if not devices:
        log.warning("No slaves in config; creating empty slave ID 1")
        devices.append(build_sim_device(1, {}))

    return devices


# ---------------------------------------------------------------------------
# Server launchers
# ---------------------------------------------------------------------------

async def run_tcp(devices: list[SimDevice], host: str, port: int) -> None:
    log.info("Starting Modbus TCP server on %s:%d  (Ctrl+C to stop)", host, port)
    await StartAsyncTcpServer(context=devices, address=(host, port))


async def run_rtu(
    devices: list[SimDevice],
    port: str,
    baudrate: int,
    bytesize: int,
    parity: str,
    stopbits: int,
    timeout: float,
    framer: FramerType,
    handle_local_echo: bool,
    reconnect_delay: float,
    allow_multiple_devices: bool,
) -> None:
    log.info(
        "Starting Modbus %s server on %s (baud=%d, %d%s%d, timeout=%.1fs)  (Ctrl+C to stop)",
        framer.name, port, baudrate, bytesize, parity, stopbits, timeout,
    )
    await StartAsyncSerialServer(
        context=devices,
        framer=framer,
        port=port,
        baudrate=baudrate,
        bytesize=bytesize,
        parity=parity,
        stopbits=stopbits,
        timeout=timeout,
        handle_local_echo=handle_local_echo,
        reconnect_delay=reconnect_delay,
        allow_multiple_devices=allow_multiple_devices,
    )


# ---------------------------------------------------------------------------
# Register display
# ---------------------------------------------------------------------------

def _show_registers(config: dict) -> None:
    for sid, slave in config.get("slaves", {}).items():
        if not isinstance(slave, dict):
            continue
        print(f"\n=== Slave {sid} ===")
        for fc_name, label in [
            ("holding_registers", "FC3 Holding Registers"),
            ("input_registers",   "FC4 Input Registers"),
        ]:
            regs = _flatten_sections(slave.get(fc_name, {}))
            if not regs:
                continue
            addrs = sorted(regs.keys(), key=int)
            print(f"  [{label}]  ({len(regs)} registers)"
                  f"  range 0x{int(addrs[0]):04X}-0x{int(addrs[-1]):04X}")
            for a in addrs:
                v = regs[a]
                u = int(v) & 0xFFFF
                print(f"    0x{int(a):04X} ({int(a):5d}) = {v:6d}  (0x{u:04X})")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="modbus_sim",
        description="Modbus Slave simulator — loads YAML, serves TCP or RTU",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    p.add_argument("yaml", metavar="FILE.yaml",
                   help="Slave configuration file (YAML, supports 0x hex addresses)")

    p.add_argument("--mode", choices=["tcp", "rtu"], default="tcp",
                   help="Transport mode (default: tcp)")

    tcp = p.add_argument_group("TCP options")
    tcp.add_argument("--host", default="0.0.0.0",
                     help="Bind address (default: 0.0.0.0)")
    tcp.add_argument("--port", type=int, default=502,
                     help="TCP port (default: 502)")

    rtu = p.add_argument_group("RTU options")
    rtu.add_argument("--serial-port", default="/dev/ttyS0",
                     help="Serial port (default: /dev/ttyS0 / COM1)")
    rtu.add_argument("--baudrate", type=int, default=9600,
                     help="Baud rate (default: 9600)")
    rtu.add_argument("--bytesize", type=int, default=8, choices=[5, 6, 7, 8],
                     help="Data bits (default: 8)")
    rtu.add_argument("--parity", default="N", choices=["N", "E", "O"],
                     help="Parity: N=None / E=Even / O=Odd (default: N)")
    rtu.add_argument("--stopbits", type=int, default=1, choices=[1, 2],
                     help="Stop bits (default: 1)")
    rtu.add_argument("--timeout", type=float, default=3.0,
                     help="Serial read timeout in seconds (default: 3.0)")
    rtu.add_argument("--rtu-framer", default="rtu", choices=["rtu", "ascii"],
                     help="Framing mode: rtu or ascii (default: rtu)")
    rtu.add_argument("--handle-local-echo", action="store_true",
                     help="Discard local echo (RS-485 half-duplex adapters)")
    rtu.add_argument("--reconnect-delay", type=float, default=2.0,
                     help="Reconnect delay in seconds after disconnect (default: 2.0)")
    rtu.add_argument("--allow-multiple-devices", action="store_true",
                     help="Allow multiple devices on RS-485 bus (baudrate <= 38400)")

    p.add_argument("-v", "--verbose", action="store_true",
                   help="Show register dump on startup")
    p.add_argument("--debug-requests", action="store_true",
                   help="Log received Modbus requests at DEBUG level (pymodbus only)")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"],
                   help="Log level (default: INFO)")

    return p


def main() -> None:
    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if sys.stderr.encoding and sys.stderr.encoding.lower() not in ("utf-8", "utf8"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args()

    logging.basicConfig(
        level=args.log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.debug_requests:
        logging.getLogger("pymodbus").setLevel(logging.DEBUG)

    log.info("Loading YAML config from %s", args.yaml)
    config: dict | None = None
    try:
        config = yaml.safe_load(Path(args.yaml).read_text(encoding="utf-8"))
    except OSError as e:
        parser.error(str(e))
    except yaml.YAMLError as e:
        parser.error(f"YAML parse error in {args.yaml}: {e}")
    if not isinstance(config, dict):
        parser.error(f"{args.yaml}: expected a YAML mapping at the top level")

    if args.verbose:
        _show_registers(config)

    devices = build_sim_devices(config)

    try:
        if args.mode == "tcp":
            asyncio.run(run_tcp(devices, args.host, args.port))
        else:
            framer = FramerType.ASCII if args.rtu_framer == "ascii" else FramerType.RTU
            asyncio.run(
                run_rtu(
                    devices,
                    port=args.serial_port,
                    baudrate=args.baudrate,
                    bytesize=args.bytesize,
                    parity=args.parity,
                    stopbits=args.stopbits,
                    timeout=args.timeout,
                    framer=framer,
                    handle_local_echo=args.handle_local_echo,
                    reconnect_delay=args.reconnect_delay,
                    allow_multiple_devices=args.allow_multiple_devices,
                )
            )
    except KeyboardInterrupt:
        log.info("Server stopped.")


if __name__ == "__main__":
    main()
