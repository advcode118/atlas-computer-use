# dev3 reuse by task shape, gpt-6.1-sol

sequential; phase wall time (this invocation): A 1040 s, B 588 s, C 645 s, D 357 s

| phase | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| A original | 40 | 33/40 | 0 | 7 | 0 / 0 / 38 | 2.62 | 0.0151 | 16.7 | 26.0 | 50.6 |
| B reworded | 38 | 35/38 | 0 | 3 | 0 / 32 / 6 | 2.24 | 0.0083 | 8.0 | 15.5 | 23.5 |
| C new_value | 33 | 30/33 | 0 | 3 | 0 / 15 / 18 | 2.21 | 0.0162 | 9.9 | 19.5 | 57.9 |
| D repeat | 40 | 34/40 | 0 | 6 | 30 / 2 / 6 | 0.53 | 0.0049 | 1.6 | 8.9 | 23.2 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| A | write | 38 | 0.00 | 2.67 | 0.03 | 14.94 | 9.32 | 9.30 | 2.68 | 0.01 | 0.15 | 27.34 |
| B | shape | 32 | 0.01 | 2.87 | - | - | 1.78 | 1.78 | 2.91 | 0.02 | 0.14 | 7.72 |
| B | write | 6 | 0.01 | 3.14 | 0.03 | 23.60 | 29.71 | 29.71 | 3.10 | 0.02 | 0.27 | 56.75 |
| C | shape | 15 | 0.01 | 2.50 | - | - | 1.76 | 1.76 | 2.74 | 0.01 | 0.08 | 5.26 |
| C | write | 18 | 0.00 | 2.78 | 0.03 | 13.45 | 13.51 | 13.51 | 2.65 | 0.02 | 0.20 | 31.44 |
| D | exact | 30 | 0.00 | - | - | - | 1.63 | 1.63 | - | 0.01 | 0.01 | 1.66 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| D | shape | 2 | 0.11 | 2.74 | - | - | 2.27 | 2.22 | 2.77 | 0.01 | 0.22 | 6.75 |
| D | write | 6 | 0.01 | 3.93 | 0.03 | 21.58 | 24.62 | 9.49 | 3.16 | 0.01 | 0.21 | 48.82 |
