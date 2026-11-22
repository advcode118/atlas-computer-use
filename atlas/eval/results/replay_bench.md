# Replay speed, dev3 (0 model calls)

| config | rows | pass | needs model | served by HTTP | median s | mean s | p90 s |
|---|---|---|---|---|---|---|---|
| cold_media | 70 | 70/70 | 4 | 0 | 2.20 | 4.07 | 6.72 |
| cold | 70 | 70/70 | 4 | 0 | 2.09 | 2.91 | 5.30 |
| warm | 70 | 70/70 | 4 | 0 | 0.94 | 1.68 | 3.61 |
| warm_http | 70 | 70/70 | 4 | 20 | 0.73 | 1.61 | 3.58 |

| config | same answer as cold_media | same grade as cold_media |
|---|---|---|
| cold_media | 74/74 | 74/74 |
| cold | 74/74 | 74/74 |
| warm | 74/74 | 74/74 |
| warm_http | 74/74 | 74/74 |
