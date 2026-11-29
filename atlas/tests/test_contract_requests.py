from atlas.contract import receipt_from_solve


def _out(**overrides):
    out = {"answer": None, "shots": 1, "errors": ["not verified"], "verified": False, "ok_run": False,
           "llm_calls": 0.0, "usd": 0.0, "latency_s": 0.0, "timing_s": {}}
    out.update(overrides)
    return out


def test_receipt_merges_request_logs_across_attempts_without_leaking_into_visited_urls():
    first = {"requests": [["post", "https://service.test/write", False, True]]}
    final = {
        "requests": [
            ["GET", "https://service.test/redirect", True, False],
            ["POST", "https://service.test/final-write", False, False],
        ],
        "visited_urls": ["https://service.test/landing"],
    }
    receipt = receipt_from_solve(
        {"task": "Inspect the service", "site": "service.test"},
        _out(attempts=[first, final], last_run=final),
    )

    assert receipt.evidence["requests"] == [
        {"method": "POST", "url": "https://service.test/write"},
        {"method": "GET", "url": "https://service.test/redirect"},
        {"method": "POST", "url": "https://service.test/final-write"},
    ]
    assert receipt.evidence["redirect_chain"] == ["https://service.test/redirect"]
    assert receipt.evidence["visited_urls"] == ["https://service.test/landing"]
    assert all("write" not in url for url in receipt.evidence["visited_urls"])


def test_receipt_prefers_an_explicit_redirect_chain():
    receipt = receipt_from_solve(
        {"task": "Inspect", "site": "service.test"},
        _out(last_run={
            "requests": [["GET", "https://service.test/navigation", True, False]],
            "redirect_chain": ["https://service.test/start", "https://service.test/final"],
        }),
    )
    assert receipt.evidence["redirect_chain"] == ["https://service.test/start", "https://service.test/final"]


def test_receipt_accepts_aggregate_request_logs_and_caps_them():
    requests = [["POST", f"https://service.test/write/{i}", False, False] for i in range(230)]
    receipt = receipt_from_solve(
        {"task": "Inspect", "site": "service.test"},
        _out(requests_all=requests),
    )
    got = receipt.evidence["requests"]
    assert len(got) == 200
    assert got[0] == {"method": "POST", "url": "https://service.test/write/0"}
    assert got[-1] == {"method": "POST", "url": "https://service.test/write/199"}
    assert all(set(entry) == {"method", "url"} for entry in got)
