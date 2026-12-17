// The benchmark records final answers and elapsed times, not mouse events.
// Each illustrated browser uses its own measured duration on a shared clock.
const titles = { gimp: 'GIMP', firefox: 'Firefox', thunderbird: 'Thunderbird' };
const seconds = (ms) => `${(ms / 1000).toFixed(3)}s`;
const fraction = (t, from, to) => Math.max(0, Math.min(1, (t - from) / (to - from)));

function drawPointer(pointer, progress, points) {
  const next = Math.max(
    1,
    points.findIndex(([time]) => time >= progress),
  );
  const [a, x, y] = points[next - 1];
  const [b, endX, endY] = points[next];
  const linear = (progress - a) / (b - a);
  const ease = linear * linear * (3 - 2 * linear);
  pointer.style.left = `${x + (endX - x) * ease}%`;
  pointer.style.top = `${y + (endY - y) * ease}%`;
}

function createLane(lane, index) {
  const saved = index === 0;
  const path = saved
    ? [
        [0, 24, 35],
        [0.36, 48, 48],
        [0.75, 77, 69],
        [1, 80, 70],
      ]
    : [
        [0, 78, 81],
        [0.14, 38, 47],
        [0.37, 38, 47],
        [0.52, 53, 72],
        [0.62, 53, 72],
        [0.77, 63, 50],
        [0.91, 78, 69],
        [1, 80, 70],
      ];
  lane.append(document.querySelector('#browser').content.cloneNode(true));
  const get = (selector) => lane.querySelector(selector);
  const clock = get('.runner b'),
    address = get('.toolbar span'),
    query = get('.search span');
  const pointer = get('.pointer'),
    product = get('.product'),
    activity = get('.activity span');
  const home = 'snapcraft.io';
  let previous;

  return {
    load(run) {
      previous = null;
      lane.dataset.app = run.name;
      get('.identity strong').textContent = get('.result strong').textContent = titles[run.name];
      get('.version b').textContent = run.answer;
    },
    paint(run, elapsed) {
      const duration = run.times[index];
      const t = Math.min(1, elapsed / duration);
      if (t === previous) return;
      previous = t;
      const opened = t >= (saved ? 0.22 : 0.6);
      const found = t >= (saved ? 0.74 : 0.91);
      const results = !saved && t >= 0.38 && !opened;
      const typing = !saved && t >= 0.14 && !opened;
      const text = run.name.slice(0, Math.round(fraction(t, 0.16, 0.35) * run.name.length));
      clock.textContent = seconds(Math.min(elapsed, duration));
      address.textContent = opened ? `${home}/${run.name}` : results ? `${home}/search?q=${run.name}` : home;
      query.textContent = text || (typing ? '' : 'Search apps');
      lane.classList.toggle('typing', typing);
      lane.classList.toggle('results', results);
      lane.classList.toggle('opened', opened);
      lane.classList.toggle('found', found);
      lane.classList.toggle('done', t === 1);
      const scroll = fraction(t, saved ? 0.35 : 0.69, saved ? 0.68 : 0.85);
      product.style.setProperty('--scroll', `${22 * scroll}%`);
      pointer.style.scale = !saved && ((t > 0.14 && t < 0.16) || (t > 0.52 && t < 0.55)) ? '0.72' : '1';
      drawPointer(pointer, t, path);
      if (t === 1) activity.textContent = `Found version ${run.answer}`;
      else if (found) activity.textContent = 'Reading the version';
      else if (opened) activity.textContent = 'Checking latest/stable';
      else if (saved) activity.textContent = 'Following saved route';
      else if (results) activity.textContent = `Opening ${titles[run.name]}`;
      else activity.textContent = typing ? 'Searching the store' : 'Locating search';
    },
  };
}

export function setupReplay(runs, reducedMotion) {
  const triggers = document.querySelectorAll('.watch');
  if (!runs.length) {
    for (const trigger of triggers) trigger.remove();
    return;
  }
  const dialog = document.querySelector('dialog');
  const get = (selector) => dialog.querySelector(selector);
  const lanes = Array.from(dialog.querySelectorAll('.lane'), createLane);
  const slider = get('input'),
    toggle = get('#pause'),
    outcome = get('#outcome');
  let run = runs[0],
    elapsed = 0,
    start,
    frame;

  function paint(time) {
    elapsed = Math.min(time, Number(slider.max));
    slider.value = elapsed;
    slider.setAttribute('aria-valuetext', seconds(elapsed));
    for (const lane of lanes) lane.paint(run, elapsed);
    const [compass, browser] = run.times;
    const message =
      elapsed >= Math.max(compass, browser)
        ? `Same answer. ${seconds(Math.abs(browser - compass))} saved by ${compass < browser ? 'Compass' : 'Browser Use'}.`
        : '';
    if (message !== outcome.textContent) outcome.textContent = message;
  }
  function stop() {
    cancelAnimationFrame(frame);
    frame = null;
    toggle.textContent = elapsed >= Number(slider.max) ? 'Replay' : 'Resume';
  }
  function tick() {
    paint(performance.now() - start);
    if (elapsed >= Number(slider.max)) stop();
    else frame = requestAnimationFrame(tick);
  }
  function play() {
    if (elapsed >= Number(slider.max)) elapsed = 0;
    toggle.textContent = 'Pause';
    start = performance.now() - elapsed;
    tick();
  }
  function select(example) {
    stop();
    run = example;
    slider.max = Math.max(...run.times);
    get('#package').textContent = titles[run.name];
    for (const lane of lanes) lane.load(run);
    for (const button of get('#apps').children) {
      button.setAttribute('aria-pressed', button.value === run.name);
    }
    elapsed = 0;
    if (reducedMotion.matches) finish();
    else play();
  }
  function finish() {
    paint(Number(slider.max));
    stop();
  }
  for (const example of runs) {
    const button = document.createElement('button');
    button.type = 'button';
    button.value = example.name;
    button.textContent = titles[example.name];
    button.onclick = () => select(example);
    get('#apps').append(button);
  }
  function openReplay() {
    dialog.showModal();
    get('.race').scrollTop = 0;
    select(run);
  }
  for (const trigger of triggers) trigger.onclick = openReplay;
  if (location.hash === '#demo') openReplay();
  window.addEventListener('hashchange', () => {
    if (location.hash === '#demo' && !dialog.open) openReplay();
  });
  slider.oninput = () => {
    paint(slider.valueAsNumber);
    stop();
  };
  toggle.onclick = () => (frame ? stop() : play());
  get('#skip').onclick = finish;
  get('#close').onclick = () => dialog.close();
  dialog.onclose = () => {
    stop();
    if (location.hash === '#demo') history.replaceState(null, '', location.pathname + location.search);
  };
  dialog.onclick = (event) => {
    if (event.target === dialog) dialog.close();
  };
  document.addEventListener('visibilitychange', () => {
    if (document.hidden && frame) stop();
  });
}
