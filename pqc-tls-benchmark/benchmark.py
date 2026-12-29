"""Cost of ssl_groups = X25519MLKEM768 vs X25519: short-lived vs pooled connections.

The orchestrator switches the server group and runs each measurement in a worker
process whose OPENSSL_CONF restricts the client to the same group. Without that,
libpq would send both key shares in every ClientHello and the X25519 baseline
would already pay for ML-KEM key generation.
"""

import argparse
import json
import logging
import os
import platform
import ssl
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Callable

import psycopg
from psycopg_pool import ConnectionPool

from stats import compare, percentile
from tls_inspect import GROUP_NAMES, Handshake, parse_handshake, relay

BASELINE, CANDIDATE = "X25519", "X25519MLKEM768"
GROUPS = (BASELINE, CANDIDATE)
MODES = ("short", "pooled")
HOST, PORT = "db", 5432
CONNINFO = (
    f"host={HOST} user=postgres dbname=postgres sslmode=verify-full "
    "sslrootcert=/certs/server.crt ssl_min_protocol_version=TLSv1.3 connect_timeout=10"
)
OPENSSL_CONF = """openssl_conf = init
[init]
ssl_conf = ssl
[ssl]
system_default = tls
[tls]
Groups = {group}
MinProtocol = TLSv1.3
"""
CGROUP_CPU = "SELECT pg_read_file('/sys/fs/cgroup/cpu.stat')"
log = logging.getLogger("benchmark")


def probe() -> Handshake:
    """Open a real libpq connection through the relay and parse its handshake."""
    with relay(HOST, PORT) as (port, sent, received):
        with psycopg.connect(f"{CONNINFO} hostaddr=127.0.0.1 port={port}") as conn:
            conn.execute("SELECT 1").fetchone()
    return parse_handshake(bytes(sent), bytes(received))


def verify(group: str) -> Handshake:
    handshake = probe()
    offered = [GROUP_NAMES.get(g, hex(g)) for g in handshake.offered]
    negotiated = GROUP_NAMES.get(handshake.negotiated, hex(handshake.negotiated))
    if negotiated != group or offered != [group] or handshake.hello_retry:
        raise RuntimeError(
            f"expected {group}: offered={offered} negotiated={negotiated} "
            f"hello_retry={handshake.hello_retry}"
        )
    return handshake


def server_cpu_us(admin: psycopg.Connection) -> int:
    """Cumulative CPU time of the database container (cgroup v2)."""
    stat = admin.execute(CGROUP_CPU).fetchone()[0]
    return int(dict(line.split() for line in stat.splitlines())["usage_usec"])


def timed(operation: Callable[[], None], iterations: int, warmup: int) -> dict:
    for _ in range(warmup):
        operation()
    with psycopg.connect(CONNINFO, autocommit=True) as admin:
        server_start, client_start = server_cpu_us(admin), time.process_time_ns()
        latencies = []
        for _ in range(iterations):
            start = time.perf_counter_ns()
            operation()
            latencies.append((time.perf_counter_ns() - start) / 1e6)
        client_cpu = (time.process_time_ns() - client_start) / 1e6
        server_cpu = (server_cpu_us(admin) - server_start) / 1e3
    return {
        "latency_ms": latencies,
        "client_cpu_ms": client_cpu / iterations,
        "server_cpu_ms": server_cpu / iterations,
    }


def run_short(iterations: int, warmup: int) -> dict:
    def operation() -> None:
        with psycopg.connect(CONNINFO, autocommit=True) as conn:
            conn.execute("SELECT 1").fetchone()

    return timed(operation, iterations, warmup)


def run_pooled(iterations: int, warmup: int) -> dict:
    with ConnectionPool(CONNINFO, min_size=1, max_size=1, kwargs={"autocommit": True}) as pool:
        pool.wait()

        def operation() -> None:
            with pool.connection() as conn:
                conn.execute("SELECT 1").fetchone()

        return timed(operation, iterations, warmup)


def worker(group: str, mode: str, iterations: int, warmup: int) -> None:
    handshake = verify(group)
    runner = run_short if mode == "short" else run_pooled
    result = runner(iterations, warmup)
    result["client_hello_bytes"] = handshake.client_hello_bytes
    result["server_hello_bytes"] = handshake.server_hello_bytes
    json.dump(result, sys.stdout)


def set_server_group(group: str) -> None:
    if group not in GROUPS:
        raise ValueError(f"unsupported group {group!r}")
    with psycopg.connect(CONNINFO, autocommit=True) as admin:
        admin.execute(f"ALTER SYSTEM SET ssl_groups = '{group}'")
        admin.execute("SELECT pg_reload_conf()")
    for _ in range(50):
        with psycopg.connect(CONNINFO) as conn:
            if conn.execute("SHOW ssl_groups").fetchone()[0] == group:
                return
        time.sleep(0.1)
    raise RuntimeError(f"server did not apply ssl_groups = {group}")


def spawn_worker(group: str, mode: str, iterations: int, warmup: int, conf_dir: Path) -> dict:
    conf = conf_dir / f"{group}.cnf"
    conf.write_text(OPENSSL_CONF.format(group=group), encoding="ascii")
    command = [sys.executable, __file__, "--worker", group, mode, str(iterations), str(warmup)]
    done = subprocess.run(
        command, env={**os.environ, "OPENSSL_CONF": str(conf)},
        capture_output=True, text=True, timeout=900,
    )
    if done.returncode != 0:
        raise RuntimeError(f"worker {group}/{mode} failed:\n{done.stderr}")
    return json.loads(done.stdout)


def measure(arms: tuple[str, str], rounds: int, short_iterations: int,
            pooled_iterations: int) -> dict:
    """Runs are keyed by (arm index, mode) so that a control may repeat a group."""
    iterations = {"short": short_iterations, "pooled": pooled_iterations}
    runs = {(arm, mode): [] for arm in range(len(arms)) for mode in MODES}
    with tempfile.TemporaryDirectory() as conf_dir:
        for index in range(rounds):
            order = (0, 1) if index % 2 == 0 else (1, 0)  # cancels drift
            for arm in order:
                group = arms[arm]
                set_server_group(group)
                for mode in MODES:
                    count = iterations[mode]
                    result = spawn_worker(group, mode, count, max(20, count // 20), Path(conf_dir))
                    runs[arm, mode].append(result)
                    log.info("round %d/%d %s %s p50=%.3f ms", index + 1, rounds, group, mode,
                             median(result["latency_ms"]))
    return runs


def summarize(runs: dict, arms: tuple[str, str]) -> dict:
    summary = {}
    for mode in MODES:
        metrics = {
            "latency_p50_ms": lambda r: median(r["latency_ms"]),
            "latency_p95_ms": lambda r: percentile(r["latency_ms"], 95),
            "client_cpu_ms": lambda r: r["client_cpu_ms"],
            "server_cpu_ms": lambda r: r["server_cpu_ms"],
        }
        summary[mode] = {
            name: vars(compare(*([extract(r) for r in runs[arm, mode]] for arm in range(len(arms)))))
            for name, extract in metrics.items()
        }
    summary["handshake_bytes"] = {
        group: {k: runs[arm, "short"][0][k] for k in ("client_hello_bytes", "server_hello_bytes")}
        for arm, group in enumerate(arms)
    }
    return summary


def render(report: dict) -> str:
    labels = {
        "latency_p50_ms": "Latency p50 (ms)",
        "latency_p95_ms": "Latency p95 (ms)",
        "client_cpu_ms": "Client CPU per op (ms)",
        "server_cpu_ms": "DB container CPU per op (ms)",
    }
    first, second = report["arms"]
    lines = []
    for mode, title in (("short", "Short-lived connections (connect + SELECT 1 + close)"),
                        ("pooled", "Pooled connection (checkout + SELECT 1)")):
        lines += [f"### {title}", "",
                  f"| Metric | {first} | {second} | Delta [95% CI] | Delta % |",
                  "|---|---:|---:|---:|---:|"]
        for key, label in labels.items():
            c = report["summary"][mode][key]
            lines.append(
                f"| {label} | {c['baseline']:.3f} | {c['candidate']:.3f} | "
                f"{c['delta']:+.3f} [{c['low']:+.3f}, {c['high']:+.3f}] | {c['percent']:+.1f}% |"
            )
        lines.append("")
    lines += ["### Handshake size on the wire (bytes, handshake message only)", "",
              "| Group | ClientHello | ServerHello |", "|---|---:|---:|"]
    for group, sizes in report["summary"]["handshake_bytes"].items():
        lines.append(f"| {group} | {sizes['client_hello_bytes']} | {sizes['server_hello_bytes']} |")
    return "\n".join(lines) + "\n"


def environment() -> dict:
    with psycopg.connect(CONNINFO) as conn:
        server = conn.execute("SHOW server_version").fetchone()[0]
    return {
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "postgresql": server,
        "client_openssl": ssl.OPENSSL_VERSION,
        "psycopg": psycopg.__version__,
        "libpq": psycopg.pq.version(),
        "cpus": os.cpu_count(),
        "kernel": platform.release(),
    }


def positive(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return value


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        stream=sys.stderr)
    if sys.argv[1:2] == ["--worker"]:
        group, mode, iterations, warmup = sys.argv[2:6]
        worker(group, mode, int(iterations), int(warmup))
        return
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rounds", type=positive, default=80)
    parser.add_argument("--short-iterations", type=positive, default=50)
    parser.add_argument("--pooled-iterations", type=positive, default=500)
    parser.add_argument("--control", action="store_true",
                        help=f"A/A run ({BASELINE} vs {BASELINE}) to measure the noise floor")
    args = parser.parse_args()
    arms = (BASELINE, BASELINE if args.control else CANDIDATE)
    try:
        runs = measure(arms, args.rounds, args.short_iterations, args.pooled_iterations)
    finally:
        with psycopg.connect(CONNINFO, autocommit=True) as admin:
            admin.execute("ALTER SYSTEM RESET ssl_groups")
            admin.execute("SELECT pg_reload_conf()")
    report = {"environment": environment(), "parameters": vars(args), "arms": arms,
              "summary": summarize(runs, arms)}
    output = Path("results")
    output.mkdir(exist_ok=True)
    (output / ("control.json" if args.control else "results.json")).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(render(report))


if __name__ == "__main__":
    main()
