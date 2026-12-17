const DATA = JSON.parse(document.querySelector('#data').textContent);
const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)],
  root = document.documentElement;
const still = matchMedia('(prefers-reduced-motion: reduce)').matches,
  NS = 'http://www.w3.org/2000/svg';

const menu = $('.menu');
const setMenu = (open) => menu.setAttribute('aria-expanded', open);
menu.onclick = (event) => {
  const open = menu.getAttribute('aria-expanded') !== 'true';
  setMenu(open);
  if (open && !event.detail) $('#nav a').focus();
};
document.addEventListener('click', (event) => {
  if (!menu.contains(event.target)) setMenu(false);
});
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
    setMenu(false);
    menu.focus();
  }
});

// Replay the two recorded lookups. The steps are illustrative, the totals measured.
const demo = $('dialog'),
  pause = $('#pause'),
  progress = $('progress');
const sessions = $$('.talk > div');
const events = $$('.talk li, .talk .ans');
const times = [600, 2000, 4000, 5800, 7800, 8600, 9900, 11900];
let elapsed, start, frame;

function paintReplay(follow = false) {
  progress.value = elapsed;
  let revealed = false;
  function update(element, visible) {
    if (element.hidden !== visible) return;
    element.hidden = !visible;
    if (visible) revealed = true;
  }
  update(sessions[1], elapsed >= 8100);
  events.forEach((step, i) => update(step, elapsed >= times[i]));
  if (follow && revealed) $('.talk').scrollTop = $('.talk').scrollHeight;
  if (elapsed === progress.max) pause.textContent = 'Replay';
}
function tick() {
  elapsed = Math.min(performance.now() - start, progress.max);
  paintReplay(true);
  frame = elapsed < progress.max ? requestAnimationFrame(tick) : null;
}
function resume() {
  if (elapsed === progress.max) {
    elapsed = 0;
    $('.talk').scrollTop = 0;
  }
  pause.textContent = 'Pause';
  start = performance.now() - elapsed;
  tick();
}
function showAll() {
  cancelAnimationFrame(frame);
  frame = null;
  elapsed = progress.max;
  paintReplay();
}
for (const button of $$('.watch'))
  button.onclick = () => {
    demo.showModal();
    elapsed = 0;
    $('.talk').scrollTop = 0;
    if (still) showAll();
    else resume();
  };
pause.onclick = () => {
  if (!frame) return resume();
  cancelAnimationFrame(frame);
  frame = null;
  pause.textContent = 'Resume';
};
$('#skip').onclick = showAll;
$('#close').onclick = () => demo.close();
demo.onclose = () => cancelAnimationFrame(frame);
demo.onclick = (event) => {
  if (event.target === demo) demo.close();
};

/* copy buttons */
for (const b of $$('[data-copy]'))
  b.onclick = async () => {
    const code = b.parentElement.querySelector('code'),
      was = (b.dataset.was ??= b.textContent);
    try {
      await navigator.clipboard.writeText(code.textContent);
      b.textContent = 'Copied';
      $('#said').textContent = 'Copied to clipboard';
    } catch {
      const r = document.createRange();
      r.selectNodeContents(code);
      getSelection().removeAllRanges();
      getSelection().addRange(r);
      b.textContent = 'Press Ctrl+C';
      $('#said').textContent = 'Command selected. Press Ctrl+C to copy.';
    }
    clearTimeout(b.t);
    b.t = setTimeout(() => {
      b.textContent = was;
    }, 2000);
  };

/* operating system switch */
const setOS = (o) => {
  root.dataset.os = o;
  for (const b of $$('.os button')) b.setAttribute('aria-pressed', b.dataset.os === o);
};
setOS(/Win/i.test(navigator.userAgent) ? 'win' : 'unix');
for (const b of $$('.os button')) b.onclick = () => setOS(b.dataset.os);

/* install tabs */
const tabs = $$('[role=tab]');
const pick = (t, focus) => {
  for (const x of tabs) {
    const on = x === t;
    x.setAttribute('aria-selected', on);
    x.tabIndex = on ? 0 : -1;
    $('#' + x.getAttribute('aria-controls')).hidden = !on;
  }
  if (focus) t.focus();
};
tabs.forEach((t, i) => {
  t.onclick = () => {
    pick(t);
    history.replaceState(null, '', '#' + t.id);
  };
  t.onkeydown = (e) => {
    const d = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[e.key];
    if (d) {
      e.preventDefault();
      const next = tabs[(i + d + tabs.length) % tabs.length];
      pick(next, true);
      history.replaceState(null, '', '#' + next.id);
    }
  };
});
const jump = () => {
  const t = tabs.find((t) => '#' + t.id === location.hash);
  if (t) {
    pick(t);
    $('.board').scrollIntoView();
  }
  return t;
};
if (!jump()) pick(tabs[0]);
addEventListener('hashchange', jump);
for (const a of $$('a[href^="#"]'))
  a.addEventListener('click', () => {
    if (a.hash === location.hash) jump();
  });

/* star count, once there are enough to mention; the link works without it */
const stars = new IntersectionObserver(async (es) => {
  if (!es[0].isIntersecting) return;
  stars.disconnect();
  try {
    const n = (await (await fetch(`https://api.github.com/repos${$('.github').pathname}`)).json())
      .stargazers_count;
    if (n >= 10) $('#stars').textContent = ` (${n.toLocaleString('en')} stars)`;
  } catch {}
});
stars.observe($('#end'));

const put = (to, n, a, t) => {
  const e = document.createElementNS(NS, n);
  for (const k in a) e.setAttribute(k, a[k]);
  if (t) e.textContent = t;
  to.append(e);
  return e;
};
/* lookup times as elevation profiles: a smoothed count, tinted by height like a relief map, one tick per lookup */
const box = $('#ridges'),
  tip = $('#tip'),
  rows = $$('.ridge svg'),
  CAP = DATA.max;
function drawRidges() {
  rows.forEach((s, r) => {
    const g = DATA.groups[r],
      last = r === 2,
      W = s.clientWidth,
      H = s.clientHeight - (last ? 32 : 0);
    if (!W) return;
    s.textContent = '';
    s.setAttribute('viewBox', `0 0 ${W} ${s.clientHeight}`);
    const add = (n, a, t) => put(s, n, a, t),
      x = (v) => 4 + ((W - 24) * Math.min(v, CAP)) / CAP,
      base = H - 18,
      top = 20,
      step = W < 460 ? 20 : 10;
    for (let v = 0; v <= CAP; v += step) {
      add('line', { x1: x(v), x2: x(v), y1: 0, y2: H, stroke: 'var(--hair)' });
      if (last)
        add(
          'text',
          { x: x(v), y: H + 22, 'text-anchor': v ? (v === CAP ? 'end' : 'middle') : 'start' },
          v + (v ? ' s' : ''),
        );
    }
    const bw = r === 0 ? 0.45 : r === 1 ? 0.8 : 1.5,
      n = 320,
      d = [];
    for (let i = 0; i <= n; i++) {
      const t = (CAP * i) / n;
      let z = 0;
      for (const [v] of g.pts)
        z += Math.exp(-(((t - v) / bw) ** 2) / 2) + Math.exp(-(((t + v) / bw) ** 2) / 2);
      d.push(z);
    }
    const hi = Math.max(...d),
      y = (z) => base - ((base - top) * z) / hi;
    let p = '';
    d.forEach((z, i) => (p += `${i ? 'L' : 'M'}${x((CAP * i) / n).toFixed(1)} ${y(z).toFixed(1)}`));
    const id = 'band' + r,
      def = add('defs', {}),
      gr = put(def, 'linearGradient', {
        id,
        gradientUnits: 'userSpaceOnUse',
        x1: 0,
        x2: 0,
        y1: base,
        y2: top,
      }),
      N = 6;
    for (let k = 0; k < N; k++)
      for (const o of [k / N, (k + 1) / N])
        put(gr, 'stop', { offset: o, 'stop-color': g.c, 'stop-opacity': 0.16 + (0.74 * k) / (N - 1) });
    add('path', { d: p + `L${x(CAP)} ${base}L${x(0)} ${base}Z`, fill: `url(#${id})` });
    add('path', { d: p, fill: 'none', stroke: g.c, 'stroke-width': 1.5, 'stroke-linejoin': 'round' });
    for (const [v, ok, t] of g.pts) {
      const e = ok
        ? add('line', {
            x1: x(v),
            x2: x(v),
            y1: base + 5,
            y2: base + 13,
            stroke: g.c,
            'stroke-opacity': 0.55,
            'stroke-width': 1.5,
          })
        : add('path', {
            d: `M${x(v) - 4} ${base + 5}l8 8m0-8l-8 8`,
            stroke: 'var(--ink)',
            'stroke-width': 2.5,
          });
      e.dataset.x = x(v);
      e.dataset.tip = `${t}\n${v.toFixed(1)}s, ${ok ? 'right' : 'wrong'}`;
    }
    add('line', {
      x1: x(g.med),
      x2: x(g.med),
      y1: y(d[Math.round((g.med / CAP) * n)]),
      y2: base,
      stroke: 'var(--ink)',
      'stroke-width': 1.5,
    });
    add('circle', {
      cx: x(g.med),
      cy: base,
      r: 4.5,
      fill: 'var(--paper)',
      stroke: 'var(--ink)',
      'stroke-width': 2,
    });
    const over = g.pts.filter((q) => q[0] > CAP);
    if (over.length)
      add(
        'text',
        { x: x(CAP), y: base - 40, 'text-anchor': 'end' },
        `${over.length} took longer, up to ${Math.round(Math.max(...over.map((q) => q[0])))}s`,
      );
  });
}
const plotSize = new ResizeObserver(drawRidges);
plotSize.observe(box);
box.addEventListener('pointermove', (e) => {
  const s = e.target.closest('.ridge')?.querySelector('svg');
  if (!s) {
    tip.style.opacity = 0;
    return;
  }
  const sr = s.getBoundingClientRect(),
    px = e.clientX - sr.x;
  let best = null,
    bd = 10;
  for (const c of s.querySelectorAll('[data-tip]')) {
    const q = Math.abs(c.dataset.x - px);
    if (q < bd) {
      bd = q;
      best = c;
    }
  }
  if (!best) {
    tip.style.opacity = 0;
    return;
  }
  const b = box.getBoundingClientRect();
  tip.textContent = best.dataset.tip;
  tip.style.opacity = 1;
  tip.style.left = Math.max(0, Math.min(sr.x - b.x + +best.dataset.x - 20, b.width - tip.offsetWidth)) + 'px';
  tip.style.top = best.getBoundingClientRect().y - b.y - tip.offsetHeight - 12 + 'px';
});
box.addEventListener('pointerleave', () => {
  tip.style.opacity = 0;
});
