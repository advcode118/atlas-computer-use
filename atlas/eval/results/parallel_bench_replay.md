# parallel bench, replay

| arm | round | tasks | wall s (whole set) | per-task median s | mean s | p90 s | pass | false accepts | calls | $ | exact / shape / write |
|---|---|---|---|---|---|---|---|---|---|---|---|
| seq | 0 | 106 | 337.6 | 1.02 | 3.18 | 3.65 | 94/106 | 0 | 0 | 0.0000 | 94 / 0 / 0 |
| par | 0 | 106 | 112.3 | 1.03 | 3.16 | 4.01 | 94/106 | 0 | 0 | 0.0000 | 94 / 0 / 0 |
| par | 1 | 106 | 111.8 | 1.04 | 3.16 | 3.41 | 94/106 | 0 | 0 | 0.0000 | 94 / 0 / 0 |
| seq | 1 | 106 | 334.2 | 1.26 | 3.15 | 3.73 | 94/106 | 0 | 0 | 0.0000 | 94 / 0 / 0 |

par vs seq, same task and round: same answer 212/212, same grade 212/212
