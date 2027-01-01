"""The popup of the composer's model, effort and permission chips (#13), and the
command menu's filter line by touch, against a real aegis serve: at 1280 px with
a mouse and at 390 px with touch."""

import json

import pytest

from .test_browser import (  # noqa: F401
    AGENTS,
    CONFIG,
    Server,
    browser,
    new_page,
    phone,
    spawn,
    turns_done,
)
from .test_workflow_store import NAP

pytestmark = [pytest.mark.browser, pytest.mark.slow]

POP = "#chip-pop:not([hidden])"
ROWS = "#chip-pop [role=option]"
ASKING = "#dialog:not([hidden])"

# What the page sends and hears of commands.list, so a test can hold the
# catalog back and know when it arrived.
HOLD_CATALOG = """(() => {
  const send = WebSocket.prototype.send;
  const held = [];
  window.__hold = false;
  window.__listed = 0;
  window.__release = () => { window.__hold = false; for (const go of held.splice(0)) go(); };
  WebSocket.prototype.send = function (d) {
    if (!this.__heard) {
      this.__heard = true;
      this.addEventListener("message", (ev) => String(ev.data).includes('"permissions"') && window.__listed++);
    }
    if (window.__hold && String(d).includes("commands.list")) held.push(() => send.call(this, d));
    else send.call(this, d);
  };
})()"""


# The frames the page sends, so a test can tell which command lines went out.
RECORD = """(() => {
  const send = WebSocket.prototype.send;
  window.__sent = [];
  WebSocket.prototype.send = function (d) { window.__sent.push(String(d)); return send.call(this, d); };
})()"""


@pytest.fixture
def server(tmp_path, fake_claude, fake_opencode):
    # `write`, not the default's `full`, so that choosing full asks.
    config = CONFIG.replace(
        AGENTS, AGENTS.replace("permission: full", "permission: write", 1)
    )
    (tmp_path / ".aegis.yaml").write_text(config)
    s = Server(tmp_path, fake_claude, fake_opencode).start()
    yield s
    s.stop()


class Client:
    """One browser on the page, with a mouse at 1280 px or touch at 390 px."""

    def __init__(self, pg, touch: bool):
        self.pg, self.touch = pg, touch

    def press(self, sel: str) -> None:
        (self.pg.tap if self.touch else self.pg.click)(sel)

    def session(self, url: str) -> str:
        self.pg.goto(url)
        self.pg.wait_for_selector("#a2[data-view=fleet]")
        return spawn(self.pg, "hello")

    def open(self, chip: str) -> None:
        self.press(f"#chip-{chip}")
        self.pg.wait_for_selector(f"{POP} [role=option]")

    def row(self, name: str) -> str:
        return f"{ROWS}:has(.nm:text-is('{name}'))"

    def pick(self, chip: str, value: str) -> None:
        self.open(chip)
        self.press(self.row(value))

    def outside(self) -> None:
        """Press where nothing is: the end of the chips' line."""
        line = self.pg.locator("#composer .chips")
        at = {"x": line.bounding_box()["width"] - 4, "y": 4}
        (line.tap if self.touch else line.click)(position=at)

    def closed(self) -> None:
        self.pg.wait_for_selector("#chip-pop", state="hidden")

    def chip(self, chip: str, text: str) -> None:
        self.pg.wait_for_function(
            "([c, t]) => document.getElementById('chip-' + c).textContent === t",
            arg=[chip, text],
        )

    def box(self) -> str:
        return self.pg.input_value("#input")

    def draft(self, key: str) -> str | None:
        return self.pg.evaluate("k => localStorage.getItem('aegis.draft.' + k)", key)

    def focused(self) -> str:
        return self.pg.evaluate(
            "document.activeElement?.id || document.activeElement?.tagName"
        )

    def caret(self, at: int) -> None:
        self.pg.focus("#input")
        self.pg.evaluate(
            "n => document.getElementById('input').setSelectionRange(n, n)", at
        )

    def see(self, key: str) -> None:
        """Show session `key` as Back and a hand-edited URL do."""
        self.pg.evaluate("k => { location.hash = '#s=' + k }", key)
        self.pg.wait_for_function("k => location.hash === '#s=' + k", arg=key)

    def commands(self) -> list[str]:
        """The command lines the page sent, in order."""
        return self.pg.evaluate(
            """() => window.__sent.filter(d => d.includes("session.send"))
                .map(d => /"text":"(\\/[^"]*)"/.exec(d)?.[1]).filter(Boolean)"""
        )


def client_for(browser, touch: bool, errors: list) -> Client:  # noqa: F811
    pg = phone(browser, errors) if touch else new_page(browser, errors)
    pg.set_default_timeout(8000)
    pg.add_init_script(RECORD)
    return Client(pg, touch)


@pytest.fixture(params=[False, True], ids=["desktop", "phone"])
def client(request, browser):  # noqa: F811
    errors: list = []
    c = client_for(browser, request.param, errors)
    yield c
    assert errors == []


@pytest.fixture
def desktop(browser):  # noqa: F811
    errors: list = []
    yield client_for(browser, False, errors)
    assert errors == []


@pytest.fixture
def handheld(browser):  # noqa: F811
    errors: list = []
    yield client_for(browser, True, errors)
    assert errors == []


# chip: the value it picks, and what the chip reads after it.
PICKS = [
    ("model", "sonnet", "sonnet"),
    ("effort", "low", "low effort"),
    ("perm", "read", "read"),
]
WAS = {"model": "opus", "effort": "high effort", "perm": "write"}


@pytest.mark.parametrize("draft", ["keep me", "/btw a question", "//literal"])
def test_a_chip_never_touches_the_draft(server, client, draft):
    pg = client.pg
    key = client.session(server.url)
    pg.fill("#input", draft)

    def untouched():
        assert client.box() == draft
        assert client.draft(key) == draft

    for chip, value, reads in PICKS:
        client.open(chip)
        untouched()
        if client.touch:
            client.outside()
        else:
            pg.keyboard.press("Escape")
        client.closed()
        untouched()
        assert pg.inner_text(f"#chip-{chip}") == WAS[chip]
        client.pick(chip, value)
        client.closed()
        client.chip(chip, reads)
        untouched()


def test_send_with_a_popup_open_sends_only_the_draft(server, handheld):
    pg = handheld.pg
    handheld.session(server.url)
    pg.fill("#input", "keep me")
    handheld.open("effort")
    pop, box = (
        pg.locator("#chip-pop").bounding_box(),
        pg.locator("#composer .box").bounding_box(),
    )
    assert pop["y"] + pop["height"] <= box["y"] + 1, (pop, box)
    pg.tap("#send")
    turns_done(pg, 2)
    handheld.closed()
    assert pg.locator(".row.user").count() == 2
    assert "keep me" in pg.locator(".row.user").last.text_content()
    assert handheld.commands() == []
    assert pg.inner_text("#chip-effort") == "high effort"


def test_full_asks_and_cancel_keeps_the_mode(server, client):
    pg = client.pg
    first = client.session(server.url)
    second = spawn(pg, "hello")
    client.pick("perm", "full")
    pg.wait_for_selector(ASKING)
    assert pg.inner_text("#dialog .q") == "Give this session full permission?"
    client.press("#dialog .cancel")
    pg.wait_for_selector("#dialog", state="hidden")
    assert pg.inner_text("#chip-perm") == "write"
    client.pick("perm", "full")
    pg.wait_for_selector(ASKING)
    client.press("#dialog .ok")
    client.chip("perm", "full")
    assert client.commands() == ["/permission full"]
    client.see(first)
    client.chip("perm", "write")
    client.see(second)
    client.chip("perm", "full")


def test_changing_session_drops_the_full_question(server, client):
    pg = client.pg
    first = client.session(server.url)
    second = spawn(pg, "hello")
    client.pick("perm", "full")
    pg.wait_for_selector(ASKING)
    client.see(first)
    pg.wait_for_selector("#dialog", state="hidden")
    # A command sent after it, and drawn: one sent by the question would show.
    client.pick("effort", "low")
    client.chip("effort", "low effort")
    assert pg.inner_text("#chip-perm") == "write"
    assert client.commands() == ["/effort low"]
    assert client.focused() != "input"
    client.see(second)
    client.chip("perm", "write")


def test_enter_held_on_full_does_not_answer_the_question(server, desktop):
    pg = desktop.pg
    desktop.session(server.url)
    desktop.open("perm")
    pg.keyboard.press("Home")
    while pg.inner_text("#chip-pop .cmd-row.on .nm") != "full":
        pg.keyboard.press("ArrowDown")
    for _ in range(3):
        pg.keyboard.down("Enter")  # the second and third are repeats
    assert pg.is_hidden("#dialog")
    pg.keyboard.up("Enter")
    pg.wait_for_selector(ASKING)
    assert pg.inner_text("#chip-perm") == "write"
    pg.keyboard.press("Enter")  # a new press, on the focused OK
    desktop.chip("perm", "full")


def test_closing_by_esc_outside_and_second_press(server, client):
    pg = client.pg
    client.session(server.url)
    for chip in ("model", "effort", "perm"):
        for close in (
            lambda: pg.keyboard.press("Escape"),
            client.outside,
            lambda: client.press(f"#chip-{chip}"),
        ):
            client.open(chip)
            assert pg.get_attribute(f"#chip-{chip}", "aria-expanded") == "true"
            close()
            client.closed()
            assert pg.get_attribute(f"#chip-{chip}", "aria-expanded") == "false"
            assert pg.get_attribute(f"#chip-{chip}", "aria-haspopup") == "listbox"
    assert client.commands() == []


def test_the_popups_esc_does_not_arm_the_interrupt(server, client):
    pg = client.pg
    client.session(server.url)
    pg.fill("#input", "/busy 2")
    client.press("#send")
    pg.wait_for_selector(".row.tool.running")
    client.open("effort")
    pg.keyboard.press("Escape")
    client.closed()
    pg.keyboard.press("Escape")  # the first of two: it only arms
    # Hidden on a phone, which has no Esc key of its own.
    pg.wait_for_selector("#working .wesc [data-t$='escapeAgain']", state="attached")
    turns_done(pg, 2)
    assert pg.locator(".row.sys .body").last.text_content().startswith("done in")


def test_the_caret_returns_to_the_box(server, client):
    pg = client.pg
    client.session(server.url)
    pg.fill("#input", "hello world")
    client.caret(5)
    client.pick("effort", "low")
    client.closed()
    assert client.focused() == "input"
    pg.keyboard.type("1")
    assert client.box() == "hello1 world"
    for answer, typed, reads in ((".cancel", "2", "write"), (".ok", "3", "full")):
        client.pick("perm", "full")
        pg.wait_for_selector(ASKING)
        client.press(f"#dialog {answer}")
        pg.wait_for_selector("#dialog", state="hidden")
        assert client.focused() == "input"
        pg.keyboard.type(typed)
        client.chip("perm", reads)
    assert client.box() == "hello123 world"
    # A second chip over an open popup keeps what the first one found.
    client.open("effort")
    client.open("model")
    assert pg.locator("#chip-pop").count() == 1
    assert pg.get_attribute("#chip-effort", "aria-expanded") == "false"
    client.press("#chip-model")
    client.closed()
    assert client.focused() == "input"
    pg.keyboard.type("4")
    assert client.box() == "hello1234 world"


@pytest.mark.parametrize("answer", [".cancel", ".ok"])
def test_text_typed_over_an_open_popup_keeps_the_caret(server, handheld, answer):
    """On touch the box keeps its keys while the popup is open, so the caret to
    go back to is where that typing left it, not where the chip found it."""
    pg = handheld.pg
    handheld.session(server.url)
    pg.fill("#input", "hello ")
    handheld.caret(6)
    handheld.open("effort")
    pg.keyboard.type("wor")
    handheld.open("perm")  # a second chip takes over the first one's caret
    pg.keyboard.type("ld")
    handheld.press(handheld.row("full"))
    pg.wait_for_selector(ASKING)
    handheld.press(f"#dialog {answer}")
    pg.wait_for_selector("#dialog", state="hidden")
    assert handheld.focused() == "input"
    pg.keyboard.type("!")
    assert handheld.box() == "hello world!"


def test_the_box_gets_no_focus_it_did_not_have(server, client):
    pg = client.pg
    first = client.session(server.url)
    spawn(pg, "hello")
    pg.evaluate("document.getElementById('input').blur()")

    def without():
        client.closed()
        assert client.focused() != "input"

    client.pick("effort", "low")
    without()
    client.open("effort")
    pg.keyboard.press("Escape")
    without()
    client.open("effort")
    client.press("#chip-effort")
    without()
    client.pick("perm", "full")
    pg.wait_for_selector(ASKING)
    client.press("#dialog .cancel")
    assert client.focused() != "input"
    # Nor after a change of view, from a box that had it: with a mouse the popup
    # held the focus. On touch the box never lost it.
    if not client.touch:
        pg.focus("#input")
        client.open("effort")
        client.see(first)
        without()


def test_enter_applies_the_row_and_sends_nothing(server, desktop):
    pg = desktop.pg
    desktop.session(server.url)
    pg.fill("#input", "keep me")
    desktop.open("effort")
    on = "#chip-pop .cmd-row.on .nm"
    assert pg.inner_text(on) == "high"  # the current one, marked
    current = pg.locator(f"{ROWS}[aria-selected=true]")
    assert current.count() == 1 and current.locator(".nm").inner_text() == "high"
    assert current.locator("use[href='#g-done']").count() == 1
    pg.keyboard.press("Home")
    assert pg.inner_text(on) == "low"
    pg.keyboard.press("End")
    assert pg.inner_text(on) == "max"
    pg.keyboard.press("ArrowDown")
    pg.keyboard.press("ArrowDown")
    assert pg.inner_text(on) == "medium"
    pg.keyboard.press("ArrowUp")
    pg.keyboard.down("Enter")
    pg.keyboard.down("Enter")  # held: the box, focused again, sends nothing
    pg.keyboard.up("Enter")
    desktop.closed()
    desktop.chip("effort", "low effort")
    assert desktop.box() == "keep me"
    assert pg.locator(".row.user").count() == 1
    # The current value only closes.
    desktop.pick("effort", "low")
    desktop.closed()
    desktop.pick("perm", "read")
    desktop.chip("perm", "read")
    assert desktop.commands() == ["/effort low", "/permission read"]


def test_letters_in_the_list_fire_no_shortcut(server, desktop):
    pg = desktop.pg
    key = desktop.session(server.url)
    desktop.open("effort")
    for k in ("n", "j", "k", "g", "z", "/", "?", "0", "Space", "ArrowLeft"):
        pg.keyboard.press(k)
    assert pg.is_visible("#chip-pop")
    assert pg.evaluate("location.hash") == f"#s={key}"
    assert not pg.is_visible("#keymap")
    assert pg.evaluate("!!document.activeElement.closest('#chip-pop')")


def test_the_model_filter_matches_and_offers_the_typed_name(server, desktop):
    pg = desktop.pg
    desktop.session(server.url)
    names = f"{ROWS} .nm"

    def typed(text):
        desktop.open("model")
        assert desktop.focused() == "chip-pop-filter"
        pg.keyboard.type(text)

    typed("so")
    assert pg.locator(names).all_inner_texts() == ["sonnet", "so"]
    pg.keyboard.press("Enter")  # the best match first
    desktop.chip("model", "sonnet")
    # A full id no row names: its own row.
    typed("fake-haiku")
    assert pg.locator(names).all_inner_texts() == ["fake-haiku"]
    pg.keyboard.press("Enter")
    desktop.chip("model", "haiku")
    desktop.press("#chip-effort")
    pg.wait_for_selector(f"{POP} >> text=Haiku takes no effort level.")
    assert pg.locator(ROWS).count() == 0
    pg.keyboard.press("Enter")
    pg.keyboard.press("Escape")
    desktop.closed()
    typed("nope-model")
    pg.keyboard.press("Enter")
    pg.wait_for_selector(".toast.error .msg:has-text(\"no model 'nope-model'\")")
    assert pg.inner_text("#chip-model") == "haiku"


def test_a_chip_closes_the_command_menu(server, client):
    pg = client.pg
    client.session(server.url)
    client.press("#input")
    pg.keyboard.type("/mo")
    pg.wait_for_selector("#cmd-menu:not([hidden])")
    client.open("effort")
    assert pg.is_hidden("#cmd-menu")
    assert client.box() == "/mo"
    # And the menu closes the popup.
    pg.fill("#input", "")
    pg.keyboard.press("Alt+/")
    pg.wait_for_selector("#cmd-menu:not([hidden])")
    client.closed()


def test_late_values_open_nothing(server, client):
    pg = client.pg
    pg.add_init_script(HOLD_CATALOG)
    first = client.session(server.url)
    spawn(pg, "hello")
    pg.evaluate("window.__hold = true")
    client.press("#chip-effort")
    pg.wait_for_selector(f"{POP} >> text=Loading")
    pg.keyboard.press("Escape")
    client.closed()
    client.press("#chip-effort")
    pg.wait_for_selector(POP)
    client.see(first)
    client.closed()
    pg.evaluate("window.__release()")
    pg.wait_for_function("window.__listed >= 1")
    assert pg.is_hidden("#chip-pop")
    assert pg.is_hidden("#cmd-menu")


def test_a_command_menu_closed_while_loading_stays_closed(server, client):
    pg = client.pg
    pg.add_init_script(HOLD_CATALOG)
    client.session(server.url)
    pg.evaluate("window.__hold = true")
    client.press("#input")
    pg.keyboard.type("/mo")
    client.press("#chip-effort")
    pg.wait_for_selector(f"{POP} >> text=Loading")
    pg.evaluate("window.__release()")
    pg.wait_for_selector(f"{POP} [role=option]")
    assert pg.is_hidden("#cmd-menu")


def test_values_that_cannot_be_read_close_the_popup(server, browser):  # noqa: F811
    errors: list = []
    client = client_for(browser, False, errors)
    pg = client.pg
    pg.add_init_script(
        """(() => { const send = WebSocket.prototype.send;
        WebSocket.prototype.send = function (d) {
          send.call(this, String(d).replace('"commands.list"', '"commands.gone"')); }; })()"""
    )
    client.session(server.url)
    pg.click("#chip-effort")
    pg.wait_for_selector(".toast.error")
    assert pg.locator("#chip-pop").count() == 1
    client.closed()


def test_the_popup_stays_in_the_window_above_the_box(server, handheld):
    pg = handheld.pg
    handheld.session(server.url)
    pg.fill("#input", "one\ntwo\nthree\nfour")
    for chip in ("model", "effort", "perm"):
        handheld.open(chip)
        pop = pg.locator("#chip-pop").bounding_box()
        box = pg.locator("#composer .box").bounding_box()
        assert pop["x"] >= 0 and pop["x"] + pop["width"] <= 390, pop
        assert pop["y"] >= 0 and pop["y"] + pop["height"] <= box["y"] + 1, (pop, box)
        assert min(r.bounding_box()["height"] for r in pg.locator(ROWS).all()) >= 44
    handheld.open("model")
    assert (
        pg.evaluate(
            "parseFloat(getComputedStyle(document.getElementById('chip-pop-filter')).fontSize)"
        )
        >= 16
    )
    # A short window: the list scrolls in the room above the box.
    pg.set_viewport_size({"width": 390, "height": 360})
    pg.tap("#chip-effort")
    pg.wait_for_selector(f"{POP} [role=option]")
    pg.wait_for_function(
        "document.getElementById('chip-pop').getBoundingClientRect().top >= 0"
    )
    assert pg.evaluate(
        "(() => { const l = document.querySelector('#chip-pop [role=listbox]');"
        " return l.scrollHeight > l.clientHeight })()"
    )


def test_opening_on_touch_keeps_the_box_and_its_keys(server, handheld):
    pg = handheld.pg
    handheld.session(server.url)
    pg.tap("#input")
    pg.keyboard.type("ab")
    handheld.open("effort")
    assert handheld.focused() == "input"
    pg.keyboard.type("c")
    assert handheld.box() == "abc"
    pg.tap(handheld.row("low"))
    handheld.chip("effort", "low effort")
    pg.keyboard.type("d")
    assert handheld.box() == "abcd"
    # The model's filter raises the keyboard only when tapped.
    handheld.open("model")
    assert handheld.focused() == "input"
    pg.tap("#chip-pop-filter")
    pg.keyboard.type("son")
    first = pg.locator(ROWS).first
    assert first.locator(".nm").inner_text() == "sonnet"
    first.tap()
    handheld.chip("model", "sonnet")
    assert handheld.focused() == "input"
    pg.keyboard.type("e")
    assert handheld.box() == "abcde"


# -- the command menu's filter line: Alt+/ and the palette's workflow action --

LINE = "#cmd-filter:not([hidden])"


def overlay(pg, typed: str = "") -> None:
    pg.keyboard.press("Alt+/")
    pg.wait_for_selector(LINE)
    pg.wait_for_selector("#cmd-menu .cmd-row")
    if typed:
        pg.keyboard.type(typed)


def run_a_workflow(pg) -> None:
    pg.keyboard.press("Control+k")
    pg.wait_for_selector("#palette", state="visible")
    pg.keyboard.type("run a saved workflow")
    pg.keyboard.press("Enter")
    pg.wait_for_selector("#cmd-menu:not([hidden]) .cmd-row >> text=Nap")


def test_run_a_saved_workflow_keeps_the_draft(server, client):
    pg = client.pg
    pg.goto(server.url)
    pg.wait_for_selector("#a2[data-view=fleet]")
    key = spawn(pg, "/mcp workflow_save " + json.dumps({"definition": NAP}))
    # With nothing to keep, the box itself, as before.
    run_a_workflow(pg)
    assert client.box() == "/workflow "
    assert pg.is_hidden("#cmd-filter")
    pg.keyboard.press("Escape")
    pg.fill("#input", "keep me")
    run_a_workflow(pg)
    assert pg.input_value("#cmd-filter") == "/workflow "
    assert client.box() == client.draft(key) == "keep me"
    # A row, then Run, runs that workflow.
    client.press("#cmd-menu .cmd-row >> text=Nap")
    assert pg.input_value("#cmd-filter") == "/workflow nap "
    client.press("#cmd-run")
    pg.wait_for_selector("#cmd-menu", state="hidden")
    assert client.commands()[-1] == "/workflow nap"
    assert client.box() == client.draft(key) == "keep me"


def test_run_completes_then_sends_by_touch(server, handheld):
    pg = handheld.pg
    handheld.session(server.url)
    pg.fill("#input", "keep me")
    overlay(pg, "effort lo")
    pg.tap("#cmd-run")
    assert pg.input_value("#cmd-filter") == "/effort low "
    assert handheld.commands() == []
    pg.tap("#cmd-run")
    pg.wait_for_selector("#cmd-menu", state="hidden")
    handheld.chip("effort", "low effort")
    assert handheld.commands() == ["/effort low"]
    assert handheld.box() == "keep me"
    assert pg.get_attribute("#cmd-filter", "enterkeyhint") == "send"
    overlay(pg, "effort ")
    size = (
        "parseFloat(getComputedStyle(document.getElementById('cmd-filter')).fontSize)"
    )
    assert pg.evaluate(size) >= 16
    for button in ("#cmd-run", "#cmd-cancel"):
        assert pg.locator(button).bounding_box()["height"] >= 44


def test_cancel_and_a_press_outside_close_the_filter_line(server, handheld):
    pg = handheld.pg
    handheld.session(server.url)
    pg.fill("#input", "keep me")
    overlay(pg, "effort low")
    pg.tap("#cmd-cancel")
    pg.wait_for_selector("#cmd-menu", state="hidden")
    assert handheld.focused() == "input"
    overlay(pg, "effort low")
    handheld.outside()
    pg.wait_for_selector("#cmd-menu", state="hidden")
    assert handheld.focused() != "input"
    # A chip is outside it: its popup takes its place.
    overlay(pg)
    handheld.open("effort")
    assert pg.is_hidden("#cmd-menu")
    assert handheld.commands() == []
    assert handheld.box() == "keep me"


def test_the_filter_line_gives_the_focus_back(server, client):
    pg = client.pg
    first = client.session(server.url)
    pg.fill("#input", "hello world")
    client.caret(5)

    def held_enter():
        # On touch Enter in the box adds a line: a held key is a mouse user's.
        if client.touch:
            return pg.keyboard.press("Enter")
        pg.keyboard.down("Enter")
        pg.keyboard.down("Enter")  # a repeat, in the box by now: sends nothing
        pg.keyboard.up("Enter")

    ways = [
        ("effort lo", lambda: pg.keyboard.press("Escape"), "1"),
        ("effort lo", lambda: client.press("#cmd-cancel"), "2"),
        ("effort low ", held_enter, "3"),
        ("effort max ", lambda: client.press("#cmd-run"), "4"),
    ]
    for typed, close, marker in ways:
        overlay(pg, typed)
        close()
        pg.wait_for_selector("#cmd-menu", state="hidden")
        assert client.focused() == "input", marker
        pg.keyboard.type(marker)
    assert client.box() == "hello1234 world"
    assert client.commands() == ["/effort low", "/effort max"]
    # Not to a box that did not have it, nor after a change of view.
    pg.evaluate("document.getElementById('input').blur()")
    overlay(pg)
    pg.keyboard.press("Escape")
    assert client.focused() != "input"
    spawn(pg, "hello")
    pg.fill("#input", "a draft")
    overlay(pg)
    client.see(first)
    pg.wait_for_selector("#cmd-menu", state="hidden")
    assert client.focused() != "input"
