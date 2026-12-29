"""Measure the Runtime with simulated S7 and Modbus TCP devices whose values change ten times a second.

    .venv/bin/python tools/load_test.py                             10,000 variables at 250 ms
    .venv/bin/python tools/load_test.py --logged 10000 --seconds 40 and all of them logged every second

Everything runs in this computer and in a temporary folder: the results say what abSCADA can do here,
not what a plant network or a real PLC will give. Close other programs before trusting them.
Prints one JSON line with percentiles in milliseconds.
"""
import argparse
import json
import multiprocessing
import os
import socket
import sqlite3
import struct
import sys
import tempfile
import time
from pathlib import Path

try:
    import resource
except ImportError:   # Windows
    resource = None

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
HOST = "127.0.0.1"
WARM_UP = 3   # seconds left out of the periods


def free_port():
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return probe.getsockname()[1]


def devices(pipe, count):
    """Variable ``i`` of each device holds ``phase * 5000 + i``: a value of another one is noticed."""
    from pyModbusTCP.server import DataBank, ModbusServer
    from plc_simulators.s7 import s7_server
    from snap7.type import SrvArea
    bank = DataBank()
    modbus = ModbusServer(host=HOST, port=free_port(), data_bank=bank, no_block=True)
    modbus.start()
    images = [list(range(phase * 5000, phase * 5000 + count)) for phase in range(6)]
    packed = [struct.pack(f">{count}h", *image) for image in images]
    memory = bytearray(packed[0])
    s7 = s7_server()
    s7.host, port = HOST, free_port()
    s7.register_area(SrvArea.DB, 1, memory)
    s7.start(tcp_port=port)
    pipe.send((port, modbus.port))
    tick, start = 0, time.monotonic()
    while not pipe.poll(max(0, start + tick * 0.1 - time.monotonic())):
        memory[:] = packed[tick % 6]
        bank.set_holding_registers(0, images[tick % 6])
        tick += 1
    s7.stop(); s7.destroy(); modbus.stop()


def percentiles(values):
    values = sorted(values)
    pick = lambda q: round(values[min(len(values) - 1, int(len(values) * q))], 1)
    return dict(n=len(values), p50=pick(.5), p95=pick(.95), max=pick(1)) if values else None


def gaps(times):
    times = [t for t in times if t >= WARM_UP]
    return percentiles([(b - a) * 1000 for a, b in zip(times, times[1:])])


def measure(args, folder, ports):
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication
    from abscada.project import Project
    from abscada.qt_memory import InterfaceCollector
    from abscada.runtime_window import RuntimeWindow
    from abscada.storage import database_path
    app = QApplication([])
    InterfaceCollector(app)
    count = args.variables // 2
    connections = [dict(id="s7", protocol="s7", host=HOST, port=ports[0], rack=0, slot=1, poll_ms=args.poll),
                   dict(id="modbus", protocol="modbus_tcp", host=HOST, port=ports[1], unit_id=1, poll_ms=args.poll)]
    addresses = (lambda i: f"%DB1.DBW{i * 2}", lambda i: dict(area="holding_registers", encoding="int16", offset=i))
    variables = [dict(name=f"{connection['id']}_{i}", type="int", initial=0, writable=False,
                      binding=dict(connection=connection["id"], address=address(i)))
                 for i in range(count) for connection, address in zip(connections, addresses)]
    names = [v["name"] for v in variables]
    elements = [dict(id=f"v{i}", kind="text", x=i % 10 * 120, y=i // 10 * 60, w=119, h=58, text="V", tag=name)
                for i, name in enumerate(names[:args.visible])]
    project = Project(folder / "load", dict(schema_version=1, name="Load", startup_screen="main"), {}, variables, connections,
                      {"main": dict(width=1200, height=600, background="#ffffff", elements=elements)}, {})
    if args.logged:
        project.historian = dict(retention_days=7, files=[dict(id="load", name="Load", interval_ms=1000, variables=names[:args.logged])])
    window = RuntimeWindow(project)
    window.resize(1200, 650)
    window.show()
    runtime, pulse, refresh, checks = window.runtime, [], [], []
    start, cpu = time.monotonic(), time.process_time()
    elapsed = lambda: time.monotonic() - start
    window.timer.timeout.connect(lambda: refresh.append(elapsed()))

    def check():
        samples = runtime.snapshot()
        checks.append((sum(s.quality == "good" for s in samples.values()),
                       sum(samples[name].value % 5000 != i // 2 for i, name in enumerate(names)) if elapsed() > WARM_UP else 0))
    timers = []
    for interval, action in ((20, lambda: pulse.append(elapsed())), (1000, check), (args.seconds * 1000, lambda: app.exit(0))):
        timer = QTimer(); timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.timeout.connect(action); timer.start(interval); timers.append(timer)
    window.start()
    app.exec()
    seconds, cpu = elapsed(), time.process_time() - cpu
    check()
    keep = ("requests", "cycle_p95_ms", "cycle_max_ms", "period_p50_ms", "period_p95_ms", "period_max_ms", "overruns", "reconnects")
    result = dict(config=vars(args), cpu_percent=round(100 * cpu / seconds), memory_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024 if resource else None,
                  connections={cid: {k: d.get(k) for k in keep} for cid, d in runtime.diagnostics().items()},
                  interface_20ms=gaps(pulse), refresh=gaps(refresh), good_at_the_end=checks[-1][0], values_of_another=sum(c[1] for c in checks))
    operations = runtime.operations.diagnostics() if runtime.operations else {}
    window.close()
    runtime.stop()
    if args.logged:
        rows = []
        for file in sorted((database_path(project).parent / "records" / "load").glob("*.sqlite3")):
            connection = sqlite3.connect(file)
            rows += connection.execute("SELECT recorded_at,count(*),sum(quality='good') FROM samples GROUP BY recorded_at ORDER BY recorded_at").fetchall()
            connection.close()
        result["logging"] = dict(cycles=len(rows), rows=sum(r[1] for r in rows), good=sum(r[2] for r in rows),
                                 period=percentiles([(b[0] - a[0]) * 1000 for a, b in zip(rows, rows[1:])]), runtime=operations)
    print(json.dumps(result, default=str))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--variables", type=int, default=10000, help="half S7, half Modbus TCP (10,000 at most)")
    parser.add_argument("--poll", type=int, default=250, help="period of both connections in ms")
    parser.add_argument("--logged", type=int, default=0, help="variables logged every second")
    parser.add_argument("--visible", type=int, default=100, help="texts on the screen")
    parser.add_argument("--seconds", type=int, default=30)
    args = parser.parse_args()
    if not 2 <= args.variables <= 10000 or args.logged > args.variables:
        parser.error("between 2 and 10,000 variables, and no more logged than there are")
    with tempfile.TemporaryDirectory() as folder:
        os.environ.update(HOME=folder, XDG_CONFIG_HOME=folder)
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        context = multiprocessing.get_context("spawn")
        ours, theirs = context.Pipe()
        process = context.Process(target=devices, args=(theirs, args.variables // 2), daemon=True)
        process.start()
        try:
            if not ours.poll(20):
                raise SystemExit("The simulated devices did not start")
            measure(args, Path(folder), ours.recv())
        finally:
            ours.send(True)
            process.join(5)


if __name__ == "__main__":
    main()
