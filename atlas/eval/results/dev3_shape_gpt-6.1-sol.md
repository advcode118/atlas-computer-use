# dev3 reuse by task shape, gpt-6.1-sol

| phase | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| A original | 40 | 36/40 | 0 | 4 | 0 / 0 / 38 | 2.52 | 0.0124 | 19.1 | 28.7 | 56.4 |
| B reworded | 38 | 37/38 | 0 | 1 | 0 / 32 / 6 | 2.18 | 0.0101 | 8.7 | 18.0 | 30.6 |
| C new_value | 33 | 32/33 | 0 | 1 | 0 / 16 / 17 | 2.64 | 0.0151 | 13.1 | 18.4 | 30.8 |
| D repeat | 40 | 36/40 | 0 | 4 | 33 / 2 / 3 | 0.35 | 0.0027 | 3.0 | 9.8 | 18.7 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| A | write | 38 | 0.00 | 2.67 | 0.02 | 16.18 | 9.86 | 9.52 | 3.54 | 0.02 | 0.06 | 30.20 |
| B | shape | 32 | 0.00 | 2.74 | - | - | 4.16 | 3.92 | 3.17 | 0.01 | 0.05 | 10.13 |
| B | write | 6 | 0.00 | 2.80 | 0.02 | 23.98 | 31.10 | 15.54 | 3.21 | 0.02 | 0.08 | 59.74 |
| C | shape | 16 | 0.00 | 2.82 | - | - | 4.44 | 4.21 | 3.01 | 0.01 | 0.05 | 10.34 |
| C | write | 17 | 0.00 | 3.11 | 0.02 | 13.01 | 6.49 | 6.08 | 3.38 | 0.02 | 0.08 | 25.91 |
| D | exact | 33 | 0.00 | - | - | - | 4.38 | 4.14 | - | 0.01 | 0.00 | 4.39 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| D | shape | 2 | 0.00 | 3.07 | - | - | 3.19 | 2.84 | 4.59 | 0.01 | 0.05 | 10.91 |
| D | write | 3 | 0.00 | 3.60 | 0.02 | 23.37 | 48.48 | 47.61 | 2.61 | 0.01 | 0.09 | 75.23 |
