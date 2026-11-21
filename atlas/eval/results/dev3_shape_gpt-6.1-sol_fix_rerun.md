# dev3 reuse by task shape, gpt-6.1-sol

batch 4; phase wall time (this invocation): A 51 s, B 50 s, C 131 s, D 47 s

Pass counts only tasks the site let us attempt: rows that failed because the site was down or challenged us (external) are left out of n. Every other failure is ours.

| phase | n (ours) | pass | ours failed | external | false accepts | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A original | 3 | 3/3 | 0 | 4 | 0 | 0 / 0 / 5 | 1.14 | 0.0098 | 14.4 | 18.5 | 26.7 |
| B reworded | 3 | 3/3 | 0 | 2 | 0 | 0 / 3 / 2 | 1.60 | 0.0080 | 6.3 | 15.2 | 50.0 |
| C new_value | 2 | 1/2 | 1 | 2 | 0 | 0 / 0 / 4 | 2.25 | 0.0198 | 35.8 | 52.3 | 127.5 |
| D repeat | 3 | 3/3 | 0 | 4 | 0 | 2 / 1 / 2 | 0.57 | 0.0024 | 6.8 | 11.7 | 10.7 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 4.03 |
| A | write | 5 | 0.01 | - | 0.03 | 13.87 | 8.36 | 8.07 | 2.75 | 0.02 | 0.39 | 24.32 |
| B | shape | 3 | 0.01 | - | - | - | 2.93 | 2.93 | 2.74 | 0.01 | 0.06 | 5.75 |
| B | write | 2 | 0.02 | - | 0.06 | 13.77 | 15.40 | 15.39 | - | - | 0.11 | 29.37 |
| C | write | 4 | 0.02 | - | 0.04 | 18.58 | 32.67 | 32.46 | 2.54 | 0.02 | 0.35 | 52.30 |
| D | exact | 2 | 0.01 | - | - | - | 2.73 | 2.72 | - | 0.01 | 0.01 | 2.76 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 4.33 |
| D | shape | 1 | 0.02 | - | - | - | 6.91 | 6.91 | 2.81 | 0.01 | 0.10 | 9.86 |
| D | write | 2 | 0.01 | - | 0.08 | 12.73 | 15.37 | 15.37 | - | - | 0.73 | 28.91 |
