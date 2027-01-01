"""What a visitor's page says about itself: no notes, the link's own name."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).parents[1] / "custom_components" / "public_access"
_SPEC = importlib.util.spec_from_file_location("mirror_core_source", _ROOT / "mirror_core.py")
core = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(core)

LONG = 'var a=[' + '"x",' * 120 + '1];var r=new RegExp("[a-z]+://[^\\\\s]+");// kept'
INDEX = (
    "<!DOCTYPE html><html><head><title>Home Assistant</title></head><body>"
    '<div id="ha-launch-screen"><img class="ha-logo" src="/static/images/logo.svg" alt="Home Assistant">'
    '<div id="ha-launch-screen-info-box"></div><div class="ohf-logo"><span id="ha-launch-screen-attribution">'
    'A project from the</span><picture><img src="/static/images/open-home-foundation.svg" alt="Open Home Foundation">'
    "</picture></div></div><!-- a note --><home-assistant></home-assistant>"
    '<script>e.textContent="Could not load Home Assistant. Please refresh";</script>'
    f"<script>{LONG}</script>"
    "<script>// The app entry calls this\n        // element registry\n"
    '        window.f = function () {// Caught, or not.\n import("/a.js?v=1").catch(function (e) {\n'
    '   console.error("https://x // y", e);\n });// Caught.\n};</script></body></html>'
)


def _page(**kw):
    return core.assemble_page(INDEX, "elm", app=("Elm <b>", "Elm"), icons="1", **kw)


def _scripts(page):
    return re.findall(r"<script[^>]*>(.*?)</script>", page, re.S)


def test_no_notes_are_left():
    page = _page()
    assert "<!--" not in page
    for script in _scripts(page):
        for line in script.split("\n"):
            assert not line.lstrip().startswith("//"), line
    for note in ("Cosmetic", "Caught", "app entry", "element registry", "server-side"):
        assert note not in page, note


def test_code_that_looks_like_a_note_stays():
    page = _page()
    assert LONG in page
    assert '"https://x // y"' in page


def test_everything_is_inside_the_page():
    page = _page()
    assert page.endswith("</body></html>") and page.count("</body>") == 1


def test_the_loading_screen_is_the_links():
    page = _page()
    assert 'class="ha-logo" src="/elm/app-icon-192.png?v=1" alt=""' in page
    assert "open-home-foundation" not in page and "A project from" not in page
    assert 'id="ha-launch-screen-attribution"' in page and 'id="ha-launch-screen-info-box"' in page
    assert "Could not load this page." in page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_scripts_run_and_the_title_stays(tmp_path):
    page = _page(show_header=True)
    for i, script in enumerate(_scripts(page)):
        file = tmp_path / f"{i}.js"
        file.write_text(script, encoding="utf-8")
        done = subprocess.run(["node", "--check", str(file)], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
    run = tmp_path / "run.js"
    run.write_text(
        "class Document{get title(){return this._t}set title(v){this._t=v}};global.Document=Document;"
        "global.document=new Document();class Storage{getItem(){return null}setItem(){}removeItem(){}};"
        "global.Storage=Storage;global.location={origin:'https://h',href:'https://h/elm'};"
        "global.window={localStorage:new Storage(),WebSocket:function(){},fetch(){}};"
        "global.history={pushState(){},replaceState(){}};\n"
        + _scripts(page)[0]
        + "\nconst o=[];for(const v of ['Elm \\u2013 Home Assistant','Home Assistant','Tides - Home Assistant','Tides'])"
        "{document.title=v;o.push(document.title)}console.log(o.join('|'))",
        encoding="utf-8",
    )
    done = subprocess.run(["node", str(run)], capture_output=True, text=True)
    assert done.stdout.strip() == "Elm|Elm <b>|Tides|Tides", done.stderr


def test_without_a_name_nothing_touches_the_title():
    assert "Object.defineProperty(document,'title'" not in core.assemble_page(INDEX, "elm")


def test_nothing_reads_like_a_fault():
    """The page's own code words things plainly; what fails still gets told."""
    index = INDEX.replace('console.error("https://x // y", e)', 'console.error("Failed to load extra module /a.js?v=1", err)').replace("function (e)", "function (err)")
    page = core.assemble_page(index, "elm", app=("Elm", "Elm"))
    assert "Failed to load" not in page and 'window.__haNote("/a.js?v=1")' in page
    glass = core.without_comments(core.glass_script(public_path="elm"))
    assert "error" not in glass.lower() and "home assistant" not in glass.lower()
    assert "__" not in glass.replace("__haNote", "")


def test_the_message_while_the_server_is_away():
    page = core.assemble_page(INDEX, "elm", app=("Elm", "Elm"))
    for text in (core.SOON_TITLE, core.SOON_TEXT, core.SOON_SHORT, core.THANKS, core.WAKING, '"/elm"+\'/healthz\''):
        assert text in page, text


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_note_while_parts_are_starting_goes_by_itself(tmp_path):
    """Run on what the frontend sends: no names, nothing to open, and an end."""
    glass = core.glass_script(public_path="elm")
    kindly = re.search(r"  var paused=false;\n  function kindly\(p\)\{.*?\n  \}\n", glass, re.S).group(0)
    run = tmp_path / "run.js"
    run.write_text(
        kindly + """
        var starting={id:'server-startup',message:{translationKey:'ui.startup_progress.starting'},
          supportingText:{translationKey:'ui.startup_progress.starting_secondary'},duration:-1,dismissable:true,
          action:{text:{translationKey:'ui.startup_progress.details'},action:function(){}}};
        var lost={message:'Connection lost. Reconnecting',duration:-1,dismissable:false};
        var other={message:'Copied',duration:3000,action:{text:'x'}};
        [lost,starting,other].forEach(kindly);
        console.log(JSON.stringify([lost,starting,other]));""",
        encoding="utf-8",
    )
    done = subprocess.run(["node", str(run)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    lost, starting, other = json.loads(done.stdout)
    assert lost["message"] == core.SOON_SHORT and lost["duration"] == -1
    assert starting["message"] == core.WAKING and 0 < starting["duration"] <= 10000
    assert "action" not in starting and "supportingText" not in starting
    assert other == {"message": "Copied", "duration": 3000, "action": {"text": "x"}}


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize(("starting", "reloads"), [(True, 1), (False, 0)])
def test_a_page_handed_out_too_early_opens_once_more(tmp_path, starting, reloads):
    """It waits for the server to have started, and a whole page never asks."""
    glass = core.glass_script(public_path="elm", starting=starting)
    part = re.search(r"  if\((?:true|false)\)\{var tries=0.*?\n  \},3000\);\}\n", glass, re.S).group(0)
    run = tmp_path / "run.js"
    run.write_text(
        """var n=0,asked=[],ticks=[];
        var location={reload:function(){n++;}};
        global.setInterval=function(f){ticks.push(f);return ticks.length;};global.clearInterval=function(){ticks=[];};
        global.setTimeout=function(f){f();};
        var answers=[null,{status:'ok',starting:true},{status:'ok'},{status:'ok',starting:false},{status:'ok',starting:false}];
        global.fetch=function(u){asked.push(u);var a=answers.shift();
          return a?Promise.resolve({ok:true,json:function(){return a;}}):Promise.reject(new Error('away'));};
        """ + part + """
        (async function(){for(var i=0;i<5;i++){ticks.slice().forEach(function(f){f();});await new Promise(setImmediate);
          if(i===2&&n)throw new Error('too early');}
          console.log(JSON.stringify([n,asked]));})();""",
        encoding="utf-8",
    )
    done = subprocess.run(["node", str(run)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    n, asked = json.loads(done.stdout)
    assert n == reloads
    assert asked == (["/elm/healthz"] * 4 if starting else [])


def _loading_screen(tmp_path, answers):
    """What the loading screen says, answer by answer, and how often it opens."""
    glass = core.glass_script(public_path="elm")
    part = re.search(r"  var soon=null,away=false.*?\n  \},300\);\n", glass, re.S).group(0)
    run = tmp_path / "run.js"
    run.write_text(
        "var E='error',now=1e6,n=0,tick,said=[],answers=" + json.dumps(answers) + """;
        Date.now=function(){return now;};Math.random=function(){return 0;};
        function El(){this.children=[];this.style={};this.own='';}
        El.prototype={setAttribute:function(){},appendChild:function(c){this.children.push(c);},
          get textContent(){return this.own+this.children.map(function(c){return c.textContent;}).join('');},
          set textContent(v){this.own=v;},querySelector:function(){return own;}};
        var own=new El();own.error=true;var screen=new El();
        var document={getElementById:function(){return screen;},createElement:function(){return new El();}};
        var location={reload:function(){n++;}};
        global.setInterval=function(f){tick=f;return 1;};global.clearInterval=function(){};
        global.setTimeout=function(f){f();};
        global.fetch=function(){var a=answers.shift();
          return a?Promise.resolve({ok:true,json:function(){return a;}}):Promise.reject(new Error('x'));};
        """ + part + """
        (async function(){while(answers.length){tick();await new Promise(setImmediate);
          said.push([screen.children[0].children[0].textContent,n]);now+=11000;}
          console.log(JSON.stringify(said));})();""",
        encoding="utf-8",
    )
    done = subprocess.run(["node", str(run)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_a_full_page_says_so_and_opens_when_there_is_room(tmp_path):
    def ok(full):
        return {"status": "ok", "starting": False, "full": full}

    assert _loading_screen(tmp_path, [ok("page"), ok("address"), ok("page"), ok("")]) == [
        [core.FULL_TITLE, 0], [core.YOURS_TITLE, 0], [core.FULL_TITLE, 0], [core.FULL_TITLE, 1]]
    # The server away is still an update, also after it was full, and it opens when back.
    assert _loading_screen(tmp_path, [None, None, ok("")]) == [
        [core.SOON_TITLE, 0], [core.SOON_TITLE, 0], [core.SOON_TITLE, 1]]
    assert _loading_screen(tmp_path, [ok("page"), None, ok("")])[-2:] == [[core.SOON_TITLE, 0], [core.SOON_TITLE, 1]]
