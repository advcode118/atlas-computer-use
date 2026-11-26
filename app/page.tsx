import { Eli, SiteFooter, SiteHeader } from "./chrome";
import { ArmsChart, Dumbbell, LadderChart, MappingTable, Matrix, Outcomes, ReplayChart, SplitBar, Swarm, TipLayer } from "./charts";
import { LADDER, MAPPING, NEW15, PARALLEL, REPLAY, ROWS } from "@/data/atlas";

const sol = ROWS.sol;
const bu = ROWS.baselines.find((a) => a.arm === "bu")!;
const ours = sol.filter((r) => !r[4]);
const passOurs = ours.filter((r) => r[3]).length;
const fa = sol.filter((r) => r[5]).length;
const n15Pass = ROWS.n15.filter((r) => r[3]).length;
const mapTotal = ROWS.mappingTotals.usd.toFixed(2);
const mapMinutes = ROWS.mappingTotals.minutes;
const usableMaps = MAPPING.filter((row) => row[1] > 0).length;

export default function HomePage() {
  return (
    <TipLayer>
      <div className="wrap">
        <SiteHeader current="home" />
        <main>
          <section className="hero" aria-labelledby="hero-h">
            <div className="hero-head">
              <div>
                <h1 id="hero-h">Ask once, and the second answer is nearly free.</h1>
                <p className="dek">
                  Each dot is one task from the 21 Nov dev3 run on gpt-6.1-sol. The first time Atlas sees a task, it writes a script and
                  checks it. The dev3 sites were pre-mapped, so these first-write numbers exclude the one-time mapping cost shown below. After that, reworded and repeated tasks reuse the saved script.
                </p>
                <Eli>
                  <p>
                    Atlas is a robot that uses websites for you. The first time you ask it something, like &ldquo;what&apos;s the cheapest flight on this
                    site?&rdquo;, it has to work out how the site works and write itself a set of instructions. That set of instructions is called a <b>script</b>.
                    Doing it the first time is slow, like doing your homework for real.
                  </p>
                  <p>
                    Ask the same thing again and it just follows the instructions it already wrote. That&apos;s like copying your own homework: much faster,
                    and almost free, because it doesn&apos;t need to ask the AI &ldquo;brain&rdquo; (gpt-6.1-sol, which costs money per question) again.
                  </p>
                </Eli>
              </div>
              <div className="collapse">
                <div className="big" aria-label="Median seconds per task: 14.9 on first write, 1.4 on exact repeat">
                  <span className="from">14.9</span>
                  <span className="arrow">→</span>
                  1.4 s
                </div>
                <div className="big sm" aria-label="Mean cost per task: $0.0179 on first write, $0.0012 on exact repeat">
                  <span className="from">$0.0179</span>
                  <span className="arrow">→</span>
                  $0.0012
                </div>
                <div className="lab">median time · mean cost per task, first write → exact repeat</div>
                <div className="lab">Cold browser_use reference on the same tasks: {bu.median} s and ${bu.usd.toFixed(4)}</div>
              </div>
            </div>
            <div className="panel">
              <div className="phead">
                <div>
                  <h2>Time per task, by how Atlas answered it</h2>
                  <p className="sub">
                    Log scale. Filled dots passed, hollow dots failed, and grey dots were external (site down or blocked). The bottom row is browser_use on Sol for the same 40 tasks (21 Nov). It has no memory, so it pays the full time on every ask. The dashed line marks its median.
                  </p>
                </div>
                <div className="legend">
                  <span className="key"><span className="sw" style={{ background: "var(--first)" }} />wrote a new script</span>
                  <span className="key"><span className="sw" style={{ background: "var(--reuse)" }} />reused a saved script</span>
                  <span className="key"><span className="sw ring" />failed</span>
                  <span className="key"><span className="sw" style={{ background: "var(--external)" }} />external</span>
                  <span className="key"><span className="sw" style={{ background: "var(--muted)" }} />browser_use</span>
                </div>
              </div>
              <Eli>
                <p>
                  <b>How to read this:</b> every dot is one question we asked. Further right means it took longer. The axis is squashed (a <b>log scale</b>),
                  so each step along it is about 10 times slower than the last. That lets a 1-second task and a 60-second task fit on the same picture.
                </p>
                <ul>
                  <li><b>Blue-green dots:</b> Atlas was writing new instructions (slow).</li>
                  <li><b>Orange dots:</b> Atlas reused instructions it already had (fast).</li>
                  <li><b>Hollow dots:</b> it got that one wrong or gave up.</li>
                  <li><b>Grey bottom row:</b> browser_use, a different robot with no memory. It starts from scratch every single time.</li>
                </ul>
                <p>Hover over any dot to see what that task was.</p>
              </Eli>
              <Swarm rows={[...sol, ...ROWS.bu]} />
            </div>
          </section>

          <section className="kpis" aria-label="Headline numbers">
            <div className="kpi">
              <div className="v">{((passOurs / ours.length) * 100).toFixed(1)}<small>%</small></div>
              <div className="l">dev3 tuning set: {passOurs} of {ours.length} passed where the fault was ours. {sol.length - ours.length} external rows excluded (site-down or bot-blocked).</div>
              <div className="src lab">{ROWS.source.sol} · {sol.length} rows</div>
            </div>
            <div className="kpi hot">
              <div className="v">1.4<small>s</small></div>
              <div className="l">Median exact repeat. 31 of 35 passes ran a saved script with no model call.</div>
              <div className="src lab">{ROWS.source.sol} · phase D</div>
            </div>
            <div className="kpi">
              <div className="v">0.73<small>s</small></div>
              <div className="l">Median replay on a warm worker with the HTTP tier. 70/70 zero-call replays correct; 4/74 candidates needed a model and were excluded.</div>
              <div className="src lab">{ROWS.source.replay} · warm_http</div>
            </div>
            <div className="kpi">
              <div className="v">3.3<small>×</small></div>
              <div className="l">Full-bench wall time: 2630 s down to 795 s with the combined speed settings. One run per configuration.</div>
              <div className="src lab">{ROWS.source.full_bench}</div>
            </div>
            <div className="kpi">
              <div className="v">${mapTotal}</div>
              <div className="l">Dev3 mapping cost: {mapMinutes} summed site-minutes across {ROWS.mappingTotals.sites} attempts, {usableMaps} usable maps.</div>
              <div className="src lab">{ROWS.source.mapping}</div>
            </div>
            <div className="kpi">
              <div className="v">{fa}</div>
              <div className="l">False accept in {sol.length} rows: an ESO exact repeat, since fixed.</div>
              <div className="src lab">{ROWS.source.sol}</div>
            </div>
          </section>
          <Eli>
            <p>What those six big numbers mean:</p>
            <ul>
              <li><b>{((passOurs / ours.length) * 100).toFixed(1)}%:</b> on the dev3 tuning set, Atlas got nearly all of the non-external questions right. The excluded rows were site-down or bot-blocked. Because dev3 helped tune Atlas, this is not a headline accuracy claim.</li>
              <li><b>1.4 s:</b> asking a question again takes about a second and a half.</li>
              <li><b>0.73 s:</b> even faster when the robot&apos;s browser is already open and warmed up, like a car that&apos;s already running.</li>
              <li><b>3.3×:</b> the full run was faster with four workers plus other changes that saved work, overlapped it, or reused results. This doesn&apos;t isolate the effect of batching.</li>
              <li><b>$5.41:</b> the one-time cost to try mapping 30 websites. Atlas got 28 usable maps.</li>
              <li><b>1 false accept:</b> once, the robot said &ldquo;yep, I&apos;m sure&rdquo; and was wrong. That&apos;s the worst kind of mistake, so we count it separately. It&apos;s fixed now.</li>
            </ul>
          </Eli>

          <section className="panel" aria-labelledby="vs-h" style={{ marginBottom: 16 }}>
            <div className="phead">
              <div>
                <h2 id="vs-h">Atlas and baseline results on dev3, same model</h2>
                <p className="sub">
                  browser_use and Atlas ran the same 40 dev3 tasks. Atlas used pre-built maps for its first writes and saved scripts for repeats, while browser_use ran cold. These are different starting conditions, not an end-to-end head-to-head comparison. The no-map baseline completed 66 of 80 attempted runs across 33 of 40 unique tasks (all 4 SPA and 3 of 4 title tasks missing).
                </p>
              </div>
              <div className="legend">
                <span className="key"><span className="sw" style={{ background: "var(--muted)" }} />baseline</span>
                <span className="key"><span className="sw" style={{ background: "var(--first)" }} />Atlas, first write (pre-mapped)</span>
                <span className="key"><span className="sw" style={{ background: "var(--reuse)" }} />Atlas, repeat</span>
              </div>
            </div>
            <Eli>
              <p>
                A <b>baseline</b> is another runner in the race, so we can tell whether Atlas is actually any good. Everyone uses the same AI brain. browser_use and Atlas
                get the same 40 questions; the no-map runner finished questions for 33 of those 40 tasks because some runs hit budget or runtime errors.
              </p>
              <ul>
                <li><b>browser_use</b> is a popular robot that clicks around the website like a person would, every time you ask.</li>
                <li><b>One script, no map</b> is the robot writing instructions without first exploring the site, and without remembering them afterwards.</li>
              </ul>
              <p>
                In the chart, the dot is the <b>median</b>, the typical time: if you lined every task up from fastest to slowest, it&apos;s the one in the middle. The bar
                runs out to <b>p90</b>, a slow-day time: 9 out of 10 tasks finished faster than that. Further left is better.
              </p>
            </Eli>
            <ArmsChart arms={ROWS.baselines} />
            <div className="tw" style={{ marginTop: 12 }}>
              <table aria-label="Arms compared">
                <thead>
                  <tr><th>arm</th><th>pass</th><th>median s</th><th>mean s</th><th>p90 s</th><th>$ / task</th><th>wrong answers</th></tr>
                </thead>
                <tbody>
                  {ROWS.baselines.map((a) => (
                    <tr key={a.arm}>
                      <td>{a.label}</td>
                      <td>{a.pass}/{a.total} · {((a.pass / a.total) * 100).toFixed(0)}%</td>
                      <td>{a.median}</td><td>{a.mean}</td><td>{a.p90}</td><td>${a.usd.toFixed(4)}</td><td>{a.wrong}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="sub" style={{ marginTop: 12 }}>
              Pass counts are raw, with external rows (site-down or bot-blocked) included for every arm. browser_use got past the two bot walls that block Atlas&apos;s headless Chromium (adaic.org, linux.die.net). That&apos;s its accuracy edge here.
              playwright_mcp and stagehand haven&apos;t been run on this set. Their last run was the 11 Nov heldout set on Sol, where browser_use scored 82% and playwright_mcp 76%.
            </p>
          </section>

          <div className="grid">
            <section className="panel c7" aria-labelledby="ladder-h">
              <div className="phead">
                <div>
                  <h2 id="ladder-h">The reuse ladder</h2>
                  <p className="sub">Median (solid) and p90 (faded) seconds per phase. The same 40 base tasks on pre-mapped sites, asked four ways; first-write numbers exclude the one-time mapping shown below.</p>
                </div>
              </div>
              <Eli>
                <p>We ask each of the 40 questions four different ways:</p>
                <ul>
                  <li><b>A, first write:</b> the very first time. Nothing to copy from.</li>
                  <li><b>B, reworded:</b> the same question in different words, like &ldquo;cheapest flight&rdquo; and &ldquo;lowest-priced flight&rdquo;.</li>
                  <li><b>C, new value:</b> the same kind of question about something else, like Paris instead of London.</li>
                  <li><b>D, exact repeat:</b> word-for-word the same question again.</li>
                </ul>
                <p>The more a question looks like one the robot has seen before, the faster it gets. <b>Calls</b> means how many times it had to ask the AI brain, which is the part that costs money.</p>
              </Eli>
              <LadderChart data={LADDER} refLine={{ label: `browser_use median ${bu.median} s`, value: bu.median }} />
              <div className="tw" style={{ marginTop: 12 }}>
                <table aria-label="Reuse ladder detail">
                  <thead>
                    <tr><th>phase</th><th>pass</th><th>calls / task</th><th>$ / task</th><th>reused</th></tr>
                  </thead>
                  <tbody>
                    {LADDER.map((d) => (
                      <tr key={d.phase}>
                        <td>{d.phase}</td><td>{d.pass}</td><td>{d.calls}</td><td>${d.usd.toFixed(4)}</td><td>{d.reused}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
            <section className="panel c5" aria-labelledby="out-h">
              <div className="phead">
                <div>
                  <h2 id="out-h">Where all {sol.length} rows ended up</h2>
                  <p className="sub">
                    When Atlas isn&apos;t sure, it abstains instead of guessing. Grey rows were site outages, which aren&apos;t counted against Atlas. Of our own {ours.length - passOurs} misses, {ours.length - passOurs - fa} abstained and {fa} was a false accept, since fixed.
                  </p>
                </div>
              </div>
              <Eli>
                <p>
                  <b>Abstain</b> means the robot says &ldquo;I&apos;m not sure&rdquo; instead of guessing. That&apos;s good manners: a confident wrong answer is worse
                  than &ldquo;I don&apos;t know&rdquo;, because you might believe it. A <b>false accept</b> is exactly that bad case: it was sure, and it was wrong.
                </p>
              </Eli>
              <Outcomes rows={sol} />
            </section>
          </div>

          <div className="grid">
            <section className="panel c7" aria-labelledby="par-h">
              <div className="phead">
                <div>
                  <h2 id="par-h">Wall time with batching and other speed settings</h2>
                  <p className="sub">The replay workload is 212 rows: 106 tasks × 2 rounds (188 zero-call + 24 fallback/timeout), and its wall times sum both rounds. The 3.3× full-bench result combines batching, warm workers, speculation, batch matching and wider HTTP replay. Fast passed 131/151 and sequential passed 132/151; 3 rows differed in grade. With one run per configuration, the cause of those differences is unknown.</p>
                </div>
                <div className="legend">
                  <span className="key"><span className="sw" style={{ background: "var(--muted)" }} />sequential</span>
                  <span className="key"><span className="sw" style={{ background: "var(--reuse)" }} />batch</span>
                </div>
              </div>
              <Eli>
                <p>
                  Instead of doing tasks one at a time, we run 4 at once. The clever part: the first task on each website writes the instructions, and the others
                  wait a moment and then copy them, so nobody does the same work twice. Grey dot is the old way, orange is the new way, and the line between them is the time saved.
                </p>
              </Eli>
              <Dumbbell data={PARALLEL} />
            </section>
            <section className="panel c5" aria-labelledby="rep-h">
              <div className="phead">
                <div>
                  <h2 id="rep-h">Replay latency by runtime</h2>
                  <p className="sub">70/70 zero-call replays correct in each runtime; 4/74 candidates needed a model and were excluded. Each bar runs from median to p90, and the tick marks the mean.</p>
                </div>
              </div>
              <Eli>
                <p>
                  <b>Replay</b> means re-running saved instructions without asking the AI anything. <b>Cold</b> means opening a brand-new browser first, like
                  switching a computer on. <b>Warm</b> means it&apos;s already open. <b>Media blocked</b> means skipping pictures and videos the robot doesn&apos;t need.
                  The <b>HTTP tier</b> means that for simple pages the robot skips the browser entirely and just grabs the page&apos;s text.
                </p>
              </Eli>
              <ReplayChart data={REPLAY} />
            </section>
          </div>

          <section className="panel" id="new15" aria-labelledby="n15-h" style={{ marginBottom: 16 }}>
            <div className="phead">
              <div>
                <h2 id="n15-h">15 new kinds of site: {n15Pass} of {ROWS.n15.length}</h2>
                <p className="sub">
                  Run on 22 Nov with claude-opus, not Sol. The sites cover logins, AJAX paging, infinite scroll, SPAs, search forms, cookie banners and
                  old table layouts. The tasks were written by three Opus subagents blind to the Atlas code and checked on the live sites first. This is a breadth check, not an accuracy claim.
                </p>
              </div>
              <div className="legend">
                <span className="key"><span className="sw sq" style={{ background: "var(--pass)" }} />pass</span>
                <span className="key"><span className="sw sq" style={{ background: "var(--abstain)" }} />abstained (our fault)</span>
              </div>
            </div>
            <Eli>
              <p>
                This is the surprise test. We picked 15 kinds of website the robot had never seen: ones with logins, pages that keep loading as you scroll, cookie
                pop-ups, search boxes, and so on. Someone else wrote the questions without looking at Atlas&apos;s code, so we couldn&apos;t cheat. Each row is a site,
                and each square is one question: green means it got it right.
              </p>
              <p>
                Most of the first-visit time goes on exploring the site slowly and politely. Websites have a file called <b>robots.txt</b> that is basically a
                &ldquo;please don&apos;t go too fast&rdquo; sign, and Atlas obeys it. This test used a different AI brain (claude-opus), so it isn&apos;t mixed into the numbers above.
              </p>
            </Eli>
            <div className="grid" style={{ margin: 0 }}>
              <div className="c8"><Matrix rows={ROWS.n15} /></div>
              <div className="c4">
                <div className="lab">where the first-visit time went</div>
                <SplitBar
                  parts={[
                    ["mapping, honouring robots.txt delays", NEW15.mappingMean, "var(--first)"],
                    ["write, run, check", NEW15.scriptMean, "var(--muted)"],
                  ]}
                />
                <div className="legend">
                  <span className="key"><span className="sw sq" style={{ background: "var(--first)" }} />mapping, honouring robots.txt delays</span>
                  <span className="key"><span className="sw sq" style={{ background: "var(--muted)" }} />write, run, check</span>
                </div>
                <div className="stats4">
                  <div><div className="big sm">{NEW15.mappingMean} s</div><div className="lab">mean mapping</div></div>
                  <div><div className="big sm">{NEW15.scriptMean} s</div><div className="lab">mean script work</div></div>
                  <div><div className="big sm">{NEW15.variantMedian} s</div><div className="lab">variant median</div></div>
                  <div><div className="big sm" style={{ color: "var(--reuse)" }}>{NEW15.repeatMedian} s</div><div className="lab">repeat median</div></div>
                </div>
              </div>
            </div>
          </section>

          <section className="panel" aria-labelledby="map-h">
            <div className="phead">
              <div>
                <h2 id="map-h">Mapping cost per site</h2>
                <p className="sub">
                  Mapping cost ${mapTotal} and took {mapMinutes} summed site-minutes across {ROWS.mappingTotals.sites} attempts, yielding {usableMaps} usable maps. Click a column header to sort. adaic.org and linux.die.net served bot challenges: no templates and no mapping cost, but their attempt times count in the sum.
                </p>
              </div>
            </div>
            <Eli>
              <p>
                <b>Mapping</b> is when the robot walks around a website once and draws a map: which pages exist, and where the buttons, links and forms are. With a map,
                writing instructions later is much easier. It costs a few cents per site and you only do it once. adaic.org and linux.die.net put up &ldquo;are you a
                robot?&rdquo; walls, so we couldn&apos;t map them.
              </p>
            </Eli>
            <MappingTable rows={MAPPING} />
          </section>
        </main>
        <SiteFooter />
      </div>
    </TipLayer>
  );
}
