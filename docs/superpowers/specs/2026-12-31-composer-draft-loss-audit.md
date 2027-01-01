# Which composer controls lose the draft (#12)

Status: measured. The fix is #13.

Every control below was pressed in headless Chromium against a real
`aegis serve` with the fake claude, on `main` at 4eb8d95c, with text already in
the message box. 41 cases, at 1280 px with a mouse and at 390 px with touch.

## Controls that lose the draft

| control | when | what happens |
|---|---|---|
| Model, effort and permission chips | the draft starts with `/`, such as a half-written `/btw …` or `/loop …`, or with the `//` escape | the box is replaced with `/model `, `/effort ` or `/permission ` |
| Run a saved workflow (Ctrl+K palette) | any draft | the box and the stored draft are both replaced with `/workflow ` |

The chips' click handler in `client/js/app.js` opens the menu's own filter line
only when the draft does not start with `/`; otherwise it writes to the box.
The palette's `workflow` action writes to the box without looking at it.

## Controls that seem to lose it

Over a draft that does not start with `/`, a chip opens the filter line above
the box and the draft stays. On a phone that line cannot be confirmed by touch:

- tapping a value only completes the filter (`/effort low`), and tapping it
  again does nothing;
- **Send sends the draft**, closes the menu and leaves the effort unchanged. To
  the person, the text vanished and the setting did not change;
- tapping outside, or the chip again, does not close it. Typing in the box does;
- Enter applies it in emulation. A person reported that the Enter key of a real
  phone does nothing there; this was not reproduced.

With a mouse, a click on a value also only completes the filter. After the
filter line closes, by Esc or by running the command, the focus is on the page
and not in the box: typing " sigue" left only "gue", because the first keys went
to the page's shortcuts.

## Controls that keep it

| control | checked |
|---|---|
| Alt+/ | over plain text it opens the filter line; over a `/` draft it completes the draft in place |
| Attach files | the draft stays |
| Another tab and back; reload | the draft is restored |
| New tab: agent, model, effort and permission chips | over plain text and over a `/` draft |

Read in the code and not pressed: dictation, Ask, Ask aside, Reply, Edit and
resend, and a reply chip's Insert into composer add their text to the draft. A
click on a reply chip sends the reply and leaves the draft alone.
