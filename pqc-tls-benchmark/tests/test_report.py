from benchmark import BASELINE, CANDIDATE, render, summarize


def run(latency: float) -> dict:
    return {"latency_ms": [latency] * 3, "client_cpu_ms": latency, "server_cpu_ms": latency,
            "client_hello_bytes": 249, "server_hello_bytes": 122}


def runs(first: float, second: float) -> dict:
    return {(arm, mode): [run(value)] * 3
            for arm, value in enumerate((first, second)) for mode in ("short", "pooled")}


def test_summarize_compares_second_arm_against_first() -> None:
    summary = summarize(runs(10.0, 11.0), (BASELINE, CANDIDATE))
    assert summary["short"]["latency_p50_ms"]["delta"] == 1.0
    assert set(summary["handshake_bytes"]) == {BASELINE, CANDIDATE}


def test_control_run_keeps_both_arms_of_the_same_group() -> None:
    summary = summarize(runs(10.0, 12.0), (BASELINE, BASELINE))
    assert summary["pooled"]["latency_p50_ms"]["delta"] == 2.0
    text = render({"arms": [BASELINE, BASELINE], "summary": summary})
    assert f"| Metric | {BASELINE} | {BASELINE} |" in text
