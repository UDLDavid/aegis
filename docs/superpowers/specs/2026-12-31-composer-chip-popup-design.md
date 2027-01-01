# A popup for the composer's model, effort and permission chips (#13)

Status: implemented.

## Intent

Changing the model, effort or permission while writing a message must never
touch the message, and must take one tap on a phone. Today the chips write a
slash command into the message box, or into a filter line that a phone cannot
confirm: Send there sends the draft and leaves the setting as it was (#12 has
the measurements).

## Approaches

**A. Each chip opens its own popup (chosen).** A list over the chip; a tap on a
value applies it. The box is never written, so there is no draft to protect and
Send keeps one meaning. It costs a new small component, and the model list needs
a filter.

**B. Always use the command menu's filter line.** The chips and the workflow
action would open it even over a `/` draft. It is the smallest change, but it
keeps the two-step choice, and a phone would still need added ways to confirm
and to cancel.

**C. Save the draft, lend the box to the command, restore the draft after.** No
new component, but the draft must survive a tab change, a reload, a refused
command and a lost connection while it is out of the box. Each is a new way to
lose it.

The person picked A for all three chips, with a confirmation only for `full`.

## Behaviour

**Opening.** A click or tap on a chip opens a list just above it, whatever the
box holds. One popup is open at a time, and a popup and the command menu are
never open together: opening either closes the other and leaves the box as it is.
The popup opens at once and says it is loading until its values arrive. Closing
it meanwhile is a cancel like any other, and values that arrive after that, or
for another session, are dropped. If they cannot be read, it closes with today's
error message.

The popup sits above the message box, in line with its chip, so the draft and Send
stay in sight and in reach.

| chip | rows | extra |
|---|---|---|
| model | the models `/model` completes, with the same notes | a filter line on top |
| effort | the levels the session's current model takes, as `/effort` completes them | |
| permission | `read`, `write`, `full`, `auto`, in the order `/permission` completes them | `full` asks first |

The row of the current value is marked. A model typed in the filter that no row
names gets a row of its own, for a full model id the list does not show. The
server judges it as it judges `/model <name>` today: a model it does not know is
refused with the same error message, and the session keeps its model. For a model
that takes no effort level, the effort popup has no rows and says so.

**Applying.** A tap, a click or Enter on a row closes the popup and runs the
same command as today (`/effort low`) through the path the filter line uses, so
the transcript, the errors and the refresh of the efforts after a model change
stay as they are. The command always goes to the session whose chip opened the
popup, never to the one in view when it is sent. Choosing the current value only
closes the popup.

**Confirming `full`.** Choosing `full` from any other mode asks in the aegis
dialog, "Give this session full permission?", before anything is sent. Cancel
leaves the permission as it was, and so does a change of view while the question
is open. The press that chose `full` never answers the question. Typing
`/permission full` does not ask, as today.

**Cancelling.** Esc, a press outside, a second press on the chip, or a change of
view closes the popup and sends nothing. That Esc does not count towards
interrupting a working session.

**Focus.** If the box had the focus when the chip was pressed, it has it again
after a choice, Esc or a second press on the chip, with the caret where it was.
After `full` that is once the question is answered, OK or Cancel, and within the
press that answers it, so that a phone can raise its keyboard again. A press
outside leaves the focus where that press puts it, and a change of view leaves it
to the new view.

On a touch screen the popup never raises the keyboard by itself, and opening it
does not dismiss one that is up: the box keeps the focus and its keys. The model
filter raises the keyboard when tapped, and the `full` question may lower it
while it is open. With a mouse, every popup takes the focus at once, the model's
in its filter and the others in their list, so no key reaches the box: the arrows
move, Home and End jump, Enter applies.

**Sizes.** The popup stays inside the window and scrolls when its list is longer
than the room above the chip. On a coarse pointer a row is at least 44 px tall,
and the text of the model filter and of the command menu's filter line is at
least 16 px, so that iOS does not zoom the page.

**Web sessions.** The permission chip works as on any session. The model chip
does nothing and the effort chip is hidden, as today.

**Run a saved workflow.** The palette action opens the command menu's filter
line when the box holds a draft, and the box itself when it is empty. The filter
line, which Alt+/ shares, gains two buttons, Run and Cancel, so a phone can
confirm and close it. Run does exactly what Enter does there: while the marked
row would still change the line it completes the line with it, and once the line
is whole it sends it. So a partial id is never sent while a row matches it, and a
tap on a row, then Run, runs that workflow. When the filter line closes, the
focus follows the rule above: back to the box only if the box had it before, and
never after a press outside or a change of view.

## Not in this change

- Slash commands typed by hand in the box work as they do now.
- The chips of the new tab, which already keep the draft.
- The chips of an embedded chat (`parts/composer.js`), which have no click
  handler today.
- Why Enter does nothing in the filter line on one real phone. Run makes it
  unnecessary.

## Left to the builder

The component's module and class names, and whether it shares row drawing with
`pick.js` or `commands.js`. It must take its values from `commands.js`, so that
the chip and the typed command never offer different ones, and its words from
the label table.

## Checks

Browser tests, at 1280 px with a mouse and at 390 px with touch, that fail on
`main` before the change:

1. Each chip over a plain draft, a `/btw` draft and a `//` draft: the draft is
   unchanged after opening, after cancelling and after applying, and the setting
   changed only after applying.
2. On touch, one tap on a row applies, and Send with a popup open sends only the
   draft.
3. `full` asks; Cancel and a change of view keep the old permission of both
   sessions, and OK applies it.
4. Esc, a press outside and a second press on the chip close the popup, and Esc
   does not arm the interrupt.
5. The focus and the caret return to the box, also after the `full` question:
   text typed right after lands whole. If the box did not have the focus, or the
   view changed, it does not get it.
6. The workflow action over a draft keeps it; Run and Cancel work by touch, and
   Run on a partial id completes it before it sends.
7. With a mouse, Enter in an open effort popup applies the row and does not send
   the draft.
8. Opening a chip over `/mo` with the command menu open closes the menu and
   leaves `/mo` in the box.

The change also updates the help pages that describe the chips, adds a changelog
fragment, and ends its PR with screenshots at both widths.
