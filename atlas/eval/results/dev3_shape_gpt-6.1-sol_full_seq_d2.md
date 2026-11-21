# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): D 370 s

| phase | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| D repeat | 40 | 34/40 | 0 | 6 | 23 / 1 / 4 | 0.33 | 0.0032 | 1.1 | 9.2 | 7.4 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| D | exact | 23 | 0.00 | - | - | - | 1.92 | 1.89 | - | 0.01 | 0.01 | 1.96 |
| D | exact_http | 10 | 0.00 | - | - | - | - | - | - | 0.01 | 0.02 | 0.82 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| D | shape | 1 | 0.01 | - | - | - | 2.11 | 2.11 | 2.96 | 0.01 | 0.07 | 5.17 |
| D | write | 4 | 0.00 | - | 0.03 | 29.92 | 47.45 | 24.77 | - | - | 0.20 | 77.61 |
