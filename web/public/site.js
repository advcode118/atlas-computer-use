import { setupDemo } from './demo.js';

const DATA = JSON.parse(document.querySelector('#data').textContent);
const $ = (s) => document.querySelector(s),
  $$ = (s) => [...document.querySelectorAll(s)],
  root = document.documentElement;
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');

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

setupDemo(DATA.demo, reducedMotion);

const hero = $('.hero');
const planet = $('.planet');
const motion = $('.motion');
motion.onclick = () => {
  const paused = hero.classList.toggle('paused');
  motion.setAttribute('aria-label', `${paused ? 'Resume' : 'Pause'} globe animation`);
  planet.style.translate = '';
};
hero.onpointermove = (event) => {
  if (event.pointerType !== 'mouse' || reducedMotion.matches || hero.classList.contains('paused')) return;
  const bounds = hero.getBoundingClientRect();
  const dx = (event.clientX / bounds.width - 0.5) * 16;
  const dy = ((event.clientY - bounds.top) / bounds.height - 0.5) * 12;
  planet.style.translate = `${dx}px ${dy}px`;
};
hero.onpointerleave = () => {
  planet.style.translate = '';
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

/* install tabs (scoped to .board so workflow code tabs stay independent) */
const tabs = $$('.board [role=tab]');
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

/* workflow code example tabs */
const codeTabs = $$('.code-tabs [role=tab]');
const pickCode = (t, focus) => {
  for (const x of codeTabs) {
    const on = x === t;
    x.setAttribute('aria-selected', on);
    x.tabIndex = on ? 0 : -1;
    $('#' + x.getAttribute('aria-controls')).hidden = !on;
  }
  if (focus) t.focus();
};
codeTabs.forEach((t, i) => {
  t.onclick = () => pickCode(t);
  t.onkeydown = (e) => {
    const d = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
    if (d) {
      e.preventDefault();
      pickCode(codeTabs[(i + d + codeTabs.length) % codeTabs.length], true);
    }
  };
});
if (codeTabs.length) pickCode(codeTabs[0]);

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
