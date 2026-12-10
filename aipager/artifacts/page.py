"""The isolated page an artifact is shown in.

The Mini App's frame loads ``/artifact-view/<ticket>`` with
``sandbox="allow-scripts"``, and this answer repeats the sandbox in its
own Content-Security-Policy, so the page runs in an opaque origin even
when opened on its own: it cannot read the Mini App's sign-in, storage or
page, cannot call its API or any other server (``connect-src 'none'``),
cannot submit a form, open a popup, navigate the app or load another
frame. Inline scripts and styles run (an artifact is one self-contained
page); Google Fonts may load (artifacts use them); images and media only
from ``data:`` and ``blob:``.

Small scripts go in first:

- an in-memory ``localStorage``/``sessionStorage`` stand-in (a sandboxed
  page's own storage throws, which would break artifacts that use it);
- a link relay: a click on a link asks the Mini App to open it
  (``postMessage``), which shows the address and opens only an ``https:``
  link, on the person's tap, with Telegram;
- a leaving signal: when the page is about to unload (it loads another
  address in its own frame, which no CSP can stop, and can put data in that
  address), it tells the Mini App, which removes the frame.

No framing header: Telegram Web runs the Mini App itself in a frame.
"""

from __future__ import annotations

import re

#: The answer's Content-Security-Policy (tests pin it word for word), one
#: directive per row.
_DIRECTIVES = (
    ("default-src", "'none'"),
    ("script-src", "'unsafe-inline'"),
    ("style-src", "'unsafe-inline'", "https://fonts.googleapis.com"),
    ("font-src", "https://fonts.gstatic.com", "data:"),
    ("img-src", "data:", "blob:"),
    ("media-src", "data:", "blob:"),
    ("connect-src", "'none'"),
    ("form-action", "'none'"),
    ("base-uri", "'none'"),
    ("frame-src", "'none'"),
    ("worker-src", "'none'"),
    ("sandbox", "allow-scripts"),
)
CSP = "; ".join(" ".join(d) for d in _DIRECTIVES)

HEADERS = {
    "Content-Security-Policy": CSP,
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
}

#: The message the link relay posts; the Mini App reads only this key.
LINK_MESSAGE_KEY = "aipagerOpenLink"
#: The message the page's first script posts when the page is leaving (it
#: is about to load another address in its frame): the Mini App removes the
#: frame. Registered before the artifact's own code runs.
LEAVING_MESSAGE_KEY = "aipagerLeaving"

# Written with no spaces (it is code, not text).
SHIM = (
    "<script>(function(mk,P,bye){"
    "P=parent;"
    "bye=function(){try{P.postMessage({" + LEAVING_MESSAGE_KEY + ":1},'*')}catch(x){}};"
    "addEventListener('pagehide',bye);addEventListener('beforeunload',bye);"
    "mk=function(m,s){m={};s={"
    "getItem:function(k){k=String(k);return(Object.prototype.hasOwnProperty.call(m,k)?m[k]:null)},"
    "setItem:function(k,v){m[String(k)]=String(v)},"
    "removeItem:function(k){delete(m[String(k)])},"
    "clear:function(){m={}},"
    "key:function(i,a){a=Object.keys(m);return(i>=0&&i<a.length?a[i]:null)}};"
    "Object.defineProperty(s,'length',{get:function(){return(Object.keys(m).length)}});"
    "return(s)};"
    "['localStorage','sessionStorage'].forEach(function(n){"
    "try{window[n].length}catch(e){"
    "try{Object.defineProperty(window,n,{value:mk(),configurable:true})}catch(e2){}}});"
    "document.addEventListener('click',function(e,a,h){"
    "a=e.target&&e.target.closest?e.target.closest('a[href]'):null;"
    "if(!a){return}h=a.getAttribute('href')||'';if(h.charAt(0)==='#'){return}"
    "e.preventDefault();"
    "try{parent.postMessage({" + LINK_MESSAGE_KEY + ":String(a.href)},'*')}catch(x){}"
    "},true);"
    "})();</script>"
)

_HEAD_OPEN = re.compile(rb"<head(?:\s[^>]*)?>", re.I)
_HTML_OPEN = re.compile(rb"<html(?:\s[^>]*)?>", re.I)
_DOCTYPE = re.compile(rb"\s*<!doctype[^>]*>", re.I)


def build(html: bytes) -> bytes:
    """The page as served: the shim first in ``<head>`` (else after
    ``<html>``, else after the doctype, else at the very start)."""
    shim = SHIM.encode("utf-8")
    # Only before <body>: a "<head>" in the page's own text is not its head.
    body = html.lower().find(b"<body")
    lead = html if body == -1 else html[:body]
    for pattern in (_HEAD_OPEN, _HTML_OPEN, _DOCTYPE):
        m = pattern.search(lead) if pattern is not _DOCTYPE else pattern.match(lead)
        if m is not None:
            return html[:m.end()] + shim + html[m.end():]
    return shim + html
