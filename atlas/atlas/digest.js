// Page digest: everything the mapper needs from one page, computed in the browser.
// Selectors here are the ONLY selectors a sub-agent may choose from.
() => {
  const MAXT = 120;
  const txt = (el) => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  const cut = (s, n = MAXT) => (s.length > n ? s.slice(0, n) + '…' : s);
  const okClass = (c) => c && c.length < 40 && !/\d{4,}|^(active|selected|hover|focus|open|current|visible|hidden|js-)/i.test(c)
    && !/^[a-z]{1,3}-[A-Za-z0-9]{5,}$/.test(c);
  // Generated ids (e.g. Parsoid's mwAQ, mwDHw) differ per page: a short lowercase prefix + a short mixed-case tail.
  const genId = (id) => /^[a-z]{0,3}[A-Za-z0-9]{1,6}$/.test(id) && /[A-Z0-9]/.test(id.replace(/^[a-z]{0,3}/, '')) && !/^[a-z]+$/.test(id);
  const okId = (id) => id && id.length < 50 && (id.length >= 5 || /[-_]/.test(id)) && !/\d{3,}|^[0-9]|[:.]/.test(id) && !genId(id);
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const chrome = (el) => !!el.closest('nav, [role=navigation], [aria-hidden=true], .vector-menu, .vector-dropdown, .mw-portlet, form, label');
  const esc = (s) => (window.CSS && CSS.escape ? CSS.escape(s) : s);
  const qattr = (s) => String(s || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"')
    .replace(/\n/g, '\\a ').replace(/\r/g, '\\d ').replace(/\f/g, '\\c ');
  const one = (el) => {
    const tag = el.tagName.toLowerCase();
    if (okId(el.id)) return tag + '#' + esc(el.id);
    const cls = [...el.classList].filter(okClass).slice(0, 2).map((c) => '.' + esc(c)).join('');
    return tag + cls;
  };
  const count = (sel, root = document) => { try { return root.querySelectorAll(sel).length; } catch (e) { return -1; } };
  // Shortest ancestor-chain selector (ids and stable classes, no nth-child) that matches `want` elements.
  const uniq = (el, root = document, maxDepth = 5) => {
    let parts = [one(el)];
    let sel = parts[0];
    if (count(sel, root) === 1) return sel;
    let cur = el.parentElement;
    for (let d = 0; cur && cur !== root && d < maxDepth; d++, cur = cur.parentElement) {
      const p = one(cur);
      if (p === cur.tagName.toLowerCase() && !['main', 'article', 'header', 'footer', 'nav', 'aside', 'table', 'form', 'ul', 'ol', 'dl', 'section'].includes(p)) continue;
      sel = p + ' ' + sel;
      if (count(sel, root) === 1) return sel;
      if (p.includes('#')) break;
    }
    return sel;
  };
  const selectUniq = (s) => {
    const aria = s.getAttribute('aria-label') || '';
    const candidates = [];
    if (okId(s.id)) candidates.push('select#' + esc(s.id));
    if (s.name) candidates.push('select[name="' + qattr(s.name) + '"]');
    if (aria) candidates.push('select[aria-label="' + qattr(aria) + '"]');
    for (const sel of candidates) if (count(sel) === 1) return sel;
    const parts = [];
    for (let el = s; el && el.nodeType === 1 && el !== document.documentElement; el = el.parentElement) {
      let part = el.tagName.toLowerCase();
      if (el === s) {
        if (okId(el.id)) part += '#' + esc(el.id);
        else if (el.name) part += '[name="' + qattr(el.name) + '"]';
        else if (aria) part += '[aria-label="' + qattr(aria) + '"]';
      } else if (okId(el.id)) part += '#' + esc(el.id);
      const parent = el.parentElement;
      if (parent) {
        const same = [...parent.children].filter((c) => c.tagName === el.tagName);
        const index = same.indexOf(el) + 1;
        if (index > 0 && (same.length > 1 || el === s)) part += ':nth-of-type(' + index + ')';
      }
      parts.unshift(part);
    }
    const path = parts.join(' > ');
    return count(path) === 1 ? path : null;
  };
  let main = document.body;
  for (const s of ['main', '[role=main]', '#content', '#main', '#bodyContent', '.page_inner', '.content']) {
    const m = document.querySelector(s);
    if (m && txt(m).length > 200) { main = m; break; }
  }
  const out = { url: location.href, title: document.title, lang: document.documentElement.lang || '' };
  out.body_classes = [...document.body.classList].filter(okClass).slice(0, 30);

  // Skeleton: structural tokens used for clustering and fingerprints.
  const sk = new Set();
  let n = 0;
  for (const el of document.body.querySelectorAll('*')) {
    if (++n > 6000) break;
    const tag = el.tagName.toLowerCase();
    if (['script', 'style', 'svg', 'path', 'noscript', 'br', 'span', 'b', 'i', 'em', 'strong'].includes(tag)) continue;
    if (okId(el.id)) sk.add(tag + '#' + el.id);
    for (const c of el.classList) if (okClass(c)) sk.add(tag + '.' + c);
  }
  out.skeleton = [...sk].slice(0, 1500);

  // Heading groups: "the sections of this page" as a list candidate (selector general across instances).
  const mainSel = main === document.body ? 'body' : one(main);
  out.heading_groups = ['h2', 'h3'].map((h) => ({ item_sel: mainSel + ' ' + h, count: count(mainSel + ' ' + h),
    samples: [...main.querySelectorAll(h)].slice(0, 6).map((e) => cut(txt(e), 40)) })).filter((g) => g.count >= 2);
  out.headings = [...main.querySelectorAll('h1, h2, h3')].slice(0, 14).map((h) => ({ sel: uniq(h), tag: h.tagName.toLowerCase(), text: cut(txt(h), 80) }));

  // Repeated item groups (lists of products, results, links).
  const groups = [];
  const seen = new Set();
  for (const parent of main.querySelectorAll('*')) {
    if (parent.children.length < 3 || chrome(parent) || !vis(parent)) continue;
    const sig = {};
    for (const ch of parent.children) { const s = one(ch); (sig[s] = sig[s] || []).push(ch); }
    for (const [s, items] of Object.entries(sig)) {
      if (items.length < 3) continue;
      const itemSel = uniq(parent) + ' > ' + s;
      if (seen.has(itemSel) || count(itemSel) < 3) continue;
      const sample = items[0];
      if (!txt(sample)) continue;
      seen.add(itemSel);
      // Fields: leaf-ish descendants with text, link or image alt, as selectors relative to the item.
      const fields = [];
      const fseen = new Set();
      for (const d of sample.querySelectorAll('*')) {
        const t = txt(d);
        const tag = d.tagName.toLowerCase();
        const cell = sample.tagName === 'TR' && d.parentElement === sample && (tag === 'td' || tag === 'th');
        const hasAttr = d.getAttribute('title') || d.getAttribute('alt') || d.getAttribute('href');
        if (!t && !hasAttr && !d.className) continue;
        if (d.children.length > 2 && tag !== 'a' && !cell) continue;
        let rel = one(d);
        if (fseen.has(rel)) continue;
        if (sample.querySelectorAll(rel).length !== 1) {
          if (!cell) continue;
          rel = `:scope > ${tag}:nth-child(${d.cellIndex + 1})`;
        }
        fseen.add(rel);
        fields.push({ rel, tag, text: cut(t, 60), title: d.getAttribute('title') || undefined, href: d.getAttribute('href') ? cut(d.getAttribute('href'), 80) : undefined,
          cls: d.className && typeof d.className === 'string' ? cut(d.className, 40) : undefined });
        if (fields.length >= 10) break;
      }
      groups.push({ item_sel: itemSel, count: items.length, sample_text: cut(txt(sample), 100), second_text: cut(txt(items[1]), 60), fields });
      if (groups.length >= 12) break;
    }
    if (groups.length >= 12) break;
  }
  out.item_groups = groups;

  // Key-value tables (product info, infoboxes): rows with a header cell then a data cell.
  out.kv_tables = [];
  for (const t of document.querySelectorAll('table, dl')) {
    const rows = [];
    if (t.tagName === 'TABLE') {
      for (const tr of t.querySelectorAll(':scope > tbody > tr, :scope > tr')) {
        const th = tr.querySelector(':scope > th');
        const td = tr.querySelector(':scope > td');
        if (th && td && txt(th) && txt(td)) rows.push([cut(txt(th), 40), cut(txt(td), 60)]);
      }
    } else {
      for (const dt of t.querySelectorAll(':scope > dt')) { const dd = dt.nextElementSibling; if (dd) rows.push([cut(txt(dt), 40), cut(txt(dd), 60)]); }
    }
    if (rows.length >= 3) out.kv_tables.push({ sel: uniq(t), rows: rows.slice(0, 14), n_rows: rows.length });
    if (out.kv_tables.length >= 4) break;
  }

  // Short text leaves in the main content (prices, ratings, counts, titles).
  const leaves = [];
  const lseen = new Set();
  for (const el of main.querySelectorAll('*')) {
    if (leaves.length >= 40) break;
    const tag = el.tagName.toLowerCase();
    if (['script', 'style', 'a', 'li', 'td', 'tr', 'tbody', 'table', 'ul', 'ol', 'input', 'label', 'button', 'select', 'header'].includes(tag)) continue;
    if (chrome(el) || !vis(el) || el.closest('sup')) continue;
    if (el.children.length === 1 && txt(el.children[0]) === txt(el) && tag === 'div') continue;  // wrapper
    if (!(el.id || el.className) && !/^h[1-4]$|^p$/.test(tag)) continue;
    if (el.closest('table')) continue;
    const t = txt(el);
    const classOnly = !t && typeof el.className === 'string' && el.classList.length >= 2 && el.children.length <= 6;
    if ((!t && !classOnly) || (t.length > 160 && tag !== 'p') || t.length > 3000 || el.children.length > 6) continue;
    const sel = uniq(el);
    if (lseen.has(sel)) continue;
    const c = count(sel);
    if (c < 1 || c > 3) continue;
    lseen.add(sel);
    leaves.push({ sel, text: cut(t, 80), count: c, cls: typeof el.className === 'string' ? cut(el.className, 40) : '' });
  }
  out.text_leaves = leaves;

  const emailish = (x) => /[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/i.test(x || '');
  const tokenish = (x) => /[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}/.test(x || '');
  const secretish = (x) => /\b(?:(?:sk|pk|xox[baprs]?|ghp|github_pat|bearer|token|apikey|api key)[-_ ][a-z0-9_-]{8,}|(?:akia|asia)[a-z0-9]{12,})/i.test(x || '');
  const opaqueCandidate = (s) => {
    if (s.length < 24 || new Set(s).size < 8) return false;
    if (/^[a-f0-9-]{24,}$/i.test(s)) return true;
    if (s.length < 32 || !/^[A-Za-z0-9+/_-]{32,}={0,2}$/.test(s)) return false;
    const variety = [/[a-z]/, /[A-Z]/, /\d/].filter((rx) => rx.test(s)).length;
    return variety >= 2 || (s.length >= 40 && !s.includes('-') && !s.includes('_'));
  };
  const opaqueish = (x) => {
    const s = (x || '').trim();
    if (!s) return false;
    if (/^\d{9,}$/.test(s)) return true;
    return (s.match(/[A-Za-z0-9+/_-]{24,}={0,2}/g) || []).some(opaqueCandidate);
  };
  const accountish = (x) => /^(acct|account|user|customer|client|member|payment|card|billing|shipping)(?:[-_ :]?(?:id|number|no))?[-_ :]?[a-z0-9]{3,}$/i.test((x || '').trim());
  const optionLabel = (o) => (o.label || o.textContent || '').trim();
  const privateOption = (o) => [o.value || '', o.text || '', optionLabel(o)].some((x) => emailish(x) || tokenish(x) || secretish(x) || opaqueish(x) || accountish(x));

  // Forms (GET forms are safe to probe; POST forms are never submitted by the mapper).
  // Forms. Many demo/SPA pages put inputs in a <div>, not a <form>: treat main as a pseudo-form if it has 2+ inputs outside forms.
  const formEls = [...document.querySelectorAll('form')].filter((f) => vis(f));
  const loose = [...main.querySelectorAll('input, select, textarea')].filter((i) => !i.closest('form') && i.type !== 'hidden' && vis(i));
  // The pseudo-form is the smallest element holding all those inputs and a button (a booking widget <div>), not the
  // whole of main: main's first button can be a carousel dot or a cookie banner.
  if (loose.length >= 2) {
    let box = loose[0].parentElement;
    while (box && box !== main && !loose.every((i) => box.contains(i))) box = box.parentElement;
    while (box && box !== main && !box.querySelector('button, input[type=submit], input[type=image]')) box = box.parentElement;
    formEls.push(box && main.contains(box) ? box : main);
  }
  // The form's submit control, by priority. One querySelector with a selector list returns the first match in DOM
  // order, so a type=button helper ("use my location") placed before the real submit button used to win. The DOM
  // .type property is used (case-insensitive; a <button> with no or an invalid type is a submit), and a visible
  // control beats a hidden duplicate (mobile/desktop copies).
  const submitOf = (f) => {
    const all = [...f.querySelectorAll('button, input')].filter((b) => (b.tagName === 'BUTTON' && b.type !== 'reset') || ['submit', 'image', 'button'].includes(b.type));
    const isSubmit = (b) => b.type === 'submit' || b.type === 'image';
    const said = (b) => !!((b.innerText || b.value || '').trim());  // a labelled control beats an icon-only one
    const tiers = [(b) => isSubmit(b) && vis(b) && said(b), (b) => isSubmit(b) && vis(b),
      (b) => b.tagName === 'BUTTON' && vis(b) && said(b), (b) => b.tagName === 'BUTTON' && vis(b), (b) => vis(b),
      isSubmit, (b) => b.tagName === 'BUTTON', () => true];
    for (const t of tiers) {
      const b = all.find(t);
      if (b) return b;
    }
    return null;
  };
  // Widget hints for inputs that are not typed into plainly (general, no site names): a read-only input whose
  // value comes from a calendar popup next to it, and a text box with an autocomplete list next to it.
  const dayCells = (root) => [...root.querySelectorAll('td, span, button, div, a, [role=gridcell]')]
    .filter((e) => /^\d{1,2}$/.test((e.textContent || '').trim()) && e.children.length === 0).length;
  // the input's own wrappers only: at most 3 levels up, never above its <form> or <body>, at most 400 nodes each
  const near = (i, test) => { let p = i.parentElement;
    for (let k = 0; k < 3 && p && p !== document.body; k++, p = p.parentElement) {
      const hit = [...p.querySelectorAll('*')].slice(0, 400).find((e) => !e.contains(i) && test(e));
      if (hit) return hit;
      if (p.tagName === 'FORM') break;
    }
    return null; };
  const calLike = (e) => ['DIV', 'TABLE', 'TBODY', 'SECTION'].includes(e.tagName) && e.getElementsByTagName('*').length < 600
    && dayCells(e) >= 28 && dayCells(e) <= 45;
  const widgetOf = (i) => {
    if (i.tagName === 'SELECT') {
      const ph = [...i.options].find((o) => o.matches(':disabled') && (o.selected || o.hidden));
      if (!ph) return null;
      return privateOption(ph) ? {kind: 'select'} : {kind: 'select', placeholder: cut(optionLabel(ph), 20)};
    }
    if (i.readOnly && !['hidden', 'checkbox', 'radio', 'submit', 'button'].includes(i.type)) {
      const cal = near(i, calLike);
      return {kind: cal ? 'datepicker' : 'readonly', popup: cal ? uniq(cal) : null};
    }
    if (['text', 'search', ''].includes(i.type)) {
      const lid = i.getAttribute('aria-controls') || i.getAttribute('aria-owns') || i.getAttribute('list');
      const lst = lid ? document.getElementById(lid)
        : near(i, (e) => e.tagName !== 'INPUT' && /autocomplete|typeahead|suggest|listbox|combobox/i.test((e.id || '') + ' ' + (e.className || '') + ' ' + (e.getAttribute('role') || '')));
      if (lst || i.getAttribute('role') === 'combobox' || i.getAttribute('aria-autocomplete'))
        return {kind: 'typeahead', popup: lst ? uniq(lst) : null};
    }
    return null;
  };
  const labelOf = (i) => cut(((i.labels && i.labels[0] && txt(i.labels[0])) || (i.closest('label') && txt(i.closest('label'))) || ''), 50);
  out.forms = formEls.map((f) => ({
    sel: uniq(f), method: (f.getAttribute('method') || 'get').toLowerCase(), action: f.getAttribute('action') || '',
    inputs: [...f.querySelectorAll('input, select, textarea')].filter((i) => i.type !== 'hidden').slice(0, 24).map((i) => ({
      sel: uniq(i), visible: vis(i), name: i.name || '', id: i.id || '', type: i.type || i.tagName.toLowerCase(), placeholder: i.placeholder || '', aria: i.getAttribute('aria-label') || '',
      label: labelOf(i),
      value: (i.type === 'radio' || i.type === 'checkbox') ? (i.value || '') : '',
      options: i.tagName === 'SELECT' && ![...i.options].some(privateOption) ? [...i.options].filter((o) => !(o.matches(':disabled') && o.hidden)).slice(0, 15).map((o) => cut(optionLabel(o), 30) + (o.matches(':disabled') ? ' (disabled)' : '')) : undefined,
      readonly: !!i.readOnly, widget: widgetOf(i) })),
    hidden: [...f.querySelectorAll('input[type=hidden]')].slice(0, 6).map((i) => [i.name, cut(i.value || '', 30)]),
    ...((b) => ({ submit: b ? uniq(b) : null, submit_text: b ? cut(txt(b) || b.value || '', 30) : null }))(submitOf(f)),
  }));

  // Standalone selects: client-side filter/sort controls are often outside a real <form> (or in a form with no
  // submit control). Capture labels and bounded option values so mapping can expose them without touching them.
  const normWords = (x) => (x || '').replace(/([a-z0-9])([A-Z])/g, '$1 $2').toLowerCase().replace(/[^a-z0-9]+/g, ' ');
  const sensitiveControl = (x) => /\b(password|passwd|passphrase|credential|secret|token|otp|2fa|auth|authentication|authorization|login|log in|signin|sign in|api key|apikey|payment|card|billing|shipping|checkout|account)\b/.test(normWords(x));
  const loginChallengeText = (x) => /\b(login|log in|signin|sign in|auth|authentication|authorization|challenge|captcha)\b/.test(normWords(x));
  const controlsOf = (f) => {
    const controls = [...f.querySelectorAll('button, input, select, textarea, [role=button]')];
    for (const c of document.querySelectorAll('[form]')) if (c.form === f && !controls.includes(c)) controls.push(c);
    return controls;
  };
  const strictSubmit = (f) => controlsOf(f).some((b) => ['submit', 'image'].includes(b.type));
  const riskyButtonLabel = (c) => {
    const type = (c.type || '').toLowerCase();
    const buttonish = c.tagName === 'BUTTON' || (c.getAttribute('role') || '').toLowerCase() === 'button'
      || (c.tagName === 'INPUT' && ['button', 'submit', 'image', 'reset'].includes(type));
    if (!buttonish || !vis(c)) return false;
    const label = [c.innerText, c.textContent, c.value, c.getAttribute('aria-label')].filter(Boolean).join(' ');
    return /\b(checkout|purchase|pay|payment|order|delete)\b/.test(normWords(label));
  };
  const riskyForm = (f) => {
    if (!f) return false;
    if ((f.getAttribute('method') || 'get').toLowerCase() !== 'get') return true;
    if (strictSubmit(f)) return true;  // ordinary mapped forms already own these controls
    if (controlsOf(f).some(riskyButtonLabel)) return true;
    const bits = [f.id, f.name, f.getAttribute('action'), f.getAttribute('aria-label'), typeof f.className === 'string' ? f.className : ''];
    for (const c of controlsOf(f)) bits.push(c.name, c.id, c.type, c.getAttribute('aria-label'));
    return /\b(checkout|payment|card|billing|shipping|login|log in|signin|sign in|commit|password|passwd|auth|authentication|credential)\b/.test(normWords(bits.join(' ')));
  };
  const ownerForms = (s) => {
    const forms = [];
    if (s.form) forms.push(s.form);
    const close = s.closest('form');
    if (close && !forms.includes(close)) forms.push(close);
    return forms;
  };
  const loginishForm = [...document.querySelectorAll('form')].some((f) => {
    const bits = [f.id, f.name, f.getAttribute('action'), typeof f.className === 'string' ? f.className : ''];
    for (const c of controlsOf(f)) {
      bits.push(c.name, c.id, c.type, c.getAttribute('aria-label'), (c.innerText || c.value || '').slice(0, 40));
    }
    return loginChallengeText(bits.join(' '));
  });
  const headingText = [...document.querySelectorAll('h1, h2, h3, [role=heading]')].slice(0, 12).map(txt).join(' ');
  const loginRoute = /\/(log-?in|sign-?in|signin|login|auth|sso)(\/|$|\?|\.)/i;
  const loginUrl = loginRoute.test(location.pathname) || loginRoute.test(location.hash || '');
  const challengeTitle = /just a moment|robot challenge|attention required|access denied|are you a robot|checking your browser|verify you are human|captcha|ddos protection|request blocked/i.test(document.title || '');
  const loginPage = !!document.querySelector('input[type=password]') || loginishForm || loginChallengeText(document.title + ' ' + headingText);
  const suppressSelectControls = loginPage || loginUrl || challengeTitle;
  const exactOptions = (s) => [...s.options].filter((o) => !o.matches(':disabled')).map((o) => {
    const value = o.value || '';
    return value.length <= 64 ? { value, label: cut(optionLabel(o), 40) } : null;
  }).filter(Boolean).slice(0, 15);
  out.select_controls = suppressSelectControls ? [] : [...document.querySelectorAll('select')].map((s) => {
    if (!vis(s) || s.matches(':disabled')) return null;
    if (ownerForms(s).some(riskyForm)) return null;
    const label = labelOf(s);
    const hint = [s.name, s.id, s.getAttribute('aria-label'), label, typeof s.className === 'string' ? s.className : ''].join(' ');
    if (sensitiveControl(hint) || [...s.options].some(privateOption)) return null;
    const sel = selectUniq(s);
    return sel ? {
      sel, name: s.name || '', id: s.id || '', aria: s.getAttribute('aria-label') || '', label,
      cls: typeof s.className === 'string' ? cut(s.className, 60) : '', multiple: !!s.multiple,
      options: exactOptions(s),
    } : null;
  }).filter(Boolean).slice(0, 24);

  // Link groups: links bucketed by a GENERAL container selector (same on every instance of a template),
  // e.g. "div.mw-category-group a" or "article.product_pod a". Used for connectors (no LLM).
  const lg = {};
  const box = (c) => {
    const tag = c.tagName.toLowerCase();
    if (okId(c.id)) return tag + '#' + esc(c.id);
    const cls = [...c.classList].filter(okClass).slice(0, 2).map((x) => '.' + esc(x)).join('');
    return cls ? tag + cls : null;
  };
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href;
    if (!href || href.startsWith('javascript:') || (href.includes('#') && href.split('#')[0] === location.href.split('#')[0])) continue;
    let c = a.parentElement, cs = null;
    while (c && c !== document.body && !(cs = box(c))) c = c.parentElement;
    const linkSel = (cs || 'body') + ' ' + one(a);
    const g = (lg[linkSel] = lg[linkSel] || { sel: linkSel, hrefs: [], texts: [] });
    if (g.hrefs.length < 80) { g.hrefs.push(href); g.texts.push(cut(txt(a) || a.getAttribute('title') || '', 50)); }
  }
  out.link_groups = Object.values(lg).filter((g) => count(g.sel) > 0).sort((a, b) => b.hrefs.length - a.hrefs.length).slice(0, 120);
  out.buttons = [...main.querySelectorAll('button, [role=button]')].slice(0, 10).map((b) => ({ sel: uniq(b), text: cut(txt(b), 40) }));
  return out;
}
