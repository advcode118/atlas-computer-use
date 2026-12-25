"""Which steps commit to something (buy, pay, post, send, delete, book), so they can be asked about one at a time.

Three kinds of step: one that only looks, one that sends something ordinary (a sign-in, a filter, adding to a cart), and
one that commits. Approving sends covers the first two; a commit needs its own yes when the caller asks for that (see
``confirm`` in ``Compass.act``). The kind is told from the control's name, the form or dialog it stands in, and, behind
that, from the request itself. It reads English. It is a safeguard and not a proof: a button with no telling name that
sends an untelling request is taken for an ordinary send.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from atlas.compass.pageweb import OPENED_ACTS
from compass.verify import check_safe_request

_COMMIT = re.compile(
    r"^\W*(?:yes\b\W*)?(?:(?:confirm|submit|complete|finish|i want to)\b\W*(?:and |& |to |my |your |the )*)?("
    r"buy|purchase|pay|place (?:my |your |the |an? )?(?:order|bid)|bid|order(?= now|$)|"
    r"(?:book|reserve)(?= now| this| my| your| an?\b| the| it|$)|booking|reservation|payment|donate|transfer|withdraw|"
    r"send|post|publish|tweet|reply|comment(?=$)|application|review(?= and (?:post|publish))|(?:(?<=submit )|(?<=submit my )|(?<=submit your ))review(?=$)|apply now|"
    r"delete|erase|destroy|deactivate|terminate|wipe|empty (?:the )?(?:trash|bin)|"
    r"close (?:my |your |the )?account|cancel (?:my |your |the |this )?(?:subscription|order|booking|account|plan|membership|reservation)|"
    r"unsubscribe|subscribe|e-?sign|sign (?:the |this )?(?:document|contract|agreement)|accept (?:the )?(?:offer|contract)|"
    r"merge|deploy|invite|approve|authori[sz]e)\b", re.I)
_VAGUE = re.compile(r"^\W*(?:submit|confirm|continue|proceed|yes|ok(?:ay)?|finish|complete|done|i?\s*agree|accept|enter)\b.{0,12}$", re.I)
_GRAVE = re.compile(r"are you sure|(?:cannot|can't|can not) be undone|permanently (?:delete|remove|erase)|place (?:my |your |the )?order|"
                    r"(?:order|amount) (?:total|due)|total (?:due|to pay)|payment method", re.I)
_GRAVE_QUESTION = re.compile(_GRAVE.pattern + r"|^\W*(?:really |do you want to )?(?:delete|remove|erase|cancel|buy|pay|send|discard)\b", re.I)
_MESSAGE = re.compile(r"\b(?:message|comment|reply|post|tweet|chat|what's happening|what's on your mind)\b", re.I)
_REQUEST = re.compile(r"[/_-](?:place[-_]?order|purchases?|pay|payments?|charges?|delete|destroy|unsubscribe|subscribe|transfers?|donate)/?$", re.I)
_PAGE_POST = re.compile(r"/(?:orders?|bookings?|reservations?|checkout)/?$", re.I)

# Web components keep their controls and words in shadow roots, which a plain search or innerText leaves out.
DEEP_JS = r"""
  const hostOf = e => { const r = e.getRootNode ? e.getRootNode() : null; return (r && r.host) || null; };
  const closestDeep = (e, sel) => { for (let x = e; x; x = hostOf(x)) { const c = x.closest ? x.closest(sel) : null; if (c) return c; } return null; };
  const rootsIn = top => { const out = []; const look = r => { for (const e of r.querySelectorAll('*')) if (e.shadowRoot) { out.push(e.shadowRoot); look(e.shadowRoot); } };
    if (top.shadowRoot) { out.push(top.shadowRoot); look(top.shadowRoot); } look(top); return out; };
  const allDeep = (top, sel) => [top, ...rootsIn(top)].flatMap(r => [...r.querySelectorAll(sel)]);
  const drawn = c => c.getClientRects().length > 0 || (getComputedStyle(c).display === 'contents' && [...c.querySelectorAll('*')].some(x => x.getClientRects().length));
  const rootText = r => [...r.childNodes].map(c => c.nodeType === 3 ? c.data.trim() : c.nodeType === 1 && !['STYLE', 'SCRIPT', 'SLOT'].includes(c.tagName) && drawn(c) ? c.innerText || '' : '')
    .filter(t => t.trim()).join('\n');
  // what is put into a component's slots from outside ("<x-button>Save</x-button>")
  const slotText = e => [...e.querySelectorAll('slot')].flatMap(s => s.assignedNodes({ flatten: true })).map(n => n.nodeType === 3 ? n.data : n.innerText || n.textContent || '').join(' ');
  const textDeep = x => [x.innerText || x.textContent || '', slotText(x), ...rootsIn(x).map(rootText)].filter(t => t.trim()).join('\n');
"""

# What a control is and stands in: enough to tell what pressing it would do.
STAKES_JS = "(e) => {" + DEEP_JS + r"""
  const txt = (x, n) => (x ? textDeep(x) : '').replace(/\s+/g, ' ').trim().slice(0, n);
  const label = x => (x.getAttribute('aria-label') || (x.tagName === 'INPUT' ? x.value || x.alt : txt(x, 200)) || x.title || '').trim();
  const hit = closestDeep(e, 'a,button,[role=button],[role=menuitem],input,textarea,select,[contenteditable=""],[contenteditable=true]') || e;
  const form = hit.form || closestDeep(hit, 'form'), box = closestDeep(hit, 'dialog,[role=dialog],[role=alertdialog]');
  const go = form && allDeep(form, 'button:not([type=button]):not([type=reset]),input[type=submit],input[type=image]')[0];
  const href = hit.tagName === 'A' ? hit.getAttribute('href') || '' : '';
  return {name: label(hit), link: !!href && !/^(#|javascript:)/i.test(href) && !/^(post|put|patch|delete)$/i.test(hit.dataset.method || ''),
    submit: go ? label(go) : '', box: box ? txt(box, 400) : '', field: hit.getAttribute('aria-label') || hit.getAttribute('placeholder') || '',
    card: !!(form && allDeep(form, '[autocomplete^="cc-"],[name*="cardnumber" i],[name*="card_number" i],[name*="cvv" i],[name*="cvc" i]').length),
    text: hit.isContentEditable || hit.tagName === 'TEXTAREA', form: !!form,
    button: hit.tagName === 'BUTTON' || hit.getAttribute('role') === 'button' || hit.tagName === 'INPUT' && /^(submit|button|image)$/i.test(hit.type)};
}"""


# What a step is for, where sending is not allowed: it "asks" for something the page then shows, it only "looks", or neither is
# beyond doubt. Pages post for all three; only a search or a sum may, and a page's own notes of what was looked at are dropped.
_ASKS = re.compile(r"^\W*(?:search|find(?! out more)|go(?=\W*$)|look ?up|calc|comput|convert|count|encod|decod|encrypt|decrypt|translat|check(?! ?(?:out|in)\b)|show|view|get(?! (?:started|a quote|quote|in touch|the app|access))\b|"
                   r"see\b|display|filter|appl(?:y|ied) (?:the )?filter|sort|factor|revers|generat|solve|evaluat|compar|analy[sz]|test\b|validat|format|"
                   r"such|recherch|chercher|busca|cerca\b|zoek|berechn|calcul|umrechn|c[oó]nvert)", re.I)
_DOES = re.compile(r"\b(?:save|send|post|publish|submit|sign|log ?in|register|join|subscribe|add|create|pay|buy|order|book|reserve|donate|continue|next|apply|reply|comment|upload|delete|remove|vote)\b", re.I)
DOES_FOR_YOU = re.compile(r"^\W*(?:save|send|post|publish|(?:un)?subscribe|follow|delete|vote|donate|buy|pay|(?:create|set|add) (?:an? |my |new )*(?:\w+ )?(?:alert|account|list|reminder))\b", re.I)  # "Save this search" posts to an address that says "search"
_ANSWERS = re.compile(r"^\W*(?:i )?(?:accept|agree|allow|reject|decline|deny|refuse|ok(?:ay)?|got it|only (?:necessary|essential)|(?:necessary|essential) only|continue without|save (?:my )?(?:choices|preferences|settings))\b", re.I)
PURPOSE_JS = "(e) => {" + DEEP_JS + r"""
  const txt = x => (x ? textDeep(x) : '').replace(/\s+/g, ' ').trim(), label = x => (x.getAttribute('aria-label') || (x.tagName === 'INPUT' ? x.value || x.alt : txt(x).slice(0, 200)) || x.title || '').trim();
  const hit = closestDeep(e, 'a,button,[role=button],input,textarea,select,[contenteditable=""],[contenteditable=true]') || e;
  const form = hit.form || closestDeep(hit, 'form') || closestDeep(hit, '[role=form],[role=search],fieldset,section,article'), all = sel => form ? allDeep(form, sel) : [];
  const about = x => [x.getAttribute('aria-label'), x.getAttribute('placeholder'), x.getAttribute('name'), x.id, x.labels && x.labels[0] && x.labels[0].innerText, x.type].filter(Boolean).join(' ');
  const mine = /password|e-?mail|\bphone|\btel\b|first.?name|last.?name|full.?name|your name|surname|address(?!.*(?:ip|url|web))|card.?(?:number|no)|\bcvv|\bcvc\b|message|comment|\breview|feedback|question/i;
  const boxes = all('input:not([type=hidden]):not([type=submit]):not([type=button]),textarea,select'), href = hit.tagName === 'A' ? hit.getAttribute('href') || '' : '';
  return {name: label(hit), link: !!href && !/^(#|javascript:)/i.test(href) && !/^(post|put|patch|delete)$/i.test(hit.dataset.method || ''),
    personal: [...boxes, ...(hit.matches('input,textarea,select') ? [hit] : [])].some(x => ['password', 'email', 'tel', 'file'].includes(x.type) || /^cc-/.test(x.autocomplete || '') || mine.test(about(x))),
    search: hit.matches('input,textarea') && (hit.type === 'search' || hit.matches('[role=combobox],[role=searchbox],[aria-autocomplete=list],[aria-autocomplete=both]') || !!closestDeep(hit, '[role=search]') || /search|find|query|look ?up/i.test(about(hit))),
    opens: /^(true|menu|listbox|tree|grid|dialog)$/.test(hit.getAttribute('aria-haspopup') || '') || hit.hasAttribute('aria-expanded') || hit.getAttribute('role') === 'tab' || hit.tagName === 'SUMMARY' ||
      hit.tagName !== 'A' && /\bdates?\b|calendar|date-?picker|\barriv|\bdepart|check-?(in|out)\b/i.test([label(hit), hit.id, hit.getAttribute('name')].join(' ')),
    long: hit.tagName === 'TEXTAREA' || hit.isContentEditable, buttons: all('button,input[type=submit],input[type=button],input[type=image],[role=button]').map(label).filter(Boolean).slice(0, 60),
    suggested: !!closestDeep(hit, '[class*=autocomplete i],[class*=suggest i],[class*=typeahead i],[id*=autocomplete i],[id*=suggest i]'),
    cookies: ((x) => { for (; x && x !== document.body; x = x.parentElement || hostOf(x)) { const t = txt(x);
      const over = x.getAttribute('role') === 'dialog' || x.getAttribute('aria-modal') === 'true' || ['fixed', 'sticky'].includes(getComputedStyle(x).position);
      if (t.length > 9000) return false; if (t.length > 1500 && !over) continue; if (/\bcookies?\b|\bconsent\b|\bgdpr\b/i.test(t)) return true; } return false; })(hit)};
}"""


def purpose(verb: str, value: str, about: dict[str, Any], notice: bool) -> str:
    """"asks", "looks" or "": see above. ``notice``: the click only answers a cookie notice."""
    name, buttons = str(about.get("name") or ""), [str(b) for b in about.get("buttons") or []]
    if verb == "click" and (notice or about.get("cookies") and _ANSWERS.match(name)):
        return "asks"
    if verb == "click" and about.get("link"):
        return "looks"
    if verb == "click" and about.get("opens") and len(name) <= 160 and not (_COMMIT.match(name) or _DOES.search(name) or _ASKS.match(name) or re.search(r"\b(?:like|follow|favou?rite|react|wish-?list)", name, re.I)):
        return "looks"  # a menu, a calendar, another tab of the page
    if verb == "press" and re.fullmatch(r"(?:shift\+)?tab|escape|(?:arrow|page)(?:up|down|left|right)|home|end", value or "", re.I):
        return "asks" if about.get("search") and not about.get("personal") else "looks"  # moves about, or puts a list away
    if about.get("personal"):
        return ""
    asks, does = any(_ASKS.match(b) for b in buttons), any(_DOES.search(b) and not _ASKS.match(b) for b in buttons)
    if verb == "click":
        return "asks" if len(name) <= 80 and not _COMMIT.match(name) and (_ASKS.match(name) or about.get("suggested") and not _DOES.search(name) or asks and not does and not _DOES.search(name)) else ""
    if verb == "press":
        return "asks" if re.search(r"enter$", value or "Enter", re.I) and (about.get("search") or asks and not does) else ""
    if verb in ("fill", "choose", "check", "uncheck"):
        return "asks" if about.get("search") or asks or not does and not about.get("long") else ""
    return ""


_PERSONAL = re.compile(r"password|e-?mail|courriel|correo|phone|\btel\b|t[e\u00e9]l[e\u00e9]f|mobile|handy|\bcell\b|^\W*names?\W*$|(?:your|first|last|full|middle|user|family|given)[ _-]?name|surname|\bcall you\b|\b(?:pr[e\u00e9])?nom\b|\b(?:vor|nach)name|nombre|apellido|cognome|"
                       r"address|adress|direcci[o\u00f3]n|indirizzo|\bcard\b|\bcv[vc]\b|\biban\b|message|nachricht|mensaje|comment|review|feedback|question|birth|geburt|naissance", re.I)
_MOVES_ON = re.compile(r"^\W*(?:next|continue|apply (?:the )?filters?)\W*$", re.I)


def only_reads(route: dict[str, Any]) -> bool:
    """May the steps of a saved route be done for a task that asks something else? Only when they sent nothing at all but the
    answer to a cookie notice, and no name or address among them can be taken for doing something. In doubt they may not: a page
    may call it "Calculate" and post an application, or act by being opened ("/cancel/12")."""
    said = re.sub(r"^\W*(?:please|go to \S+ and|on \S+,?)\s+", "", str(route.get("summary") or ""), flags=re.I)
    start_url = str(route.get("start_url") or "")
    if _COMMIT.match(said) or DOES_FOR_YOU.match(said) or check_safe_request(said, start_url) or OPENED_ACTS.search(re.sub(r"\{[^{}]*\}", "0", urlsplit(start_url).path)):
        return False
    for step in route["steps"]:
        t = step.get("target") or {}
        name = str(t.get("name") or "")
        notice = step.get("asks") and bool(_ANSWERS.match(name))
        if step.get("commits") or step.get("sends") and not notice or step["verb"] == "upload":
            return False
        to = [str((step.get("after") or {}).get("url") or ""), str(t.get("href") or ""), str(step.get("value") or "") if step["verb"] == "goto" else ""]
        if any(OPENED_ACTS.search(re.sub(r"\{[^{}]*\}", "0", urlsplit(x).path)) for x in to):  # a gap's own name says nothing
            return False
        if step["verb"] in ("fill", "choose", "check", "uncheck"):
            if t.get("type") in ("password", "email", "tel", "file") or _PERSONAL.search(name):
                return False
        elif len(name) <= 80 and (_COMMIT.match(name) or _DOES.search(name)) and not (_ASKS.match(name) or _ANSWERS.match(name) or _MOVES_ON.match(name)):
            return False
    return True


_LOOKS_UP = re.compile(r"^\W*(?:please\W+)?(?:(?:using|use|with|on|at|in|from|according to)\b[^?\n]*?, *(?:and )?)?(?:please )?(?:what|which|when|where|whose?|why|how|is|are|was|were|does|did|has|have|"
                       r"look up|find|show|tell me|work out|calculate|compute|convert|search|list|compare|translate|estimate)\b", re.I)
_BOOKS = re.compile(r"\b(?:tickets?|table for|rent(?:al|ing)?|hir(?:e|ing)|reserv\w*|book(?:s|ing|ings|ed)?|order(?:s|ing|ed)?|buy(?:ing)?|purchas\w*|pay(?:ing|ment)?|(?:re)?schedul\w*|claim\w*|refund\w*|enrol\w*|"
                    r"remov\w*|delet\w*|cancel\w*|check(?:ing)?[ -](?:\w+ )?in|seats?|appl(?:y|ying|ication)|subscri\w*|unsubscri\w*|register|registration|sign(?: me)? up|send(?:ing)?|submit\w*|donat\w*|transfer\w*|"
                    r"appointments?|renew\w*|(?:change|update|return|add) (?:my|the|it|them|this)|cart|basket|checkout|post(?:ing)?|get me|me in)\b", re.I)


def only_asks(task: str, url: str, rows: list[dict[str, Any]]) -> bool:
    """Did a first visit only look something up? The task starts as a question or a lookup and has no word of a booking, every click and key
    press was one that asks ("Calculate", "Get fares") or looks (a link), and none is called like something done. In doubt it did not."""
    said = re.sub(r"https?://\S+", lambda m: "," if m[0].endswith(",") else " ", task)
    if not _LOOKS_UP.match(said) or _BOOKS.search(said) or _COMMIT.match(task) or DOES_FOR_YOU.match(task) or check_safe_request(task, url):
        return False
    for r in rows:
        name = str((r.get("target") or {}).get("name") or "")
        if r.get("commits") or r["verb"] in ("upload", "drag") or r["verb"] in ("click", "press") and not r.get("asks"):
            return False
        if r["verb"] == "click" and not _ANSWERS.match(name) and len(name) <= 80 and (_COMMIT.match(name) or _DOES.search(name) or _BOOKS.search(name)):
            return False
        if r["verb"] in ("fill", "choose") and ((r.get("target") or {}).get("type") in ("password", "email", "tel", "file") or _PERSONAL.search(name)):
            return False
    return True


def commits(verb: str, value: str, about: dict[str, Any]) -> str:
    """What a click or key press would commit to, in a few words, or nothing."""
    name = str(about.get("name") or "")
    if verb == "press" and about.get("button"):  # Enter or Space on a button is a click on it
        if not re.fullmatch(r"(?:Numpad)?Enter| |Space(?:bar)?", str(value or "Enter"), re.I):
            return ""
    elif verb == "press":
        if not re.search(r"enter$", str(value or "Enter"), re.I):
            return ""
        if about.get("text"):  # a box for text: Enter sends a chat message, or only starts a new line
            return "send a message" if _MESSAGE.search(str(about.get("field") or "")) else ""
        if not about.get("form"):
            return ""
        name = str(about.get("submit") or "")
    elif verb != "click" or about.get("link") or about.get("text"):  # a link only opens a page
        return ""
    if len(name) <= 80 and (m := _COMMIT.match(name)):
        return m.group(1).lower()
    if _VAGUE.match(name) and (about.get("card") or _GRAVE.search(str(about.get("box") or ""))):
        return "pay" if about.get("card") else "confirm what the dialog asks"
    return ""


def grave_question(message: str) -> bool:
    """Is this a browser dialog that asks before something that cannot be taken back?"""
    return bool(_GRAVE_QUESTION.search(message or ""))


def commits_request(method: str, url: str, navigation: bool) -> bool:
    """Does the request itself look like a commit? The net under the names, for controls that do not say what they do."""
    path = urlsplit(url).path
    if method.upper() in ("GET", "HEAD", "OPTIONS") or re.search(r"cart|basket|\bbag\b|wishlist|log-?in|sign-?in|session|search", path, re.I):
        return False
    return method.upper() == "DELETE" or bool(_REQUEST.search(path)) or navigation and bool(_PAGE_POST.search(path))
