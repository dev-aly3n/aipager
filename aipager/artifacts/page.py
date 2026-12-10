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
    "addEventListener('pagehide',bye,true);addEventListener('beforeunload',bye,true);"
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

_BOM = b"\xef\xbb\xbf"
#: A doctype the page starts with (after white space only). Linear: no
#: comment parsing, so no input can make it slow or move the shim.
_LEADING_DOCTYPE = re.compile(rb"[ \t\r\n\f]*<!doctype[^>]*>", re.I)
_ANY_DOCTYPE = re.compile(rb"<!doctype", re.I)


def build(html: bytes) -> bytes:
    """The page as served, with the shim running before any of the page's
    own code:

    - a page that starts with its doctype (after a byte order mark or
      white space): the shim right after it;
    - a page with a doctype further on (after a comment, an XML
      declaration, anything, even the word in a script): ``<!doctype
      html>`` and the shim first, so the page renders in standards mode
      (also when its own doctype asked for quirks) and nothing it wrote before its
      doctype (a script hidden between comments) runs before the shim;
      the page's own doctype is then ignored by the browser;
    - a page with no doctype: the shim at the very start (the page keeps
      the quirks mode it asked for).

    Comments are never parsed: how a browser ends one (``-->``, ``--!>``,
    ``<!-->``) must not decide where the shim goes, and no input may make
    this slow (it runs on the daemon's loop). A script before ``<html>``
    lands in the head by the HTML parsing rules. The leaving listeners use
    capture, so a page's own capture listener cannot stop them."""
    shim = SHIM.encode("utf-8")
    bom = _BOM if html.startswith(_BOM) else b""
    rest = html[len(bom):]
    m = _LEADING_DOCTYPE.match(rest)
    if m is not None:
        return bom + rest[:m.end()] + shim + rest[m.end():]
    if _ANY_DOCTYPE.search(rest) is not None:
        return bom + b"<!doctype html>" + shim + rest
    return bom + shim + rest
