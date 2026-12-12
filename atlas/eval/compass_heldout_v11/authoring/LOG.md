# How the v11 set was made (UTC)

| Part | Author wrote | File handed in (sha256) | Key check | Settled |
|---|---|---|---|---|
| A | 10:31 to 11:37 | `e97cf4d8…` | 7 of 7 fine | |
| B | 10:31 to 11:44 | `32fb9827…` | 4 of 7 fine | B2 reworded question clarified, B5 accepts one more valid address, B4 dropped. Now `5655eba5…` |
| C | 10:31 to 11:49 | `3dd17a15…` | 7 of 7 fine | |
| D | 10:31 to 12:01 | `f5bc2dee…` | 5 of 7 fine | D1 needs fewer pages, D4 dropped. Now `cd1f5fa0…` |
| E | 10:31 to 12:02 | `4d288a50…` | 7 of 7 fine | |

- The engine was frozen and on GitHub at 10:29:31. Authors, checkers and settlers are separate agents (Devin, SWE-2.1). Their logged
  tool calls name only the brief folder, the authors' folders and the checkers' folders.
- The checkers found no wrong value in any of the 35 base and 35 sibling keys.
- Two plain families were dropped, B4 (page blocked to automated browsers) and D4 (data changes within days), so the set is 12 hard,
  16 plain and 2 absent instead of 11, 17 and 2.
- C5, D5 and E5 were left over: the pick takes families in a fixed order and stops at 30. Difficulty played no part.
- One grader repair before the lock, for every arm: a correct value in the hundreds of millions with two decimals was read as unrounded.
- No author tagged a page that shows a placeholder before the real value, so v11 does not test that.
