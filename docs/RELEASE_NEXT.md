# The next release: what it fixes in 1.2.0, and what stays open

Prepared on 24 Dec 2026. **Not released.** A release needs Alex's yes. No new speed numbers go with it until a fresh blind set has been run.

## Fixed since 1.2.0

| Fault in 1.2.0 | How it shows | Fixed in | Checked how |
|---|---|---|---|
| A repeat can book the wrong day, room, nights or guests | A form already shows "4 August" and the first task only typed a name. The same task for another day books 4 August again | #399 | Eight small booking pages, learned with 1.2.0 and repeated for another value. 1.2.0 sent the old value in 8 of 8 and called 6 of them verified. The new version sent nothing in 8 of 8, also with the file 1.2.0 had saved, and the very same task still worked |
| A repeat can answer for another person | A search that found one person is repeated for a name that finds several, written "Last, First": the first one's number is returned as verified | branch `compass/right-person`, not merged yet | Two page shapes, three ways to write a name; 1.2.0 answers for the wrong person in 4 of the 6 where the full name is typed (8 of 24 repeats) |
| An old value is taken as proof | The page shows a number from before and replaces it a moment later. The old one is returned as verified | #393 | The tests in `tests/test_compass_replay_waits.py`, run against 1.2.0: it returned 10 where 31 was right, and 1 where 185 was right |
| Something is sent without the yes it needs | "Save this search", a search that also subscribes, a GraphQL change, a request sent as the page closes, a "Search" button that sends DELETE or PUT | #383, #389 | 13 ways to send something without a yes: 6 get through in 1.2.0, none on `main` since #389 |
| `act_start` cannot open a page on a computer that has Chrome but not Playwright's own browser | Agents get an error at the first call | #377 | It falls back to the Chrome or Edge on the computer, as lookups did already |

Saved steps from 1.2.0 can be kept. The new rule is worked out each time a route is used, so it covers them too.

## Still open

- **What a page does by itself after a yes.** You allow an order; if the page then also cancels or deletes something by itself, that goes out as well. A first fix could leave a real order half done, so it was not merged (#398).
- **Wrong hold through an unusual button.** A value nobody typed, which the result's heading repeats, with a button that sounds like a question ("Get room"), a button that only opens a page ("Hold room"), or a link whose address a script sets. The old value can still be sent.
- **Ways to send that are not seen:** a timer that sends nothing at first, an answer that streams for longer than 1.5 s, a page that keeps asking for its status, and the requests of a pop-up window.
- **Opening an address can itself do something.** When saved read-only steps run ahead, a page with a frame that opens an acting address (`/cancel/12`), or a link that the site sends on to one, still reaches the site. So does a WebSocket opened by a worker, a last message a frame sends as the window closes, and a link called "Accept invite", which is taken for a cookie notice. Found on 24 Dec by the review of #400.
- After a first step that fails because something covers the button, what the page sends later is treated as if the step had been done.
- The words that mark a step as one that commits are English. The approval is a safeguard, not a guarantee.

## Repeats that now ask the model

The new rule is stricter. Routes where a value is only in the address, or where a date in it is written another way (`/on/2027-3-8`, learned as `2026-08-04`), need the model again. Of 49 saved routes checked, none was lost.

## Draft of the text

> **A safety release. Please update if you use Compass for bookings, orders or forms.**
>
> - In 1.2.0 a repeated booking could go out with the day, room or number of guests of the first one, and be reported as done. This happened when the form already had a value and the first task did not change it.
> - Pages that replace a number a moment after loading could give the old number as a checked answer.
> - Some buttons could send something without the separate yes they should have needed, such as "Save this search".
> - `act_start` now works on computers that have Chrome but not Playwright's own browser.
>
> Your saved steps keep working. Some repeats will ask the model once more, because the new rules are stricter.
>
> Still open: after you allow a step, Compass does not stop what the page then does by itself. Check important bookings and orders yourself.

## To do on the day

1. Alex says yes.
2. Set the version in `pyproject.toml`, `server.json` and the links in `README.md`.
3. Whole test suite green on GitHub on that commit; build the wheel from it; install it in an empty environment and run one task.
4. GitHub release with the wheel. PyPI only by hand (`publish.yml`), if Alex wants it; the last version there is 1.1.2.
