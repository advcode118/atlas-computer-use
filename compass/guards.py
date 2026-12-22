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
