# dev3 17-Day Saved-Script Drift Replay (6 Dec 2026)

Zero-LLM-call live replay of all 76 git-tracked model-written scripts from **19 Nov 2026** (17 days old) compared directly against their **26 Nov 2026** baseline in `timeout_bench.jsonl`.

- **Model calls:** `0` (`$0.00`)
- **Total replay wall time:** `166.5 s`
- **Baseline-passing scripts (26 Nov):** `70 / 76`
- **Still working today (6 Dec, 0 LLM calls):** **`69 / 70` (98.6%)**
  - Exact identical answer: `69 / 70`
  - Valid live answer (page value updated, e.g. newer package version): `0 / 70`
- **Broken (site drift / selector failure):** `1 / 70`
- **Broken (external / timeout / network):** `0 / 70`
- **Surviving script latency:** median `1.25 s`, mean `1.88 s`, p90 `2.37 s`

## Broken scripts (previously passed 26 Nov, failed 6 Dec)

| Category | Site | Script | Error |
|---|---|---|---|
| `broken_drift` | `hex.pm` | `use_the_hex_package_search_to_find_the_e_c91cdd09.py` | `RuntimeError: plug not found in search results` |

