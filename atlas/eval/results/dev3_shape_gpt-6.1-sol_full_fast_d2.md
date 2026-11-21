# dev3 reuse by task shape, gpt-6.1-sol

batch 4; phase wall time (this invocation): D 91 s

| phase | n | pass | false accepts | abstain | exact / shape / write | calls/task | $/task | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|---|---|---|
| D repeat | 40 | 34/40 | 0 | 6 | 17 / 1 / 4 | 0.34 | 0.0033 | 1.0 | 7.0 | 7.0 |

Mean seconds per process step, by phase and reuse path (exec = script process wall time, of which browser_run is time inside the browser):

| phase | path | n | reuse_lookup | match_llm | map_context | write_llm | exec | browser_run | verify_llm | store | other | total |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| D | exact | 17 | 0.00 | - | - | - | 1.72 | 1.72 | - | 0.01 | 0.01 | 1.73 |
| D | exact_http | 16 | 0.00 | - | - | - | - | - | - | 0.01 | 0.01 | 0.65 |
| D | none | 2 | - | - | - | - | - | - | - | - | 0.00 | 0.00 |
| D | shape | 1 | 0.00 | - | - | - | 4.14 | 3.45 | 2.78 | 0.01 | 0.04 | 6.97 |
| D | write | 4 | 0.01 | - | 0.03 | 32.37 | 26.17 | 25.64 | - | - | 0.12 | 58.70 |
