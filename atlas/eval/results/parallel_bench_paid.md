# parallel bench, paid

| arm | round | tasks | wall s (whole set) | per-task median s | mean s | p90 s | pass | false accepts | calls | $ | exact / shape / write |
|---|---|---|---|---|---|---|---|---|---|---|---|
| par | 0 | 16 | 31.2 | 5.80 | 6.02 | 11.35 | 16/16 | 0 | 27 | 0.1443 | 0 / 14 / 2 |
| seq | 0 | 16 | 91.9 | 5.50 | 5.74 | 12.26 | 16/16 | 0 | 27 | 0.0501 | 0 / 14 / 2 |

par vs seq, same task and round: same answer 16/16, same grade 16/16
