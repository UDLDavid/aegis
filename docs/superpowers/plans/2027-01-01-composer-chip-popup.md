# Composer chip popup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Changing a session's model, effort or permission from its chip takes one tap and never touches the draft.

**Architecture:** A new module, `client/js/chippop.js`, draws one popup above the composer and is told what to load and run by `app.js`. Its rows come from `complete()` in `commands.js`, so chip and typed command offer the same values. The command menu's filter line gains Run and Cancel and gives the focus back.

**Tech Stack:** The client's plain ES modules and CSS; pytest with Playwright against a real `aegis serve`.

**Spec:** `docs/superpowers/specs/2026-12-31-composer-chip-popup-design.md`

## Global Constraints

- No code path of a chip writes `#input` or `aegis.draft.*`.
- The command goes to the session whose chip opened the popup.
- `full` asks "Give this session full permission?" when it is not the current mode.
- Coarse pointer: rows at least 44 px tall, filter text at least 16 px.
- Words come from the label table, English and Spanish; icons from `glyphs.js`.
- `site/client.css` is regenerated with `make site-css` after a CSS change.

## Review Focus

- The catalog answers after the person closed the popup or changed session: nothing opens. (Task 1)
- Enter held down on `full`: the key's repeats do not answer the question. (Task 1)
- One chip pressed while another's popup is open: the second opens, and the box still gets the focus back at the end. (Task 1)
- A letter pressed in an open effort list: no page shortcut fires. (Task 1)
- A filter with no match, or a partial model name: Enter applies the best match first, and the typed name only when it is the marked row. (Task 1)

---

### Task 1: The chip popup

**Files:**
- Create: `src/aegis/client/js/chippop.js`
- Modify: `src/aegis/client/js/app.js`, `js/commands.js`, `js/parts/commands.js`, `js/labels/en.js`, `js/labels/es.js`, `css/client.css`, `site/client.css`
- Test: `tests/test_chip_popup_browser.py`

**Interfaces:**
- Consumes: `complete(line, catalog, meta, t)`, `ask`, `cancelAsk`, `CommandsPart.load()`.
- Produces: `class ChipPop({host, input, t, touch, load, meta, run, opening})` with `toggle(chip, cmd)`, `close({back = false} = {}) -> boolean` and `isOpen`. `run(line, session)` sends. `CommandsPart` takes `opened()`, called when its menu shows.

- [ ] **Step 1: Write the failing tests**, one per line, at 1280 px and, where marked T, at 390 px with touch:
  - `test_a_chip_never_touches_the_draft` (T; three chips by three drafts: `keep me`, `/btw a question`, `//literal`): box and stored draft equal after open, after Esc or a press outside, and after applying; the chip's text changes only after applying.
  - `test_send_with_a_popup_open_sends_only_the_draft` (T).
  - `test_full_asks_and_cancel_keeps_the_mode` and `test_changing_session_drops_the_full_question`: both sessions keep their mode.
  - `test_enter_held_on_full_does_not_answer_the_question`.
  - `test_closing_by_esc_outside_and_second_press`; on a working session, one later Esc only arms the interrupt.
  - `test_the_caret_returns_to_the_box`: caret in the middle, text typed right after lands there, also after the question and after pressing a second chip.
  - `test_the_box_gets_no_focus_it_did_not_have`.
  - `test_enter_applies_the_row_and_sends_nothing`; `test_letters_in_the_list_fire_no_shortcut`.
  - `test_the_model_filter_matches_and_offers_the_typed_name`.
  - `test_a_chip_closes_the_command_menu`: `/mo` stays in the box.
  - `test_late_values_open_nothing`.
- [ ] **Step 2: Run them**: `uv run pytest tests/test_chip_popup_browser.py -q -n 4`. Expected: failures on the missing `.chip-pop`.
- [ ] **Step 3: Implement** `chippop.js` and its wiring. `mousedown` on a chip or a row is prevented, so the box keeps the focus until the popup takes it (mouse only). `full` chosen by key waits for that key's `keyup` before asking. `escape()` and `follow()` in `app.js` call `close()`.
- [ ] **Step 4: Run them again** with `tests/test_commands.py`, `tests/test_client_rules.py` and the existing chip and menu tests of `tests/test_browser.py`, whose chip expectations move to the popup. Expected: pass.
- [ ] **Step 5: Commit** `feat(client): a popup for the model, effort and permission chips (#13)`.

### Task 2: The filter line by touch, and the workflow action

**Files:**
- Modify: `src/aegis/client/js/commands.js`, `js/parts/commands.js`, `js/app.js`, `js/labels/en.js`, `js/labels/es.js`, `css/client.css`, `site/client.css`
- Test: `tests/test_chip_popup_browser.py`, `tests/test_workflows_browser.py`

**Interfaces:**
- Consumes: Task 1's `opened()`.
- Produces: `CommandMenu.dismiss()`, which closes and gives the focus back; `CommandMenu.enter() -> boolean`, true when it completed the line instead of finishing it. Nodes `#cmd-run` and `#cmd-cancel`.

- [ ] **Step 1: Write the failing tests**:
  - `test_run_a_saved_workflow_keeps_the_draft`: filter line reads `/workflow `, box and stored draft unchanged; with an empty box, the box reads `/workflow ` as today.
  - `test_run_completes_then_sends_by_touch` (T): `/effort lo`, Run gives `/effort low `, Run again applies.
  - `test_cancel_and_a_press_outside_close_the_filter_line` (T).
  - `test_the_filter_line_gives_the_focus_back`: after Esc and after running, text typed lands whole.
- [ ] **Step 2: Run them.** Expected: fail.
- [ ] **Step 3: Implement.** Run and Enter both go through `enter()`.
- [ ] **Step 4: Run them** with the menu tests. Expected: pass.
- [ ] **Step 5: Commit** `fix(client): confirm and cancel the command filter line by touch (#13)`.

### Task 3: Help, note and proof

**Files:**
- Modify: `src/aegis/help/sessions.md`, `src/aegis/help/commands.md`, `src/aegis/help/phone.md`, `DESIGN.md` if it describes the chips
- Create: `changelog.d/13-chip-popup.changed.md`

- [ ] **Step 1:** Say in the help what a chip opens, that `full` asks, and what Run and Cancel do.
- [ ] **Step 2:** `make lint-docs` and `make changelog-check`. Expected: 0 errors.
- [ ] **Step 3:** Commit, shoot both widths, ask for one code review, open the PR.
