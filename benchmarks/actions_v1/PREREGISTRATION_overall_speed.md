# Overall speed (PR #447) against 1.3.0: rules written before the run

- **Versions:** release `v1.3.0` (`ad867ede`) and this branch at `8b20e180`. Nothing in Compass changes between this note and the run.
- **Sites:** the 84 task families of sets 20 to 27 and hard set 1 that were never used to tune the branch, in the random order of seed 447.
  Families 1 to 9 were spent on an earlier run (1.03x) and then used to find what was slow. This run takes family 10 onward, in order, until the
  money is used (about 16 families). None of them has been opened with this branch.
- **Tasks:** three for each family: a first visit, the same task again, the same task for another thing. Each version has an empty memory at the start of a family.
- **Order:** the version that goes first alternates. Three families run at a time.
- **Model:** `claude-sonnet-5-5`, the shared ledger, its cap 19.95 USD.
- **Pauses, the same for both:** 4 s after start; after each task the learning is finished and 1 s passes. The branch checks a learned route in that time,
  as it would in real use, where a repeat comes later.
- **Left out for both, and listed:** a family where the site is down, blocks the browser or shows a human check for either version.
- **Main number:** total time of 1.3.0 divided by total time of the branch, over all tasks, with a 95% interval from resampling families.
  Also reported: each of the three kinds, mean and p90 seconds, right answers, wrong answers, model calls and cost.
- **It is a real improvement if** the interval is above 1.00 and the branch has no more wrong answers than 1.3.0 and is right at most one time less.
  **"20% faster overall" is only said if** the main number is at least 1.20.
- Every result is reported, whatever it says. There is no second run to replace it.

## 28 December: the first try is void

The run was started once and measured nothing. The script was given a relative output folder, so storing each model reply failed after the reply was
paid for, and Compass never received one. All 16 families came back "unsure" for both versions and no result file was written. 1.68 USD was spent; the
ledger stands at 19.78 of 20 USD. Nothing about speed or right answers can be read from it, and nothing in Compass was changed because of it.

The script now uses a full path, stops at the first family that leaves no result, and was run end to end with stubbed replies. The check still has to
be done: same versions, same families from the 10th on, same rules. It needs new money, about 1.70 USD.
