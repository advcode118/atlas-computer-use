# dev3 reuse by task shape, gpt-6.1-sol

| phase | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| A original | 40 | 33/40 | 0 | 7 | 0 / 0 / 36 | 2.62 | 0.0230 | 20.5 | 29.2 | 55.7 |
| D repeat | 40 | 36/40 | 0 | 4 | 31 / 0 / 6 | 0.62 | 0.0044 | 2.7 | 9.5 | 25.1 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | none | 4 | 0.00 | 3.89 | 0.02 | 40.85 | - | - | - | - | 0.04 | 21.45 |
| A | write | 36 | 0.00 | 2.71 | 0.02 | 16.34 | 9.77 | 9.44 | 3.57 | 0.01 | 0.06 | 30.01 |
| D | exact | 31 | 0.00 | - | - | - | 4.02 | 3.79 | - | 0.01 | 0.00 | 4.04 |
| D | none | 3 | 0.00 | 3.48 | 0.02 | 50.95 | - | - | - | - | 0.03 | 18.18 |
| D | write | 6 | 0.00 | 2.59 | 0.02 | 23.07 | 5.49 | 4.98 | 3.42 | 0.01 | 0.08 | 33.25 |
