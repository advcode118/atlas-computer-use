/* Plays the real recordings. The list, the clock and the line on the bar all follow the film's own time. */
const $ = (s) => document.querySelector(s);

export function setupDemo(runs, reducedMotion) {
  const video = $('#demo video'),
    stage = $('.stage'),
    toggle = $('#toggle'),
    buttons = [...document.querySelectorAll('.run')];
  let run,
    items = [],
    tour = false, // play the runs one after another until someone picks one
    next = 0;

  const draw = () => {
    const t = video.ended ? run.s : Math.min(video.currentTime, run.s);
    const over = t >= run.s - 0.05;
    items.forEach(({ from, to, el }) => {
      el.className = `${el.dataset.kind} ${over || t >= to ? 'done' : t >= from ? 'now' : ''}`;
    });
    $('#run-clock').textContent = `${(over ? run.s : t).toFixed(1)}s`;
    $(`.run[data-run=${run.id}] em`).style.left = `calc(${(100 * t) / run.s}% - ${(3 * t) / run.s}px)`;
  };
  const tick = () => {
    draw();
    if (!video.paused && !video.ended) requestAnimationFrame(tick);
  };

  const show = (id) => {
    clearTimeout(next);
    run = runs.find((r) => r.id === id);
    for (const b of buttons) b.setAttribute('aria-pressed', b.dataset.run === id);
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
    draw();
  };
  const play = () => video.play().catch(() => {});

  video.onplay = () => {
    stage.classList.add('playing');
    toggle.setAttribute('aria-label', 'Pause demo');
    tick();
  };
  video.onpause = () => {
    stage.classList.remove('playing');
    toggle.setAttribute('aria-label', 'Play demo');
  };
  video.onended = () => {
    video.onpause();
    draw();
    const after = runs[runs.indexOf(run) + 1];
    if (tour && after)
      next = setTimeout(() => {
        show(after.id);
        play();
      }, 1800);
    else tour = false;
  };
  const start = () => {
    tour = true;
    show(runs[0].id);
    play();
  };
  toggle.onclick = () => {
    if (!video.paused) video.pause();
    else if (video.ended && !runs[runs.indexOf(run) + 1]) start();
    else play();
  };
  for (const b of buttons)
    b.onclick = () => {
      tour = false;
      show(b.dataset.run);
      stage.scrollIntoView({ block: 'nearest', behavior: reducedMotion.matches ? 'auto' : 'smooth' });
      play();
    };
  $('.watch').addEventListener('click', start);

  show(runs[0].id);
  /* it starts by itself once, when it comes into view, unless the visitor prefers less motion or less data */
  if (reducedMotion.matches || navigator.connection?.saveData) return;
  const seen = new IntersectionObserver(
    ([entry]) => {
      if (!entry.isIntersecting) return;
      seen.disconnect();
      if (video.paused && !tour && !video.currentTime) start();
    },
    { threshold: 0.6 },
  );
  seen.observe(stage);
}
