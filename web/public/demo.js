/* Plays the real recordings: side-by-side race (default) or single-run step inspector, all synced to the timeline bars. */
const $ = (s) => document.querySelector(s);

function stepAt(run, t, over) {
  if (over) return `Done: $${run.answer}`;
  const thinking = run.think.find(([from, to]) => t >= from && t <= to);
  if (thinking) return 'Model thinking…';
  let label = run.acts[0]?.[1] ?? '';
  for (const [at, text] of run.acts) if (t >= at) label = text;
  return label;
}

export function setupDemo(runs, reducedMotion) {
  const byId = Object.fromEntries(runs.map((r) => [r.id, r]));
  const runAgain = byId.again;
  const runBu = byId.browser_use;

  const modeRaceBtn = $('#mode-race');
  const modeSingleBtn = $('#mode-single');
  const raceStage = $('#race-stage');
  const singleStage = $('#single-stage');
  const buttons = [...document.querySelectorAll('.run')];

  /* Side-by-side race elements */
  const vAgain = $('#race-v-again');
  const vBu = $('#race-v-bu');
  const cardAgain = $('#race-card-again');
  const cardBu = $('#race-card-bu');
  const clockAgain = $('#race-clock-again');
  const clockBu = $('#race-clock-bu');
  const stepAgain = $('#race-step-again');
  const stepBu = $('#race-step-bu');
  const raceBtn = $('#race-toggle');
  const raceBtnLabel = $('#race-toggle-label');
  const raceSummary = $('#race-summary');

  /* Single-run inspector elements */
  const video = $('#single-video');
  const toggle = $('#toggle');

  let mode = 'race';
  let raceState = 'idle'; // idle | playing | paused | ended
  let raceRaf = 0;
  let run = runAgain;
  let items = [];
  let tour = false;
  let next = 0;

  const setBarCursor = (id, t, total) => {
    const em = $(`.run[data-run=${id}] em`);
    if (em) em.style.left = `calc(${(100 * t) / total}% - ${(3 * t) / total}px)`;
  };

  const setRaceBtn = (state) => {
    raceState = state;
    raceBtn.dataset.state = state;
    raceBtnLabel.textContent =
      state === 'playing' ? 'Pause race' : state === 'paused' ? 'Resume race' : state === 'ended' ? 'Replay race' : 'Play race';
  };

  const ensureRaceSrc = () => {
    if (!vAgain.getAttribute('src')) vAgain.src = '/again.mp4';
    if (!vBu.getAttribute('src')) vBu.src = '/browser_use.mp4';
  };

  const drawRace = () => {
    const tAgain = vAgain.ended ? runAgain.s : Math.min(vAgain.currentTime || 0, runAgain.s);
    const tBu = vBu.ended ? runBu.s : Math.min(vBu.currentTime || 0, runBu.s);
    const doneAgain = vAgain.ended || tAgain >= runAgain.s - 0.05;
    const doneBu = vBu.ended || tBu >= runBu.s - 0.05;
    const buThinking = !doneBu && runBu.think.some(([a, b]) => tBu >= a && tBu <= b);

    clockAgain.textContent = `${(doneAgain ? runAgain.s : tAgain).toFixed(1)}s`;
    clockBu.textContent = `${(doneBu ? runBu.s : tBu).toFixed(1)}s`;
    cardAgain.classList.toggle('finished', doneAgain);
    cardBu.classList.toggle('finished', doneBu);
    cardBu.classList.toggle('thinking', buThinking);

    stepAgain.textContent = raceState === 'idle' ? 'Ready to replay saved steps' : stepAt(runAgain, tAgain, doneAgain);
    stepBu.textContent = raceState === 'idle' ? 'Ready to run from scratch' : stepAt(runBu, tBu, doneBu);

    setBarCursor('again', doneAgain ? runAgain.s : tAgain, runAgain.s);
    setBarCursor('browser_use', doneBu ? runBu.s : tBu, runBu.s);

    if (doneBu) {
      const diff = (runBu.s - runAgain.s).toFixed(1);
      raceSummary.innerHTML = `Compass finished <b>${diff}s faster</b> (${runAgain.s.toFixed(1)}s vs ${runBu.s.toFixed(1)}s) with zero model calls.`;
    } else if (doneAgain) {
      const extra = Math.max(0, tBu - runAgain.s).toFixed(1);
      raceSummary.innerHTML = `<b>Compass is done (${runAgain.s.toFixed(1)}s)</b> — Browser Use is still working (+${extra}s)&hellip;`;
    } else if (raceState === 'playing') {
      raceSummary.textContent = 'Running both real recordings on the same clock…';
    }
  };

  const tickRace = () => {
    drawRace();
    if (raceState === 'playing' && (!vBu.paused || !vAgain.paused)) {
      raceRaf = requestAnimationFrame(tickRace);
    }
  };

  const pauseRace = () => {
    cancelAnimationFrame(raceRaf);
    vAgain.pause();
    vBu.pause();
    if (raceState === 'playing') setRaceBtn('paused');
    drawRace();
  };

  const startRace = (restart = false) => {
    ensureRaceSrc();
    if (restart || raceState === 'idle' || raceState === 'ended') {
      vAgain.currentTime = 0;
      vBu.currentTime = 0;
      cardAgain.classList.remove('finished');
      cardBu.classList.remove('finished', 'thinking');
    }
    setRaceBtn('playing');
    if (vAgain.currentTime < runAgain.s - 0.05) vAgain.play().catch(() => {});
    vBu.play().catch(() => {});
    cancelAnimationFrame(raceRaf);
    tickRace();
  };

  vAgain.onended = () => drawRace();
  vBu.onended = () => {
    cancelAnimationFrame(raceRaf);
    setRaceBtn('ended');
    drawRace();
  };

  /* Single-run inspector */
  const drawSingle = () => {
    const t = video.ended ? run.s : Math.min(video.currentTime, run.s);
    const over = t >= run.s - 0.05;
    items.forEach(({ from, to, el }) => {
      el.className = `${el.dataset.kind} ${over || t >= to ? 'done' : t >= from ? 'now' : ''}`;
    });
    $('#run-clock').textContent = `${(over ? run.s : t).toFixed(1)}s`;
    setBarCursor(run.id, over ? run.s : t, run.s);
  };
  const tickSingle = () => {
    drawSingle();
    if (!video.paused && !video.ended) requestAnimationFrame(tickSingle);
  };

  const showSingle = (id) => {
    clearTimeout(next);
    run = byId[id];
    for (const b of buttons) {
      b.classList.remove('racing');
      b.setAttribute('aria-pressed', b.dataset.run === id);
    }
    $('#run-name').textContent = run.name;
    $('#run-task').textContent = run.task;
    $('#run-calls').textContent = run.calls ? `${run.calls} model calls` : 'No model calls';
    const rows = [
      ...run.acts.map(([at, text], i) => ({ from: at, to: run.acts[i + 1]?.[0] ?? run.s, text, kind: 'act' })),
      ...run.think.map(([from, to]) => ({ from, to, text: 'Model thinking', took: to - from, kind: 'think' })),
    ].sort((a, b) => a.from - b.from);
    items = rows.map((r) => {
      const el = document.createElement('li');
      el.dataset.kind = r.kind;
      el.textContent = r.text;
      if (r.took) {
        const s = document.createElement('span');
        s.textContent = `${r.took.toFixed(1)}s`;
        el.append(s);
      }
      return { ...r, el };
    });
    const answer = document.createElement('li');
    answer.dataset.kind = 'act';
    answer.textContent = `Answer: $${run.answer}`;
    items.push({ from: run.s - 0.05, to: run.s, el: answer });
    $('#run-steps').replaceChildren(...items.map((i) => i.el));
    video.poster = `/${id}.jpg`;
    video.src = `/${id}.mp4`;
    drawSingle();
  };
  const playSingle = () => video.play().catch(() => {});

  const setMode = (nextMode) => {
    mode = nextMode;
    const isRace = mode === 'race';
    raceStage.hidden = !isRace;
    singleStage.hidden = isRace;
    modeRaceBtn.setAttribute('aria-pressed', String(isRace));
    modeSingleBtn.setAttribute('aria-pressed', String(!isRace));
    if (isRace) {
      clearTimeout(next);
      tour = false;
      video.pause();
      for (const b of buttons) {
        b.setAttribute('aria-pressed', 'false');
        b.classList.toggle('racing', b.dataset.run === 'again' || b.dataset.run === 'browser_use');
      }
      drawRace();
    } else {
      pauseRace();
      showSingle(run.id);
    }
  };

  video.onplay = () => {
    singleStage.classList.add('playing');
    toggle.setAttribute('aria-label', 'Pause demo');
    tickSingle();
  };
  video.onpause = () => {
    singleStage.classList.remove('playing');
    toggle.setAttribute('aria-label', 'Play demo');
  };
  video.onended = () => {
    video.onpause();
    drawSingle();
    const after = runs[runs.indexOf(run) + 1];
    if (tour && after)
      next = setTimeout(() => {
        showSingle(after.id);
        playSingle();
      }, 1800);
    else tour = false;
  };

  toggle.onclick = () => {
    if (!video.paused) video.pause();
    else if (video.ended && !runs[runs.indexOf(run) + 1]) {
      tour = true;
      showSingle(runs[0].id);
      playSingle();
    } else playSingle();
  };

  raceBtn.onclick = () => {
    if (raceState === 'playing') pauseRace();
    else startRace(raceState === 'ended');
  };

  modeRaceBtn.onclick = () => {
    setMode('race');
    if (raceState === 'idle') startRace(true);
  };
  modeSingleBtn.onclick = () => {
    setMode('single');
    playSingle();
  };

  for (const b of buttons)
    b.onclick = () => {
      tour = false;
      run = byId[b.dataset.run];
      setMode('single');
      $('#film').scrollIntoView({ block: 'nearest', behavior: reducedMotion.matches ? 'auto' : 'smooth' });
      playSingle();
    };

  $('.watch')?.addEventListener('click', () => {
    setMode('race');
    startRace(true);
  });

  /* Initial state: side-by-side race ready */
  showSingle(runs[0].id);
  setMode('race');
  setRaceBtn('idle');
  drawRace();

  /* Auto-play the side-by-side race once when scrolled into view, unless reduced motion or data saver is on */
  if (reducedMotion.matches || navigator.connection?.saveData) return;
  const seen = new IntersectionObserver(
    ([entry]) => {
      if (!entry.isIntersecting) return;
      seen.disconnect();
      if (mode === 'race' && raceState === 'idle') startRace(true);
    },
    { threshold: 0.45 },
  );
  seen.observe(raceStage);
}
