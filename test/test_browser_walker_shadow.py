"""The snapshot walker in a real headless Chromium, on a web-component dialog.

Alaska Airlines draws its fare upsell as ``<fs-auro-dialog>``: a 0-px-high host
whose open shadow root holds a fixed dialog with a ``<slot>``, and the dialog's
content (a scroll box) is the host's light-DOM child. Its buttons are
``<auro-button>``s: an inner shadow ``<button>`` around a ``<slot>``, labelled by
the host's text. ``offsetParent`` is null across the shadow boundary and a shadow
button's own ``textContent`` holds no slotted text, so the walker judges
visibility with ``checkVisibility()`` and names through ``assignedNodes()``.

The browser is pinned, never searched for: set ``KIROCREW_TEST_CHROMIUM`` to a
Chromium binary to run this test, which skips without it. The same page shape
runs on every CI host in ``website/src/test/snapshotWalker.shadowDom.test.ts``.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import pytest
from spawn_test_helpers import unblocked_signals

from kiro_crew.browser_harness import ops
from kiro_crew.browser_harness.relay import CdpRelay

CHROMIUM_ENV = "KIROCREW_TEST_CHROMIUM"
#: The html-read checks run only on the Chromium binary pinned in the variable.
needs_chromium = pytest.mark.skipif(
    not os.environ.get(CHROMIUM_ENV), reason=f"needs a Chromium binary pinned in {CHROMIUM_ENV}"
)

PAGE = """<!doctype html><html><body style="margin:0">
<script>
class XButton extends HTMLElement {
  constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML =
    '<button style="padding:8px"><span style="overflow:hidden"><slot></slot></span></button>'; }
}
class XDialog extends HTMLElement {
  constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML =
    '<div style="position:fixed;top:40px;left:40px;width:400px;height:200px;background:#fff"><slot></slot></div>'; }
}
class XLabel extends HTMLElement {
  constructor() { super(); this.attachShadow({mode: 'open'}).innerHTML =
    '<button style="padding:8px"><slot name="label"></slot><slot style="display:none"></slot></button>'; }
}
customElements.define('x-button', XButton);
customElements.define('x-dialog', XDialog);
customElements.define('x-label', XLabel);
</script>
<main><p>Fares</p><x-button id="cart">Add to cart</x-button>
<x-button id="pay">Pay<textarea style="display:none">tok-in-markup</textarea><span hidden>note-hidden</span></x-button>
<x-button>Continue <span style="display:contents">to seats</span></x-button>
<x-button>$1<span>.99</span></x-button>
<x-label><span slot="label">Book</span>stray-text</x-label></main>
<x-dialog style="display:block;height:0"><div style="position:relative;overflow:auto;height:180px">
  <h2>Get your money back</h2><x-button>Continue with flights</x-button></div></x-dialog>
<div style="display:none"><button>Hidden away</button></div>
</body></html>"""

_INPUT_TYPES = (
    "button",
    "checkbox",
    "color",
    "date",
    "datetime-local",
    "email",
    "file",
    "hidden",
    "image",
    "month",
    "number",
    "password",
    "radio",
    "range",
    "reset",
    "search",
    "submit",
    "tel",
    "text",
    "time",
    "url",
    "week",
)


def _value_carriers(name: str) -> str:
    inputs = "".join(
        (
            f'<input type="{input_type}" name="{name}" value="' f'{input_type.upper()}-LABEL">'
            if input_type in {"button", "reset", "submit"}
            else f'<input type="{input_type}" name="{name}" ' 'value="CONTROL-STATE-SENTINEL">'
        )
        for input_type in _INPUT_TYPES
    )
    option_label = (
        f"SECRET-{name.upper()}-OPTION-LABEL"
        if name.startswith("apiToken")
        else "plain option label"
    )
    return (
        inputs
        + f'<textarea name="{name}">CONTROL-STATE-SENTINEL</textarea>'
        + f'<select name="{name}"><optgroup value="CONTROL-STATE-SENTINEL">'
        + f'<option value="CONTROL-STATE-SENTINEL">{option_label}</option></optgroup></select>'
        + '<datalist><option value="CONTROL-STATE-SENTINEL">choice</option></datalist>'
        + '<button value="CONTROL-STATE-SENTINEL">button label</button>'
        + '<output value="CONTROL-STATE-SENTINEL">output label</output>'
        + '<meter value="CONTROL-STATE-SENTINEL">meter label</meter>'
        + '<progress value="CONTROL-STATE-SENTINEL">progress label</progress>'
        + '<ol><li value="CONTROL-STATE-SENTINEL">item</li></ol>'
        + '<data value="CONTROL-STATE-SENTINEL">data label</data>'
        + f'<object><param name="{name}" value="CONTROL-STATE-SENTINEL"></object>'
        + "".join(
            f'<div role="{role}" name="{name}" value="CONTROL-STATE-SENTINEL" '
            'aria-valuenow="CONTROL-STATE-SENTINEL" '
            'aria-valuetext="CONTROL-STATE-SENTINEL">role label</div>'
            for role in ("slider", "spinbutton", "combobox", "textbox")
        )
    )


HTML_READ_PAGE = (
    "<!doctype html><html><body><p>kept prose</p>"
    + _value_carriers("quantity")
    + _value_carriers("apiToken")
    + "<template>"
    + _value_carriers("quantity")
    + _value_carriers("apiTokenTemplate")
    + "</template>"
    + "".join(
        f'<{tag}><input value="RAW-TEXT-SENTINEL"></{tag}>'
        for tag in (
            "script",
            "style",
            "xmp",
            "iframe",
            "noembed",
            "noframes",
            "noscript",
            "textarea",
        )
    )
    + '<plaintext><input value="RAW-TEXT-SENTINEL"></plaintext></body></html>'
)

_LISTENING = re.compile(rb"DevTools listening on (ws://\S+)")


async def _evaluate(
    binary: str,
    profile: Path,
    page: str,
    expression: str,
) -> Any:
    with unblocked_signals():
        proc = await asyncio.create_subprocess_exec(
            binary,
            "--headless=new",
            "--no-first-run",
            "--disable-gpu",
            "--no-sandbox",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile}",
            "about:blank",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            # The browser's per-user state outside --user-data-dir (NSS db, caches)
            # goes under HOME and XDG dirs: point them, and the CWD, into the test's
            # own directory so nothing outlives the run. Chromium's singleton socket
            # lives in TMPDIR and aborts on a path past the unix-socket limit, which
            # the runner's per-test temp base can exceed.
            cwd=str(profile.parent),
            env={
                **os.environ,
                "HOME": str(profile.parent / "home"),
                "XDG_CACHE_HOME": str(profile.parent / "cache"),
                "XDG_CONFIG_HOME": str(profile.parent / "config"),
                "TMPDIR": os.environ.get("KIROCREW_TEST_SHORT_TMP_ROOT") or tempfile.gettempdir(),
            },
        )
    relay = CdpRelay()
    drain: asyncio.Task[bytes] | None = None
    try:
        assert proc.stderr is not None
        url = None
        while url is None:
            line = await asyncio.wait_for(proc.stderr.readline(), 30)
            if not line:
                raise RuntimeError("chromium exited before it listened")
            found = _LISTENING.search(line)
            url = found.group(1).decode() if found else None
        # Keep reading so a chatty Chromium never blocks on a full pipe.
        drain = asyncio.ensure_future(proc.stderr.read())
        await relay.start(url)
        target = (await relay.send("Target.createTarget", {"url": "about:blank"}))["targetId"]

        async def ignore(_msg: dict[str, Any]) -> None:
            return None

        sid = await relay.attach(target, ignore)
        tree = await relay.send("Page.getFrameTree", {}, sid)
        frame = tree["frameTree"]["frame"]["id"]
        # Parses and runs the page's scripts before it answers, so the custom
        # elements are defined and upgraded by the time the walker runs.
        await relay.send("Page.setDocumentContent", {"frameId": frame, "html": page}, sid)
        out = await relay.send(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True},
            sid,
        )
        return out["result"]["value"]
    finally:
        await relay.close()
        if proc.returncode is None:
            proc.terminate()
        await asyncio.wait_for(proc.wait(), 30)
        if drain is not None:
            await drain


async def _snapshot(binary: str, profile: Path) -> list[dict[str, Any]]:
    value = await _evaluate(binary, profile, PAGE, f"{ops.WALKER_SOURCE}.snapshot()")
    return value["nodes"]


def test_a_slotted_web_component_dialog_and_its_buttons_are_in_the_snapshot(
    tmp_path: Path,
) -> None:
    binary = os.environ.get(CHROMIUM_ENV, "")
    if not binary:
        pytest.skip(f"{CHROMIUM_ENV} is not set")
    nodes = asyncio.run(_snapshot(binary, tmp_path / "profile"))
    buttons = [n["name"] for n in nodes if n["role"] == "button"]
    # A shadow <button> is named by the text slotted into it.
    assert "Add to cart" in buttons
    # Slotted field text and hidden slotted text never join a name.
    assert "Pay" in buttons
    assert not any("tok-in-markup" in b or "note-hidden" in b for b in buttons)
    # A display:contents wrapper's text counts; pieces join as drawn; a hidden
    # slot adds nothing.
    assert "Continue to seats" in buttons
    assert "$1.99" in buttons
    assert "Book" in buttons
    # The dialog slotted into a fixed shadow box is walked, buttons and heading.
    assert "Continue with flights" in buttons
    assert any(n["role"] == "heading" and n["name"] == "Get your money back" for n in nodes)
    # display: none still hides.
    assert "Hidden away" not in buttons
    assert all(n.get("ref") for n in nodes if n["role"] == "button")


@needs_chromium
def test_html_read_blanks_control_state_and_raw_text_bodies(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    out = asyncio.run(
        _evaluate(
            binary,
            tmp_path / "html-profile",
            HTML_READ_PAGE,
            f"{ops.WALKER_HTML_SOURCE}.read(null, 'html')",
        )
    )
    assert out["ok"] is True
    html = out["content"]
    assert "CONTROL-STATE-SENTINEL" not in html
    assert "RAW-TEXT-SENTINEL" not in html
    assert "SECRET-APITOKEN-OPTION-LABEL" not in html
    # No secret-name check runs inside template content, inert markup no one
    # types into: its option text comes back as page text does.
    assert "SECRET-APITOKENTEMPLATE-OPTION-LABEL" in html
    assert 'value="SUBMIT-LABEL"' in html
    assert 'value="RESET-LABEL"' in html
    assert 'value="BUTTON-LABEL"' in html
    assert "kept prose" in html
    assert ">button label</button>" in html


@needs_chromium
def test_html_read_drops_an_attribute_name_set_attribute_refuses(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    page = (
        '<!doctype html><html><head><base href="https://site.example/app/"></head>'
        '<body><div @keydown="ATTR-NAME-SECRET" '
        '@click.prevent="/go?token=ATTR-URL-SECRET&amp;v=2">kept text</div>'
        '<a href="https:\\\\alice:BS-1@files.example/report">a</a>'
        '<a href="http://[::1?token=BAD-1">b</a>'
        '<img data-src="//user:DSRC-1@cdn.example/a.png">'
        '<div data-z="https://u:SP-4 PART@h.example/">z</div>'
        '<div title="note: plain" data-next="/relative/page">k</div></body></html>'
    )
    out = asyncio.run(
        _evaluate(
            binary, tmp_path / "attr-profile", page, f"{ops.WALKER_HTML_SOURCE}.read(null, 'html')"
        )
    )
    assert out["ok"] is True
    html = out["content"]
    assert "ATTR-NAME-SECRET" not in html
    assert "ATTR-URL-SECRET" not in html
    assert "@click" not in html
    for secret in ("alice", "BS-1", "BAD-1", "user", "DSRC-1", "SP-4", "PART"):
        assert secret not in html
    assert 'href="https://files.example/report"' in html
    assert '<a href="">b</a>' in html
    assert "<img><div>z</div>" in html
    assert '<div title="note: plain">k</div>' in html
    assert "<div>kept text</div>" in html


@needs_chromium
def test_html_read_keeps_only_the_listed_attributes(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    page = (
        '<!doctype html><html><head><base href="https://site.example/app/"></head><body>'
        '<img id="i" data-srcset="/a.png 1x, //alice:LIST-1@cdn.example/b.png 2x" '
        'srcset="/a.png 1x, //bob:LIST-2@cdn.example/b.png 2x">'
        '<a id="p" href="/x" ping="/a //carol:LIST-3@h.example/b" style="color:red" '
        'onclick="steal(\'LIST-4\')" data-kind="card">p</a>'
        '<select id="s" data-kc-asked>ASKED-STRAY<option value="v" label="ASKED-LABEL">'
        "ASKED-OPTION</option>"
        "</select></body></html>"
    )
    out = asyncio.run(
        _evaluate(
            binary, tmp_path / "allow-profile", page, f"{ops.WALKER_HTML_SOURCE}.read(null, 'html')"
        )
    )
    assert out["ok"] is True
    html = out["content"]
    for secret in ("alice", "LIST-1", "bob", "LIST-2", "carol", "LIST-3", "LIST-4"):
        assert secret not in html
    for secret in ("ASKED-STRAY", "ASKED-LABEL", "ASKED-OPTION"):
        assert secret not in html
    for dropped in ("data-srcset", "ping", "style", "onclick", "data-kind", "data-kc-asked"):
        assert f" {dropped}=" not in html
    assert (
        '<img id="i" srcset="https://site.example/a.png 1x, https://cdn.example/b.png 2x">' in html
    )
    assert '<a id="p" href="https://site.example/x">p</a>' in html
    assert '<select id="s"><option></option></select>' in html


@needs_chromium
def test_html_read_empties_the_chosen_option_copy_a_secret_select_makes_again(
    tmp_path: Path,
) -> None:
    """A copied option that loses `selected` makes Chromium copy the newly chosen
    option into `selectedcontent`; that copy must hold no text either."""
    binary = os.environ[CHROMIUM_ENV]
    page = (
        "<!doctype html><html><body>"
        '<select id="s" name="apiToken"><button><selectedcontent></selectedcontent></button>'
        '<option>FIRST-OPTION<b title="OPTION-TITLE">FIRST-BOLD</b></option>'
        "<option selected>CHOSEN-OPTION</option></select>"
        '<select id="q" name="quantity"><button><selectedcontent></selectedcontent></button>'
        "<option>one</option><option selected>two</option></select>"
        '<select id="d" name="apiToken2"><button><selectedcontent></selectedcontent></button>'
        "<option selected disabled>CHOOSE-OPTION</option>"
        '<option><span title="LATER-TITLE">LATER-TEXT</span></option></select>'
        '<select id="z" name="size" size="2"><button><selectedcontent></selectedcontent></button>'
        '<option>one</option><option selected><span data-note="SIZE-DATA">three</span></option>'
        '</select><select id="t" name="apiToken3"><button><selectedcontent></selectedcontent></button>'
        '<option selected>DIRECT-TEXT<b title="DEEP-TITLE">DEEP-TEXT</b></option>'
        "</select></body></html>"
    )
    # The walker runs only where the page has the customizable select, so a
    # browser without it skips instead of failing on markup it parses otherwise.
    read = f"{ops.WALKER_HTML_SOURCE}.read(null, 'html')"
    expression = (
        "(function () { var c = CSS.supports('appearance', 'base-select');"
        f" return {{ customizable: c, read: c ? {read} : null }}; }})()"
    )
    both = asyncio.run(_evaluate(binary, tmp_path / "chosen-profile", page, expression))
    if not both["customizable"]:
        pytest.skip("this Chromium has no customizable select (appearance: base-select)")
    out = both["read"]
    assert out["ok"] is True
    html = out["content"]
    for secret in (
        "FIRST-OPTION",
        "OPTION-TITLE",
        "FIRST-BOLD",
        "CHOSEN-OPTION",
        "CHOOSE-OPTION",
        "LATER-TITLE",
        "LATER-TEXT",
        "SIZE-DATA",
        "DIRECT-TEXT",
        "DEEP-TITLE",
        "DEEP-TEXT",
    ):
        assert secret not in html
    assert (
        '<select id="s" name="apiToken"><button><selectedcontent><b></b></selectedcontent>'
        "</button><option><b></b></option><option></option></select>" in html
    )
    assert "<selectedcontent>two</selectedcontent>" in html


@needs_chromium
def test_html_read_of_a_frame_ref_resolves_against_the_frame_base_url(tmp_path: Path) -> None:
    binary = os.environ[CHROMIUM_ENV]
    # The frame is written in place, so it is same-origin and ready before the
    # walker runs, and its own <base> differs from the top page's.
    page = (
        '<!doctype html><html><head><base href="https://site.example/app/"></head>'
        '<body><iframe id="f"></iframe><script>'
        "var d = document.getElementById('f').contentDocument; d.open();"
        'd.write(\'<base href="https://site.example/app/frame/">'
        '<a href="next.html">frame link</a>\'); d.close();'
        "</script></body></html>"
    )
    expression = (
        f"(function () {{ var w = {ops.WALKER_HTML_SOURCE};"
        " var n = w.snapshot().nodes.filter(function (x) { return x.name === 'frame link'; });"
        " return n.length ? w.read(n[0].ref, 'html') : null; })()"
    )
    out = asyncio.run(_evaluate(binary, tmp_path / "frame-profile", page, expression))
    assert out is not None, "the snapshot gave the frame's link no ref"
    assert out["content"] == '<a href="https://site.example/app/frame/next.html">frame link</a>'
