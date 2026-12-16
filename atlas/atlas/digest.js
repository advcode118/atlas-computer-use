// Page digest: everything the mapper needs from one page, computed in the browser.
// Selectors here are the ONLY selectors a sub-agent may choose from.
() => {
  const MAXT = 120;
  const txt = (el) => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
  const cut = (s, n = MAXT) => (s.length > n ? s.slice(0, n) + '…' : s);
  const slug = (s) => ((s || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 30));
  const HIDDEN_VALUE_MAX = 120;
  const SENSITIVE_HIDDEN = /csrf|xsrf|token|auth|secret|password|passwd|session|key|nonce|state|sig|jwt|cookie|email|user|account/i;
  const hiddenEntry = (method, i) => {
    const name = i.name || '';
    if (!name || SENSITIVE_HIDDEN.test(name)) return null;
    return method === 'get' && typeof i.value === 'string' && i.value.length <= HIDDEN_VALUE_MAX ? [name, i.value] : [name];
  };
  const okClass = (c) => c && c.length < 40 && !/\d{4,}|^(active|selected|hover|focus|open|current|visible|hidden|js-)/i.test(c)
    && !/^[a-z]{1,3}-[A-Za-z0-9]{5,}$/.test(c);
  // Generated ids (e.g. Parsoid's mwAQ, mwDHw) differ per page: a short lowercase prefix + a short mixed-case tail.
  const genId = (id) => /^[a-z]{0,3}[A-Za-z0-9]{1,6}$/.test(id) && /[A-Z0-9]/.test(id.replace(/^[a-z]{0,3}/, '')) && !/^[a-z]+$/.test(id);
  const okId = (id) => id && id.length < 50 && (id.length >= 5 || /[-_]/.test(id)) && !/\d{3,}|^[0-9]|[:.]/.test(id) && !genId(id);
  const vis = (el) => { const r = el.getBoundingClientRect(); const cs = getComputedStyle(el); return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const chrome = (el) => !!el.closest('nav, [role=navigation], [aria-hidden=true], .vector-menu, .vector-dropdown, .mw-portlet, form, label');
  const esc = (s) => (window.CSS && CSS.escape ? CSS.escape(s) : s);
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
  out.headings = [...main.querySelectorAll('h1, h2, h3')].slice(0, 20).map((h) => ({ sel: uniq(h), tag: h.tagName.toLowerCase(), text: cut(txt(h), 100) }));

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
      // Columnar table rows additionally carry their column index and header. Scan the first few rows and
      // union the fields: a link or value missing from the first row is still part of the row shape.
      const isRow = sample.tagName === 'TR';
      const table = isRow ? sample.closest('table') : null;
      let columnHeaders = [];
      if (table) {
        let headerCells = [];
        const headRow = table.querySelector('thead tr');
        if (headRow) headerCells = [...headRow.querySelectorAll('th')];
        if (!headerCells.length) {
          const firstRow = table.querySelector('tr');
          const firstCells = firstRow ? [...firstRow.children].filter((c) => ['TD', 'TH'].includes(c.tagName)) : [];
          if (firstCells.length >= 2 && firstCells.every((c) => c.tagName === 'TH')) {
            headerCells = firstCells;
          }
        }
        for (const h of headerCells) columnHeaders[h.cellIndex] = cut(txt(h), 60);
      }
      const fields = [];
      const fseen = new Set();
      const scanRow = (row) => {
        for (const d of row.querySelectorAll('*')) {
          if (fields.length >= 10) return;
          const t = txt(d);
          const tag = d.tagName.toLowerCase();
          const cell = isRow && d.parentElement === row && (tag === 'td' || tag === 'th');
          const columnCell = isRow ? d.closest('td, th') : null;
          const hasAttr = d.getAttribute('title') || d.getAttribute('alt') || d.getAttribute('href');
          if (!t && !hasAttr && !d.className) continue;
          if (d.children.length > 2 && tag !== 'a' && !cell) continue;
          let rel = one(d);
          if (row.querySelectorAll(rel).length !== 1) {
            if (!cell) continue;
            rel = `:scope > ${tag}:nth-child(${d.cellIndex + 1})`;
          }
          if (fseen.has(rel)) continue;
          fseen.add(rel);
          const field = { rel, tag, text: cut(t, 60), title: d.getAttribute('title') || undefined, href: d.getAttribute('href') ? cut(d.getAttribute('href'), 80) : undefined,
            cls: d.className && typeof d.className === 'string' ? cut(d.className, 40) : undefined };
          if (columnCell) {
            field.column_index = columnCell.cellIndex;
            const header = columnHeaders[columnCell.cellIndex] || '';
            if (header) {
              field.header = header;
              const headerSlug = slug(header);
              if (headerSlug) field.name = headerSlug;
            }
          }
          fields.push(field);
        }
      };
      for (const row of (isRow ? items.slice(0, 3) : [sample])) scanRow(row);
      const group = { item_sel: itemSel, count: items.length, sample_text: cut(txt(sample), 100), second_text: cut(txt(items[1]), 60), fields };
      if (columnHeaders.some((h) => h)) group.table_headers = columnHeaders.map((h) => h || '');
      groups.push(group);
      if (groups.length >= 12) break;
    }
    if (groups.length >= 12) break;
  }
  out.item_groups = groups;

  // Key-value structures (product info, infoboxes): rows with a header cell then a data cell,
  // two-column label/value rows, and dt/dd pairs whether or not a wrapper div is used.
  out.kv_tables = [];
  for (const t of document.querySelectorAll('table, dl')) {
    const rows = [];
    if (t.tagName === 'TABLE') {
      for (const tr of t.querySelectorAll(':scope > tbody > tr, :scope > tr')) {
        const cells = [...tr.children].filter((c) => ['TD', 'TH'].includes(c.tagName));
        const th = cells.find((c) => c.tagName === 'TH');
        const td = cells.find((c) => c.tagName === 'TD');
        if (th && td && txt(th) && txt(td)) {
          rows.push([cut(txt(th), 40), cut(txt(td), 60)]);
        } else if (cells.length === 2 && cells.every((c) => c.tagName === 'TD') && txt(cells[0]) && txt(cells[1])) {
          rows.push([cut(txt(cells[0]), 40), cut(txt(cells[1]), 60)]);
        }
      }
    } else {
      const pushPair = (dt, dd) => {
        if (dt && dd && dt.tagName === 'DT' && dd.tagName === 'DD' && txt(dt) && txt(dd)) {
          rows.push([cut(txt(dt), 40), cut(txt(dd), 60)]);
        }
      };
      for (const child of t.children) {
        if (child.tagName === 'DT') {
          let dd = child.nextElementSibling;
          while (dd && dd.tagName !== 'DD') dd = dd.nextElementSibling;
          pushPair(child, dd);
        } else {
          pushPair(child.querySelector(':scope > dt'), child.querySelector(':scope > dd'));
        }
      }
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
    if (!(el.id || el.className) && !/^h[1-4]$|^p$|^pre$/.test(tag)) continue;
    if (el.closest('table')) continue;
    const t = txt(el);
    const classOnly = !t && typeof el.className === 'string' && el.classList.length >= 2 && el.children.length <= 6;
    if ((!t && !classOnly) || (t.length > 160 && tag !== 'p' && tag !== 'pre') || (t.length > 3000 && tag !== 'pre') || el.children.length > 6) continue;
    const sel = uniq(el);
    if (lseen.has(sel)) continue;
    const c = count(sel);
    if (c < 1 || c > 3) continue;
    lseen.add(sel);
    leaves.push({ sel, text: cut(t, 80), count: c, cls: typeof el.className === 'string' ? cut(el.className, 40) : '' });
  }
  out.text_leaves = leaves;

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
      const ph = [...i.options].find((o) => o.disabled && (o.selected || o.hidden));
      return ph ? {kind: 'select', placeholder: cut(ph.text, 20)} : null;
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
  out.forms = formEls.map((f) => {
    const method = (f.getAttribute('method') || 'get').toLowerCase();
    return {
      sel: uniq(f), method, action: f.getAttribute('action') || '',
      inputs: [...f.querySelectorAll('input, select, textarea')].filter((i) => i.type !== 'hidden').slice(0, 24).map((i) => ({
        sel: uniq(i), visible: vis(i), name: i.name || '', id: i.id || '', type: i.type || i.tagName.toLowerCase(), placeholder: i.placeholder || '', aria: i.getAttribute('aria-label') || '',
        label: cut(((i.labels && i.labels[0] && txt(i.labels[0])) || (i.closest('label') && txt(i.closest('label'))) || ''), 50),
        value: (i.type !== 'password' && !(i.getAttribute('autocomplete') || '').toLowerCase().includes('password') && typeof i.value === 'string') ? cut(i.value, 40) : '',
        options: i.tagName === 'SELECT' ? [...i.options].filter((o) => !(o.disabled && o.hidden)).slice(0, 15).map((o) => cut(o.text, 30) + (o.disabled ? ' (disabled)' : '')) : undefined,
        readonly: !!i.readOnly, widget: widgetOf(i) })),
      hidden: [...f.querySelectorAll('input[type=hidden]')].map((i) => hiddenEntry(method, i)).filter(Boolean).slice(0, 12),
      ...((b) => ({ submit: b ? uniq(b) : null, submit_text: b ? cut(txt(b) || b.value || '', 30) : null }))(submitOf(f)),
    };
  });

  // Link groups: links bucketed by a GENERAL container selector (same on every instance of a template),
  // e.g. "div.mw-category-group a" or "article.product_pod a". Used for connectors (no LLM).
  // Pagination hints and terminal-file metadata travel beside the links; neither causes another fetch.
  const artifactExt = (href) => {
    try {
      const path = new URL(href).pathname.toLowerCase();
      const m = path.match(/\.([a-z0-9]{1,8})$/);
      return m && /^(pdf|zip|tar|gz|tgz|bz2|xz|7z|rar|csv|tsv|xls|xlsx|doc|docx|ppt|pptx|mp3|mp4|avi|mov|iso|dmg|exe|msi)$/.test(m[1]) ? m[1] : '';
    } catch (e) { return ''; }
  };
  const adjacentMeta = (a) => {
    const bits = [];
    const scoped = a.closest('tr, li, dd, div') || a.parentElement;
    if (scoped) {
      for (const child of scoped.children) {
        if (child.contains(a)) continue;
        const t = txt(child);
        if (t && t.length < 90) bits.push(t);
      }
    }
    for (const direction of ['previousSibling', 'nextSibling']) {
      let cur = a[direction];
      for (let i = 0; cur && i < 2; i++, cur = cur[direction]) {
        const t = cur.nodeType === Node.TEXT_NODE ? (cur.nodeValue || '') : txt(cur);
        if (t.trim() && t.length < 90) bits.push(t.trim());
      }
    }
    const nearText = bits.join(' ');
    const date = nearText.match(/\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4})\b/i);
    const size = nearText.match(/\b\d+(?:\.\d+)?\s?(?:[KMGT]i?B|bytes?)\b/i);
    return { date: date ? date[0] : undefined, size: size ? size[0] : undefined };
  };
  const paginationHint = (a) => {
    const rel = (a.getAttribute('rel') || '').toLowerCase().split(/\s+/).filter(Boolean);
    const ariaLabel = a.getAttribute('aria-label') || '';
    const title = a.getAttribute('title') || '';
    const aria = cut(ariaLabel || title, 60);
    const text = cut(txt(a), 40);
    const cssString = (v) => (v || '').replace(/\\/g, '\\\\').replace(/"/g, '\\"');
    const words = (aria + ' ' + text).toLowerCase();
    let tokenText = ((a.id || '') + ' ' + (typeof a.className === 'string' ? a.className : ''));
    let p = a.parentElement;
    for (let depth = 0; p && depth < 3; depth++, p = p.parentElement) {
      tokenText += ' ' + (p.id || '') + ' ' + (typeof p.className === 'string' ? p.className : '');
    }
    const pager = /(?:^|[^a-z])(pager|pagination|pagenav|page-nav|page_nav|pages)(?:[^a-z]|$)/i.test(tokenText);
    const numeric = /^\d{1,4}$/.test(text);
    let kind = '';
    if (rel.includes('next') || /\bnext\b|older|›|»/.test(words)) kind = 'next';
    else if (rel.includes('prev') || rel.includes('previous') || /\bprev(?:ious)?\b|newer|‹|«/.test(words)) kind = 'prev';
    else if (numeric && pager) kind = 'page';
    else if (pager) kind = 'pager';
    if (!kind) return null;
    let suffix = '';
    if (rel.includes('next')) suffix = '[rel~=next]';
    else if (rel.includes('prev') || rel.includes('previous')) suffix = rel.includes('prev') ? '[rel~=prev]' : '[rel~=previous]';
    else if (/next/i.test(ariaLabel)) suffix = `[aria-label="${cssString(ariaLabel)}"]`;
    else if (/prev/i.test(ariaLabel)) suffix = `[aria-label="${cssString(ariaLabel)}"]`;
    else if (/next/i.test(title)) suffix = `[title="${cssString(title)}"]`;
    else if (/prev/i.test(title)) suffix = `[title="${cssString(title)}"]`;
    return { kind, rel: rel.join(' '), aria, text, numeric, pager, suffix };
  };
  out.pagination = [];
  out.terminal_artifacts = [];
  const artifactSeen = new Set();
  const lg = {};
  const box = (c) => {
    const tag = c.tagName.toLowerCase();
    if (okId(c.id)) return tag + '#' + esc(c.id);
    const cls = [...c.classList].filter(okClass).slice(0, 2).map((x) => '.' + esc(x)).join('');
    return cls ? tag + cls : null;
  };
  const hashRoute = (u) => {
    const i = u.indexOf('#');
    return i >= 0 && /^[!/]/.test(u.slice(i + 1));
  };
  for (const a of document.querySelectorAll('a[href]')) {
    const href = a.href;
    const samePageAnchor = href.includes('#') && !hashRoute(href) && href.split('#')[0] === location.href.split('#')[0];
    if (!href || href.startsWith('javascript:') || samePageAnchor) continue;
    const pageHint = paginationHint(a);
    if (pageHint && out.pagination.length < 80) out.pagination.push({ href, ...pageHint });
    const download = a.hasAttribute('download');
    const ext = artifactExt(href) || (download ? artifactExt(a.getAttribute('download') || '') : '');
    if ((ext || download) && !artifactSeen.has(href) && out.terminal_artifacts.length < 120) {
      artifactSeen.add(href);
      out.terminal_artifacts.push({ url: href, text: cut(txt(a) || a.getAttribute('title') || '', 80), ext, ...adjacentMeta(a) });
    }
    let c = a.parentElement, cs = null;
    while (c && c !== document.body && !(cs = box(c))) c = c.parentElement;
    const linkSel = (cs || 'body') + ' ' + one(a);
    const g = (lg[linkSel] = lg[linkSel] || { sel: linkSel, hrefs: [], texts: [], pagination: [], downloads: [] });
    if (g.hrefs.length < 80) {
      g.hrefs.push(href);
      g.texts.push(cut(txt(a) || a.getAttribute('title') || '', 50));
      g.pagination.push(pageHint);
      g.downloads.push(download);
    }
  }
  out.link_groups = Object.values(lg).filter((g) => count(g.sel) > 0).sort((a, b) => b.hrefs.length - a.hrefs.length).slice(0, 120);
  out.buttons = [...main.querySelectorAll('button, [role=button], [role=tab], [role=switch], [role=spinbutton]')]
    .filter((b) => vis(b) && !b.closest('nav, [role=navigation], header, footer'))
    .slice(0, 24)
    .map((b) => ({
      sel: uniq(b),
      tag: b.tagName.toLowerCase(),
      role: b.getAttribute('role') || '',
      text: cut(txt(b), 40),
      aria: cut(b.getAttribute('aria-label') || b.getAttribute('title') || '', 60),
    }));
  out.tables = [];
  for (const t of main.querySelectorAll('table')) {
    if (!vis(t) || chrome(t)) continue;
    let headers = [];
    const headRow = t.querySelector('thead tr');
    if (headRow) headers = [...headRow.querySelectorAll('th, td')].map((c) => cut(txt(c), 60));
    const trs = [...t.querySelectorAll(':scope > tbody > tr, :scope > tr')];
    let start = 0;
    if (!headers.length && trs.length) {
      const firstCells = [...trs[0].children].filter((c) => c.tagName === 'TH' || c.tagName === 'TD');
      if (firstCells.length && firstCells.every((c) => c.tagName === 'TH')) {
        headers = firstCells.map((c) => cut(txt(c), 60));
        start = 1;
      }
    }
    const sample_rows = [];
    for (const tr of trs.slice(start)) {
      if (sample_rows.length >= 3) break;
      const cells = [...tr.children].filter((c) => c.tagName === 'TH' || c.tagName === 'TD').map((c) => cut(txt(c), 80));
      if (cells.some(Boolean)) sample_rows.push(cells.slice(0, 12));
    }
    if (headers.some(Boolean) || sample_rows.length) {
      out.tables.push({ sel: uniq(t), row_count: t.querySelectorAll('tr').length,
                        headers: headers.slice(0, 12), sample_rows });
    }
    if (out.tables.length >= 8) break;
  }
  out.pre_blocks = [];
  for (const p of main.querySelectorAll('pre')) {
    if (!vis(p) || chrome(p)) continue;
    const raw = (p.textContent || '').replace(/\r\n?/g, '\n').replace(/^\n+|\n+$/g, '');
    const lines = raw ? raw.split('\n') : [];
    if (lines.length) out.pre_blocks.push({ sel: uniq(p), line_count: lines.length, lines: lines.slice(0, 40), first_line: 1 });
    if (out.pre_blocks.length >= 3) break;
  }
  out.text_preview = txt(main).slice(0, 3000);
  return out;
}
