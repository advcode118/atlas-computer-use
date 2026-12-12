# Sandbox Live Replay Overhead Benchmark (6 Dec 2026)

Paired warm-worker live replay of 16 read-only dev3 saved scripts across 16 live sites (`0` model calls, `$0.00`).

| Mode | Pass | Median s | Mean s | p90 s | Same Answer vs OFF |
|---|---:|---:|---:|---:|---:|
| `ATLAS_SANDBOX=1` (Job Object + scrubbed env + parent egress proxy + audit hook) | 14/16 | 1.289 | 1.974 | 2.318 | 16/16 |
| `ATLAS_SANDBOX=0` (unsandboxed warm worker) | 14/16 | 0.992 | 1.871 | 2.309 | — |

- **Steady-state median overhead:** `+297.0 ms`
- **Steady-state mean overhead:** `+103.0 ms`
- **Exact answer agreement:** `16/16` (pass agreement `16/16`)

| Site | ON s | OFF s | Delta ms | ON ok | OFF ok |
|---|---:|---:|---:|---|---|
| `archlinux.org` | 1.909 | 1.878 | +31.0 | True | True |
| `babeljs.io` | 0.740 | 0.745 | -5.0 | True | True |
| `books.toscrape.com` | 1.240 | 0.917 | +323.0 | True | True |
| `commonmark.org` | 1.008 | 0.785 | +223.0 | False | False |
| `dev.mysql.com` | 1.338 | 0.623 | +715.0 | True | True |
| `devdocs.io` | 1.202 | 2.104 | -902.0 | False | False |
| `docs.godotengine.org` | 2.318 | 2.309 | +9.0 | True | True |
| `exiftool.org` | 0.964 | 0.746 | +218.0 | True | True |
| `expressjs.com` | 10.702 | 10.889 | -187.0 | True | True |
| `ffmpeg.org` | 1.497 | 1.362 | +135.0 | True | True |
| `fishshell.com` | 1.097 | 0.836 | +261.0 | True | True |
| `learn.microsoft.com` | 1.199 | 1.067 | +132.0 | True | True |
| `package.elm-lang.org` | 1.727 | 1.637 | +90.0 | True | True |
| `shakespeare.mit.edu` | 2.416 | 2.398 | +18.0 | True | True |
| `specifications.freedesktop.org` | 1.416 | 0.878 | +538.0 | True | True |
| `www.crummy.com` | 0.808 | 0.767 | +41.0 | True | True |
