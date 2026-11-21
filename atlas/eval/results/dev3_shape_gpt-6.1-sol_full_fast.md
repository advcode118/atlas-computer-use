# dev3 reuse by task shape, gpt-6.1-sol

batch 4; phase wall time (this invocation): A 301 s, B 161 s, C 184 s, D 149 s

| phase | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| A original | 40 | 34/40 | 0 | 6 | 0 / 0 / 38 | 2.52 | 0.0227 | 16.2 | 25.9 | 54.2 |
| B reworded | 38 | 34/38 | 0 | 4 | 0 / 34 / 4 | 1.89 | 0.0098 | 3.7 | 9.6 | 6.3 |
| C new_value | 33 | 29/33 | 0 | 4 | 0 / 16 / 17 | 2.12 | 0.0155 | 6.6 | 15.5 | 39.3 |
| D repeat | 40 | 34/40 | 0 | 6 | 31 / 1 / 6 | 0.44 | 0.0037 | 1.4 | 8.7 | 10.5 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| A | write | 38 | 0.00 | 2.58 | 0.03 | 14.22 | 10.11 | 7.66 | 2.57 | 0.01 | 0.13 | 27.28 |
| B | shape | 34 | 0.00 | - | - | - | 1.57 | 1.55 | 2.43 | 0.01 | 0.04 | 4.05 |
| B | write | 4 | 0.00 | - | 0.02 | 32.30 | 24.66 | 24.66 | - | - | 0.12 | 57.11 |
| C | shape | 16 | 0.01 | - | - | - | 1.81 | 1.80 | 2.78 | 0.01 | 0.07 | 4.67 |
| C | write | 17 | 0.00 | - | 0.03 | 14.31 | 8.95 | 8.94 | 2.71 | 0.01 | 0.12 | 25.66 |
| D | exact | 31 | 0.00 | - | - | - | 1.53 | 1.53 | - | 0.01 | 0.01 | 1.55 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| D | shape | 1 | 0.00 | - | - | - | 2.12 | 2.12 | 2.78 | 0.01 | 0.04 | 4.95 |
| D | write | 6 | 0.01 | - | 0.03 | 24.24 | 24.02 | 24.01 | 2.73 | 0.01 | 0.12 | 49.33 |
