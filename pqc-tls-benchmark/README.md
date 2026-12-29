# pqc-tls-benchmark

> Optional extra, not part of the course deliverables.

What does it cost to switch PostgreSQL TLS key exchange from `X25519` to the post-quantum hybrid
`X25519MLKEM768`, for short-lived connections versus pooled ones?

## Short answer

| Scenario | Added p50 latency | Relative |
|---|---|---|
| New connection per operation | **+0.3 to +0.4 ms** on a ~9 ms connection | ~3-4% |
| Pooled connection | not distinguishable from zero | - |

The cost is paid once per handshake, so a pool removes it from the query path.
These figures come from one laptop with a near-zero-latency network; see [Limitations](#limitations).

## Run it

Requires Docker with Compose. Nothing is published to the host; the password and the self-signed
certificate are throwaway values for this local stack.

```bash
docker compose build
docker compose run --rm bench python3 -m pytest -q -p no:cacheprovider tests
docker compose run --rm bench python3 benchmark.py --control   # A/A noise floor
docker compose run --rm bench                                  # X25519 vs X25519MLKEM768
docker compose down -v
```

Each full run takes about 4 minutes and writes `results/results.json` (or `results/control.json`).

## Stack

PostgreSQL **18**, not 17: the `ssl_groups` setting does not exist in 17, which only has
`ssl_ecdh_curve`. Both server and client run OpenSSL 3.5.10 in containers.
Versions: PostgreSQL 18.7, libpq 19.0, psycopg 3.2.6.

## Method

- **Server side:** `ALTER SYSTEM SET ssl_groups = '<group>'` plus reload.
- **Client side:** each measurement runs in its own process with an `OPENSSL_CONF` that restricts
  `Groups` to the same value. Without this, the client sends both key shares in every ClientHello and
  the X25519 baseline already pays for ML-KEM key generation.
- **Verification of the negotiated group:** `pg_stat_ssl` does not report it, so
  [`tls_inspect.py`](tls_inspect.py) relays a real libpq connection and parses the cleartext
  ClientHello and ServerHello. A worker aborts unless exactly the expected group was offered and
  negotiated, with no HelloRetryRequest. The probe is not part of the timed loop.
- **Short-lived:** TCP + TLS 1.3 + SCRAM-SHA-256 + backend start + `SELECT 1` + close, `verify-full`.
- **Pooled:** `psycopg_pool` with one connection; checkout + `SELECT 1`.
- **Sampling:** 80 rounds per group, alternating order; 50 connections or 500 pooled queries per
  round, after warm-up; sequential (concurrency 1).
- **Statistics:** median of paired per-round differences with a seeded bootstrap 95% CI.

## Results (2026-12-29)

Host: Intel i7-14700HX laptop on AC power, Docker Desktop (WSL2), 28 vCPUs.
Source: [`results/results.json`](results/results.json).

### Short-lived connections

| Metric | X25519 | X25519MLKEM768 | Delta [95% CI] |
|---|---:|---:|---:|
| Latency p50 (ms) | 9.366 | 9.885 | +0.369 [+0.207, +0.450] |
| Latency p95 (ms) | 10.920 | 11.949 | +0.307 [+0.103, +0.697] |
| Client CPU per op (ms) | 5.898 | 6.268 | +0.172 [+0.062, +0.283] |
| DB container CPU per op (ms) | 6.420 | 6.605 | -0.070 [-0.483, +0.573] |

### Pooled connection

| Metric | X25519 | X25519MLKEM768 | Delta [95% CI] |
|---|---:|---:|---:|
| Latency p50 (ms) | 0.191 | 0.196 | +0.003 [-0.003, +0.014] |
| Latency p95 (ms) | 0.347 | 0.372 | +0.010 [-0.011, +0.027] |
| Client CPU per op (ms) | 0.148 | 0.154 | +0.003 [-0.008, +0.013] |
| DB container CPU per op (ms) | 0.070 | 0.075 | +0.005 [-0.002, +0.011] |

The `Delta` column is the median of per-round differences, so it is not exactly the difference
between the two medians shown.

### Reproducibility (short-lived, p50 delta in ms)

| Comparison | Run 1 | Replica |
|---|---:|---:|
| X25519 vs X25519MLKEM768 | +0.369 [+0.207, +0.450] | +0.308 [+0.172, +0.405] |
| X25519 vs X25519 (control) | -0.142 [-0.398, +0.101] | +0.076 [-0.139, +0.193] |

The control bounds the noise: effects below roughly 0.2-0.4 ms are at the limit of this setup, so
read the overhead as "a few tenths of a millisecond", not as a precise figure. Database CPU per
operation is too noisy here to show a difference.

An earlier design with 20 long rounds was discarded: baseline latency drifted between runs
(9.6 to 12.2 ms) and the sign of the delta flipped. Short interleaved rounds fixed it.

### Handshake size (bytes, handshake message only)

| Group | ClientHello | ServerHello |
|---|---:|---:|
| X25519 | 249 | 122 |
| X25519MLKEM768 | 1425 | 1210 |

### Raw primitive cost, for reference

`openssl speed -kem-algorithms X25519 X25519MLKEM768`, microseconds per operation:

| Algorithm | keygen (client) | encaps (server) | decaps (client) |
|---|---:|---:|---:|
| X25519 | 45 | 107 | 50 |
| X25519MLKEM768 | 106 | 136 | 111 |

The primitives add about 0.15 ms per handshake (0.12 client, 0.03 server). The measured p50 delta is
about twice that; the source of the remainder was not investigated.

## Limitations

- Client and server share one host over a Docker bridge. The extra ~2.3 KB per handshake can cost
  more on real networks, especially with loss or a small MTU.
- No concurrency or saturation test, so no statement about maximum connections per second.
- Client-side pool only; PgBouncer and other server-side poolers were not measured.
- Only the key exchange is post-quantum. The certificate is classical ECDSA P-256.
