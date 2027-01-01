// Markdown answers with nowhere to go (#1312): the page closed, or its session
// was archived or is gone. Their text, and the panel that offers Copy, Send as
// message and Discard. Nothing here drops them unasked.

import { discardUnsent, PARKED, sendByHand } from "./markdown-queue.js";
import { offline } from "./net.js";

const FILES = ["md", "css", "js"];

// A fence that no line of `text` can close.
function fence(name, text) {
  const ticks = "`".repeat(Math.max(3, ...(text.match(/`+/g) ?? []).map((run) => run.length + 1)));
  return `${ticks}${name}\n${text}\n${ticks}`;
}

// What a queue's row holds, as a message: the answers, the sources that differ
// from the ones the server confirmed, and what could not come along.
export function answersText({ title, id, draft }) {
  const parts = [`Unsent answers from "${title || "A page"}" (${id}, revision ${draft.revision}):`];
  const response = draft.state?.response ?? draft.state;
  if (response != null) parts.push(fence("json", JSON.stringify(response, null, 2)));
  for (const name of FILES) {
    const text = draft.files?.[name];
    if (text !== undefined && text !== draft.confirmed?.files?.[name]) parts.push(fence(name, text));
  }
  if (draft.pending.some((item) => item.attachments?.length))
    parts.push("An attached file was not included.");
  return parts.join("\n\n");
}

function element(tag, className, text = "") {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = text;
  return node;
}

// `why` is one of PARKED's names; `call(key, op, params)` reaches the row's
// session; `done(how)` hears "sent", "arrived" (the queued Send had got there)
// or "discarded". A session that is gone has no one to send to.
export function unsentPanel(row, { why, call, done }) {
  const panel = element("div", "unsent");
  const text = answersText(row);
  const acts = element("div", "unsent-acts");
  const failure = element("div", "unsent-error");
  failure.setAttribute("role", "alert");
  function button(label, run, className = "btn") {
    const b = element("button", className, label);
    b.onclick = async () => {
      failure.textContent = "";
      try {
        await run(b);
      } catch (error) {
        failure.textContent = error.message;
      }
    };
    acts.append(b);
  }
  button("Copy", () => {
    if (!navigator.clipboard) throw new Error("This browser cannot copy here. Select the text above.");
    return navigator.clipboard.writeText(text);
  });
  if (why !== "missing")
    button("Send as message", async (b) => {
      if (offline()) return;
      b.disabled = true;
      try {
        let how = "sent";
        await sendByHand(row, async (taken, landed) => {
          // canvas: the server finds the nonce in the transcript, so a press
          // after its restart is not delivered twice.
          const message = { text: answersText(taken), nonce: taken.message_nonce, canvas: true };
          const send = () => call(row.key, "session.send", message);
          try {
            await send();
          } catch (error) {
            if (error.code !== "archived") throw error;
            if (await landed()) return void (how = "arrived");
            await call(row.key, "session.reopen").catch((e) => {
              if (e.code !== "not_archived") throw e; // someone else reopened it
            });
            await send();
          }
        });
        done(how);
      } finally {
        b.disabled = false;
      }
    }, "btn primary needs-net");
  button("Discard", async () => {
    await discardUnsent(row.qid);
    done("discarded");
  });
  panel.append(element("div", "unsent-why", PARKED[why]), element("pre", "", text), acts, failure);
  return panel;
}
