# parallel bench, paid

| arm | round | tasks | wall s (whole set) | per-task median s | mean s | p90 s | pass | false accepts | calls | $ | exact / shape / write |
|---|---|---|---|---|---|---|---|---|---|---|---|
| par | 0 | 16 | 31.9 | 5.36 | 6.09 | 11.37 | 16/16 | 0 | 22.999 | 0.0367 | 0 / 14 / 2 |
| seq | 0 | 16 | 88.3 | 4.61 | 5.52 | 12.26 | 16/16 | 0 | 27 | 0.0575 | 0 / 14 / 2 |

par vs seq, same task and round: same answer 16/16, same grade 16/16
