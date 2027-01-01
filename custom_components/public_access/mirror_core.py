"""Mirror mode's frontend glue.

The open integration keeps everything that makes the mirror *safe*: which
message types are forwarded at all, the read-only user, the entity and
statistic filters, the single published view, the panel list reduced to the
public dashboard, the owner's default dashboard hidden. It calls this module
only after those filters have run, so nothing here can widen what a visitor
reaches.

What lives here is what makes Home Assistant's own frontend *work* behind the
glass, and what has to follow the frontend release after release:

* the page scripts: a fake token, the websocket and REST requests steered to
  the public endpoint, the sidebar hidden, the header hidden or trimmed to its
  tab bar, editing dialogs blocked, navigation kept inside the dashboard;
* request rewrites: the dashboard is asked for by its public name and fetched
  under its real one;
* answer rewrites: the "lovelace" alias panel the frontend looks up while
  booting, the viewer presented as a plain, non-admin user;
* subscriptions to events a viewer may not see answered as subscriptions that
  never fire, instead of errors that become unhandled rejections in the page.

The integration checks API_VERSION before using this module.
"""

from __future__ import annotations

import json
import re
from html import escape as html_escape
from typing import Any

API_VERSION = 1

HEX_COLOR = re.compile(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})")


# -- the page --------------------------------------------------------------------


def head_script(
    public_path: str, paths: list[str] | None = None, sidebar: bool = False, name: str | None = None
) -> str:
    """Runs before the frontend: fake credentials, and a websocket that comes here.

    The public page shares its origin with the owner's Home Assistant, and so
    its localStorage. Nothing may be written there: a fake token saved in it
    replaced the owner's real login, their Home Assistant then failed to
    authenticate again and again, and ip_ban locked the instance out (403 for
    everyone behind the reverse proxy). The fake token, the default panel and
    the hidden sidebar live only in this page's memory; the frontend reads and
    writes those keys through an in-memory shadow, never the real storage.
    Values left by older versions are removed on the first visit.
    """
    ws_path = f"/{public_path}/ws"
    panel = json.dumps(json.dumps(public_path))
    # With more than one panel the sidebar is how a visitor gets from one to
    # the other; with one it has nothing to offer and stays away.
    docked = json.dumps(json.dumps("docked" if sidebar else "always_hidden"))
    bases = json.dumps(["/" + p for p in (paths or [public_path])])
    return (
        "<script>(function(){"
        "var origin=location.origin,S=Storage.prototype,g=S.getItem,s=S.setItem,r=S.removeItem;"
        # Clean what earlier versions persisted in the owner's storage.
        "try{var ls=window.localStorage,t=g.call(ls,'hassTokens');"
        "if(t&&(JSON.parse(t)||{}).access_token==='public')r.call(ls,'hassTokens');"
        f"if(g.call(ls,'defaultPanel')==={panel})r.call(ls,'defaultPanel');"
        "if(g.call(ls,'dockedSidebar')==='\"always_hidden\"')r.call(ls,'dockedSidebar');}catch(e){}"
        # The shadow: these keys never touch the real localStorage.
        "var mem={hassTokens:JSON.stringify({access_token:'public',token_type:'Bearer',"
        "expires_in:1800,hassUrl:origin,clientId:origin+'/',expires:Date.now()+315360000000,"
        f"refresh_token:'public'}}),dockedSidebar:{docked},defaultPanel:{panel}}};"
        "function mine(o,k){try{return o===window.localStorage&&Object.prototype.hasOwnProperty.call(mem,k);}catch(e){return false;}}"
        "S.getItem=function(k){return mine(this,k)?mem[k]:g.call(this,k);};"
        "S.setItem=function(k,v){if(mine(this,k)){mem[k]=String(v);return;}return s.call(this,k,v);};"
        "S.removeItem=function(k){if(mine(this,k)){return;}return r.call(this,k);};"
        "var W=window.WebSocket;"
        "window.WebSocket=function(u,p){try{var x=new URL(u,origin);"
        f"if(x.pathname==='/api/websocket'){{x.pathname={json.dumps(ws_path)};u=x.toString();}}}}catch(e){{}}"
        "return p===undefined?new W(u):new W(u,p);};"
        "window.WebSocket.prototype=W.prototype;"
        "var F=window.fetch;"
        "window.fetch=function(i,o){var u=typeof i==='string'?i:(i&&i.url)||'';"
        "if(u.indexOf('/auth/token')>=0){return Promise.resolve(new Response("
        "JSON.stringify({access_token:'public',expires_in:1800,token_type:'Bearer'}),"
        "{status:200,headers:{'Content-Type':'application/json'}}));}"
        # Anything a card fetches from Home Assistant's REST API (history for
        # ApexCharts, a camera picture, a Frigate thumbnail, a calendar) goes to
        # the public endpoint instead, which answers only for what is
        # published. Sent to Home Assistant itself it would arrive with the
        # fake token and count as a failed login. A link that already carries
        # its own permission (token= or authSig=, map tiles) is left alone.
        "try{var h=new URL(u,origin);if(h.origin===origin&&h.pathname.indexOf('/api/')===0"
        # Map tiles carry their own token, in a header.
        "&&h.pathname.indexOf('/api/map_tiles/')!==0"
        "&&!h.searchParams.has('token')&&!h.searchParams.has('authSig')){"
        f"h.pathname={json.dumps('/' + public_path)}+h.pathname;"
        "var a=Array.prototype.slice.call(arguments);a[0]=typeof i==='string'?h.toString():new Request(h.toString(),i);"
        "return F.apply(this,a);}}catch(e){}"
        "return F.apply(this,arguments);};"
        # Only the published dashboard exists here. A card that navigates
        # anywhere else on this Home Assistant (settings, another dashboard)
        # would land on an error page, so such a move is simply not made.
        f"var bases={bases};"
        "function stay(u){try{if(u==null)return false;var x=new URL(u,location.href);"
        "if(x.origin!==origin)return false;"
        "for(var i=0;i<bases.length;i++){if(x.pathname===bases[i]||x.pathname.indexOf(bases[i]+'/')===0)return false;}"
        "return true;}catch(e){return false;}}"
        "['pushState','replaceState'].forEach(function(n){var o=history[n];"
        "history[n]=function(d,t,u){if(stay(u))return;return o.apply(this,arguments);};});"
        + _title_script(name)
        + "})();</script>"
    )


def _title_script(name: str | None) -> str:
    """The frontend puts its own name behind every title it sets, and that is
    what a bookmark is called. The title stays the link's."""
    if not name:
        return ""
    label = json.dumps(name).replace("<", "\\u003c")
    return (
        "var T=Object.getOwnPropertyDescriptor(Document.prototype,'title');"
        "if(T&&T.set)Object.defineProperty(document,'title',{configurable:true,"
        "get:function(){return T.get.call(document);},"
        "set:function(v){v=String(v).replace(/\\s*[\\u2013\\u2014-]?\\s*\\u0048ome Assistant\\s*$/,'');"
        f"T.set.call(document,v||{label});}}}});"
    )


GLASS_SCRIPT = r"""
<script>(function(){
  // Cosmetic layer only: security is enforced server-side. Trims Home
  // Assistant's own chrome so the page is the dashboard and nothing else, and
  // blocks the edit and settings dialogs from ever opening.
  //
  // With one published view the whole header goes. With several, the header
  // stays as the tab bar (and the back arrow of a subview); only its menu
  // button and its edit/search/assistant buttons go.
  var TABS=__SHOW_HEADER__, SIDEBAR=__SIDEBAR__;
  var HEADER=TABS
    ? (SIDEBAR?'':'ha-menu-button,')+'.action-items{display:none!important}'
      +(SIDEBAR?'':'.toolbar{padding-inline-start:var(--ha-space-2,8px)!important}')
    : '.header,.toolbar{display:none!important}'
      +'#view{padding-top:0!important;margin-top:0!important}';
  // With several panels the sidebar is the way between them; what it offers
  // besides (notifications, the user's profile, settings) is not a visitor's.
  var MAIN=SIDEBAR?'':'ha-sidebar{display:none!important}';
  var SIDE='.after-spacer,#sidebar-notifications,#sidebar-profile,#sidebar-config,'
    +'.notifications,.user,.configuration,[href="/profile"],[href="/config"]{display:none!important}';
  function deep(sel, root){root=root||document;var st=[root];while(st.length){var n=st.pop();
    var f=n.querySelector&&n.querySelector(sel);if(f)return f;
    var all=n.querySelectorAll?n.querySelectorAll('*'):[];for(var i=0;i<all.length;i++)if(all[i].shadowRoot)st.push(all[i].shadowRoot);}return null;}
  // A stylesheet inside the element's own shadow root: it keeps applying when
  // the frontend redraws the header (another tab, into a subview and back).
  function dress(host, css){var sh=host&&host.shadowRoot;if(!sh||sh.querySelector('style[data-public-access]'))return;
    var st=document.createElement('style');st.setAttribute('data-public-access','');st.textContent=css;sh.appendChild(st);}
  var root=null, main=null, side=null;
  function apply(search){
    if(!root||!root.isConnected)root=search?deep('hui-root'):null;
    if(!main||!main.isConnected)main=search?deep('home-assistant-main'):null;
    if(SIDEBAR&&(!side||!side.isConnected))side=search?deep('ha-sidebar'):null;
    dress(root,HEADER);if(MAIN)dress(main,MAIN);if(SIDEBAR)dress(side,SIDE);
  }
  // Look hard while the page builds, then keep an inexpensive watch: the
  // frontend makes a new dashboard root when the owner edits the dashboard.
  var n=0;var t=setInterval(function(){apply(true);if(++n>120){clearInterval(t);
    setInterval(function(){apply(!root||!root.isConnected||!main||!main.isConnected||(SIDEBAR&&(!side||!side.isConnected)));},2000);}},250);
  // What goes wrong in the page is told to the owner (it shows in the
  // integration's diagnostics): a card that threw, a script that did not
  // load, a card replaced by a warning and what it says. A dozen at most per
  // visit. The names are kept plain (E is "error"): this is read by visitors
  // who look at the page's source, and nothing is wrong with it.
  var told={}, tellCount=0;
  function tell(kind, text){
    text=String(text||'').replace(/authSig=[\w.-]+/g,'authSig=...').slice(0,700);
    if(!text||told[text]||tellCount>=12)return; told[text]=1; tellCount++;
    var tries=0;(function go(){var ha=document.querySelector('home-assistant');var c=ha&&ha.hass&&ha.hass.connection;
      if(c&&c.sendMessagePromise){c.sendMessagePromise({type:'public_access/note',kind:kind,text:text,view:location.pathname}).catch(function(){});}
      else if(++tries<20)setTimeout(go,1500);})();
  }
  window.__haNote=function(u){tell('not loaded',u);};
  var E='\x65rror';
  function stackOf(r){return r&&r.stack?String(r.stack).split('\n').slice(0,5).join(' | '):'';}
  window.addEventListener(E,function(e){
    var el=e.target;
    // Not a fault: a card changed size while the browser was laying it out,
    // and is drawn right in the next frame.
    if(/^ResizeObserver loop/.test(e.message||'')){e.preventDefault();e.stopImmediatePropagation();return;}
    if(el&&el!==window&&el.tagName){if(el.tagName==='SCRIPT'||el.tagName==='LINK')tell('not loaded',el.src||el.href);return;}
    tell('script',(e.message||'')+' '+stackOf(e[E])+' @'+(e.filename||''));
  },true);
  window.addEventListener('unhandledrejection',function(e){var r=e.reason,t;
    if(r&&r.stack)t=stackOf(r);else{try{t=JSON.stringify(r);}catch(x){t=String(r);}}
    tell('rejection',t);});
  function deepAll(sel){var out=[],st=[document];while(st.length){var n=st.pop();if(!n.querySelectorAll)continue;
    var m=n.querySelectorAll(sel);for(var i=0;i<m.length;i++)out.push(m[i]);
    var all=n.querySelectorAll('*');for(var j=0;j<all.length;j++)if(all[j].shadowRoot)st.push(all[j].shadowRoot);}return out;}
  function lookOver(){deepAll('hui-'+E+'-card,hui-warning').slice(0,6).forEach(function(c){
    var t=((c.shadowRoot&&c.shadowRoot.textContent)||c.textContent||'').replace(/\s+/g,' ').trim();
    var cfg='';try{cfg=JSON.stringify(c._config||c.config||'').slice(0,200);}catch(x){}
    tell('card',t+' '+cfg);});}
  var lastPath='';setInterval(function(){if(location.pathname!==lastPath){lastPath=location.pathname;setTimeout(lookOver,9000);}},1000);
  // While the server restarts, a visitor is not told about Home Assistant, its
  // integrations or the owner's account, but that the page will be back.
  // On a page that is open these are the short messages at the bottom...
  var paused=false;
  function kindly(p){
    if(!p||!p.message)return;
    var m=String(p.message.translationKey||p.message);
    if(p.duration===-1&&p.dismissable===false){p.message=__SOON_SHORT__;paused=true;}
    // Up again, with parts of it still starting. The frontend keeps this up
    // until the server reports that all of it runs, which a visitor is not
    // sent: it goes by itself, and offers no look at what is being loaded.
    else if(/startup_progress/.test(m)){p.message=__WAKING__;p.duration=8000;paused=false;}
    else if(/\x48ome Assistant|notification_toast\.started/.test(m)){
      // Thanks for waiting, to those who did.
      p.message=paused?__THANKS__:'';p.duration=paused?4000:0;paused=false;}
    else return;
    delete p.action;delete p.supportingText;
  }
  window.addEventListener('hass-notification',function(e){kindly(e.detail);},true);
  // ... and on a page being opened, what stands under the icon. It opens by
  // itself as soon as the server answers again. The frontend's own retry
  // reloads once a minute whether or not the server is there, which would
  // leave a visitor on a remote service's page about it: it is stopped, and
  // a reload is made only when the server is there to answer it.
  // When every place is taken, that is what it says instead, and the page
  // opens as soon as there is room.
  var soon=null,away=false,asked=0,since=0,full='';
  function say(title,text){var p=soon.children;p[0].textContent=title;p[1].textContent=text;}
  var wait=setInterval(function(){
    var screen=document.getElementById('ha-launch-screen');
    if(!screen){clearInterval(wait);return;}
    var own=screen.querySelector('ha-init-page')||document.querySelector('ha-init-page');
    if(!own||!(own[E]||own.migration))return;
    own.style.display='none';clearInterval(own._retryInterval);since=since||Date.now();
    if(!soon){soon=document.createElement('div');soon.setAttribute('role','status');
      soon.style.cssText='max-width:340px;margin:24px 24px 0;text-align:center;line-height:1.5;font-size:16px';
      var a=document.createElement('p'),b=document.createElement('p');
      a.style.cssText='margin:0 0 8px;font-size:20px;font-weight:500';b.style.margin='0';
      soon.appendChild(a);soon.appendChild(b);
      (own.parentNode||screen).appendChild(soon);}
    // No answer yet: nothing is said for a moment, and then the likeliest.
    if(!soon.textContent&&Date.now()-since>4000)say(__SOON_TITLE__,__SOON_TEXT__);
    if(Date.now()-asked<(full?10000:5000))return;
    asked=Date.now();
    fetch(__BASE__+'/healthz',{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(j){
      if(j&&j.status==='ok'&&j.full){full=j.full;away=false;
        if(full==='address')say(__YOURS_TITLE__,__YOURS_TEXT__);else say(__FULL_TITLE__,__FULL_TEXT__);return;}
      if(!j||j.status!=='ok')away=true;
      else if(full){setTimeout(function(){location.reload();},Math.random()*2000);return;}
      else if(away||Date.now()-since>60000){location.reload();return;}
      say(__SOON_TITLE__,__SOON_TEXT__);},function(){away=true;full='';say(__SOON_TITLE__,__SOON_TEXT__);});
  },300);
  // A page handed out while the server was still starting lacks the cards that
  // were not in place yet, and would go without them for as long as it is
  // open. It is opened again, once, when all of them are there; the page that
  // comes then is a whole one and does not ask. Not every visitor's at once.
  if(__STARTING__){var tries=0,whole=setInterval(function(){
    if(++tries>200){clearInterval(whole);return;}
    fetch(__BASE__+'/healthz',{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(j){
      if(!j||j.status!=='ok'||j.starting!==false||!whole)return;
      clearInterval(whole);whole=0;setTimeout(function(){location.reload();},Math.random()*2000);},function(){});
  },3000);}
  window.addEventListener('show-dialog',function(e){var d=e.detail&&e.detail.dialogTag||'';
    if(d==='notification-manager')kindly(e.detail.dialogParams);
    if(/edit|config|settings|search|quick-bar|voice|assist|startup/i.test(d)){e.stopImmediatePropagation();}},true);
  document.addEventListener('keydown',function(e){if(e.key==='e'||e.key==='c'||e.key==='a'||e.key==='m')e.stopImmediatePropagation();},true);
})();</script>
"""


# What a visitor reads while the server is away for an update.
SOON_TITLE = "Something new is on its way"
SOON_TEXT = (
    "This page is still growing, and a few improvements are going in right now. "
    "It will be back in just a moment, all by itself."
)
SOON_SHORT = "A few improvements are going in. Back in just a moment!"
THANKS = "All set. Thanks for your patience!"
FULL_TITLE = "This page is full right now"
FULL_TEXT = (
    "As many people as it has room for are looking at it. "
    "It will open by itself as soon as there is a place."
)
YOURS_TITLE = "Already open a few times"
YOURS_TEXT = (
    "This page is open on as many tabs and devices as one home may have at a time. "
    "Close one of them, and it will open here by itself."
)
WAKING = "Just waking up. A few parts may take a moment to appear."


def glass_script(show_header: bool = False, sidebar: bool = False, public_path: str = "", starting: bool = False) -> str:
    """The cosmetic layer, with or without the tab bar and the sidebar.
    ``starting`` says the server had not finished starting when it was asked."""
    page = GLASS_SCRIPT
    for name, value in {
        "__SHOW_HEADER__": show_header,
        "__SIDEBAR__": sidebar,
        "__STARTING__": starting,
        "__BASE__": f"/{public_path}",
        "__SOON_TITLE__": SOON_TITLE,
        "__SOON_TEXT__": SOON_TEXT,
        "__SOON_SHORT__": SOON_SHORT,
        "__THANKS__": THANKS,
        "__WAKING__": WAKING,
        "__FULL_TITLE__": FULL_TITLE,
        "__FULL_TEXT__": FULL_TEXT,
        "__YOURS_TITLE__": YOURS_TITLE,
        "__YOURS_TEXT__": YOURS_TEXT,
    }.items():
        page = page.replace(name, json.dumps(value))
    return page


def loading_style(color: str | None) -> str:
    """The launch screen in the owner's colour instead of the frontend's.

    Home Assistant paints its launch screen near-white (#fafafa) unless the
    visitor's device is in dark mode. On a wall screen or a digital signage
    player that flash shows on every reload. Only a validated hex colour is
    accepted, so nothing else can reach the page. On a dark colour the
    attribution switches to the variant the frontend uses in dark mode.
    """
    if not color or not HEX_COLOR.fullmatch(color):
        return ""
    digits = color[1:]
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    r, g, b = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
    css = f"html:root,html:root body #ha-launch-screen{{background-color:{color}}}"
    if 0.2126 * r + 0.7152 * g + 0.0722 * b < 128:
        css += (
            "#ha-launch-screen{color:#e1e1e1}"
            "#ha-launch-screen .ohf-logo img{content:url(/static/images/open-home-foundation-on-dark.svg)}"
        )
    return f"<style>{css}</style>"


# -- a link on a Home Screen --------------------------------------------------------

# Home Assistant's page names itself for phones: its own manifest, which opens
# the owner's login page, its own icons, and a banner for its own app.
_OWN_APP = re.compile(
    r"""<link\b[^>]*\brel=["']?(?:manifest|icon|mask-icon|apple-touch-icon)(?=["'\s>])[^>]*>"""
    r"""|<meta\b[^>]*\bname=["']?(?:apple-itunes-app|apple-mobile-web-app-title"""
    r"""|application-name|msapplication-config)(?=["'\s>])[^>]*>""",
    re.I,
)
# The frontend's loading screen: its logo, and whose project it is. The name's
# element stays, empty and hidden, for the script that fills it in.
_LOGO = re.compile(r"""<img\b[^>]*\bclass=["']?ha-logo(?=["'\s>])[^>]*>""", re.I)
_MAKER = re.compile(r"""<div\b[^>]*\bclass=["']?ohf-logo(?=["'\s>])[^>]*>.*?</div>""", re.I | re.S)
_SCRIPT = re.compile(r"(<script\b[^>]*>)(.*?)(</script>)", re.I | re.S)
# What the frontend logs when an add-on does not load, once for each of them.
# It goes to the owner instead (tell, in the page's script).
_NOT_LOADED = re.compile(r"""console\.error\("Failed to load extra module ([^"\\]*)", ?err\);""")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
_COMMENT = re.compile(r"^\s*//.*$|(?<=[;{}])//\s.*$")
_OWN_TITLE = re.compile(r"<title>[^<]*</title>", re.I)
APP_MANIFEST = "app.webmanifest"


def app_manifest(public_path: str, name: str, short_name: str, background: str | None = None, icons: str = "") -> dict:
    """The web app manifest of one link: its name, its icon, and itself as the
    page that opens. ``icons`` names the current pictures (see own_app)."""
    base = "/" + public_path
    tag = f"?v={icons}" if icons else ""
    color = background if background and HEX_COLOR.fullmatch(background) else "#ffffff"
    return {
        "id": base,
        "name": name,
        "short_name": short_name or name,
        "start_url": base,
        # Covers the views (/path/view) and the link's other panels (/path_name).
        "scope": base,
        "display": "standalone",
        "background_color": color,
        "theme_color": color,
        "icons": [
            {"src": f"{base}/app-icon-192.png{tag}", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": f"{base}/app-icon-512.png{tag}", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": f"{base}/app-icon-maskable-512.png{tag}", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }


def own_app(index_html: str, public_path: str, name: str, short_name: str, icons: str = "") -> str:
    """The page with this link's name and icon in place of Home Assistant's.
    ``icons`` changes when the pictures do. It goes into their addresses, so a
    phone fetches a new picture instead of showing the old one it has kept."""
    base = "/" + public_path
    tag = f"?v={icons}" if icons else ""
    label, short = html_escape(name, quote=True), html_escape(short_name or name, quote=True)
    end = index_html.find("</head>")
    head, rest = (index_html[:end], index_html[end:]) if end >= 0 else (index_html, "")
    head = _OWN_TITLE.sub("", _OWN_APP.sub("", head))
    return head + (
        f"<title>{label}</title>"
        f'<link rel="manifest" href="{base}/{APP_MANIFEST}">'
        f'<link rel="icon" type="image/png" sizes="48x48" href="{base}/app-icon-48.png{tag}">'
        f'<link rel="apple-touch-icon" href="{base}/app-icon-180.png{tag}">'
        f'<meta name="apple-mobile-web-app-title" content="{short}">'
        f'<meta name="application-name" content="{label}">'
    ) + rest


def own_loading_screen(index_html: str, public_path: str, icons: str = "") -> str:
    """The link's icon while the page loads, in place of Home Assistant's."""
    tag = f"?v={icons}" if icons else ""
    page = _LOGO.sub(f'<img class="ha-logo" src="/{public_path}/app-icon-192.png{tag}" alt="">', index_html)
    page = _NOT_LOADED.sub(r'window.__haNote&&window.__haNote("\1");', page)
    page = _MAKER.sub('<span id="ha-launch-screen-attribution" hidden></span>', page)
    return page.replace("Could not load Home Assistant.", "Could not load this page.").replace(
        "Some parts of Home Assistant may not work.", "Some parts of this page may not work."
    )


def without_comments(page: str) -> str:
    """The page without the notes in it. In a script only whole lines, and what
    follows the end of a statement, and never in a long line: those are
    minified code, where // may be part of an address or a pattern."""

    def script(match: re.Match[str]) -> str:
        lines = [
            _COMMENT.sub("", line).rstrip() if len(line) < 400 else line
            for line in match.group(2).split("\n")
        ]
        body = "\n".join(line for line in lines if line.strip() or len(lines) == 1)
        return match.group(1) + body + match.group(3)

    out, at = [], 0
    for match in _SCRIPT.finditer(page):
        out += [_HTML_COMMENT.sub("", page[at:match.start()]), script(match)]
        at = match.end()
    return "".join(out) + _HTML_COMMENT.sub("", page[at:])


def assemble_page(
    index_html: str,
    public_path: str,
    loading_background: str | None = None,
    show_header: bool = False,
    paths: list[str] | None = None,
    app: tuple[str, str] | None = None,
    icons: str = "",
    starting: bool = False,
) -> str:
    """Home Assistant's own index page with the scripts put in place.
    ``app`` is the link's name and short name on a Home Screen, ``icons`` the
    version of its pictures.
    ``paths`` are the public addresses of every panel of the link; more than
    one brings the sidebar."""
    sidebar = len(paths or []) > 1
    early = head_script(public_path, paths, sidebar, app[0] if app else None) + loading_style(loading_background)
    glass = glass_script(show_header, sidebar, public_path, starting)
    if app:
        index_html = own_loading_screen(own_app(index_html, public_path, *app, icons), public_path, icons)
    head = index_html.find("<head>")
    if head < 0:
        return without_comments(early + index_html + glass)
    insert = head + len("<head>")
    # Inside the page, not after its end.
    end = index_html.rfind("</body>")
    end = end if end >= insert else len(index_html)
    return without_comments(
        index_html[:insert] + early + index_html[insert:end] + glass.strip() + index_html[end:]
    )


# -- a visitor's connection --------------------------------------------------------


class Session:
    """Per-connection adaptation, used by the open integration's proxy."""

    def __init__(self, *, public_path: str, dashboard: str) -> None:
        self.public_path = public_path
        self.dashboard = dashboard
        self._silent: set[int] = set()

    def inbound(self, kind: str, msg: dict[str, Any]) -> dict[str, Any]:
        """Rewrite an allowed request before it is forwarded."""
        # lovelace/config is turned from the public name into the real one by
        # the integration, which knows every dashboard the link publishes.
        return msg

    def silent_subscription(self, msg_id: int) -> Any:
        """A subscription to events the viewer may not receive: acknowledged,
        and it simply never fires. Returns the result to send back."""
        self._silent.add(msg_id)
        return None

    def local_answer(self, kind: str, msg: dict[str, Any]) -> tuple[bool, Any]:
        """Answer here instead of forwarding. (answered, result)."""
        if kind == "unsubscribe_events" and msg.get("subscription") in self._silent:
            self._silent.discard(msg.get("subscription"))
            return True, None
        return False, None

    def dashboards(self, title: str | None = None) -> list[dict[str, Any]]:
        """The dashboard list as a visitor's cards see it: the published
        dashboard under its public name, and no other."""
        return [
            {
                "id": self.public_path,
                "url_path": self.public_path,
                "title": title or "Dashboard",
                "mode": "storage",
                "show_in_sidebar": False,
                "require_admin": False,
            }
        ]

    def outbound(self, kind: str, message: dict[str, Any]) -> dict[str, Any]:
        """Adapt an answer the integration has already filtered."""
        result = message.get("result")
        if message.get("type") != "result" or not isinstance(result, dict):
            return message
        if kind == "get_panels" and self.public_path in result:
            # The frontend also looks up its default panel by the fixed name
            # "lovelace" while booting and stops if it is missing: an alias of
            # the same published dashboard.
            # Without a title, so that it is no second entry in the sidebar.
            alias = {**result[self.public_path], "url_path": "lovelace", "title": None}
            message["result"] = {**result, "lovelace": alias}
        elif kind == "auth/current_user":
            result["is_admin"] = False
            result["is_owner"] = False
        return message
