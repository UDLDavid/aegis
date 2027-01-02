// Serialized into the parser-first script in the opaque document. The
// capability is generated here and never stored in the markup.
export function bootstrap(initial) {
  const post = parent.postMessage.bind(parent);
  const capability = crypto.randomUUID();
  const encode = JSON.stringify;
  const decode = JSON.parse;
  const subscribers = [];
  let latest = initial.state;
  const publish = (action) => post({capability, action, value:latest}, "*");
  // Bind these before author JS can change the prototypes.
  const read = name => Function.prototype.call.bind(
    Object.getOwnPropertyDescriptor(KeyboardEvent.prototype, name).get);
  const alt = read("altKey"), key = read("key"), repeat = read("repeat");
  const prevent = Function.prototype.call.bind(Event.prototype.preventDefault);
  const stop = Function.prototype.call.bind(Event.prototype.stopImmediatePropagation);
  window.addEventListener("keydown", event => {
    if (!event.isTrusted || !alt(event) || key(event) !== "Enter") return;
    prevent(event);
    stop(event);
    if (!repeat(event)) publish("shortcut");
  }, true);
  window.addEventListener("message", event => {
    if (event.source === parent && event.data?.action === "capture")
      post({action:"captured", capability, request:event.data.request, value:latest}, "*");
  });
  publish("ready");
  // Clips: each video, audio or img with data-asset asks the host for its file
  // when it comes near the screen, and gets a Blob. data-asset-state says how
  // it stands: waiting, ready or missing. A script that gives an element another
  // name empties it until that file comes, and one that comes late for the old
  // name passes it by. The style goes before the page's own.
  const placeholder = document.createElement("style");
  placeholder.textContent = "[data-asset-state=waiting],[data-asset-state=missing]{outline:1px dashed;min-height:48px}";
  document.head.append(placeholder);
  const media = "video[data-asset],audio[data-asset],img[data-asset]";
  const addresses = new Map(); // name -> blob: address
  const asking = new Map(); // name -> elements waiting for it
  const seen = new WeakMap(); // element -> the name it asked for
  const show = (element, address) => {
    element.src = address;
    element.setAttribute("data-asset-state", "ready");
  };
  const near = new IntersectionObserver(entries => {
    for (const {isIntersecting, target} of entries) {
      if (!isIntersecting) continue;
      near.unobserve(target);
      const name = target.getAttribute("data-asset");
      if (addresses.has(name)) show(target, addresses.get(name));
      else if (asking.has(name)) asking.get(name).push(target);
      else {
        asking.set(name, [target]);
        post({capability, action:"asset", name}, "*");
      }
    }
  // The root is named: with the implicit one a sandboxed frame gets no margin.
  }, {root:document, rootMargin:"200% 0px"});
  const watch = element => {
    const name = element.getAttribute("data-asset");
    if (seen.get(element) === name) return;
    if (seen.has(element)) {
      element.removeAttribute("src");
      element.load?.(); // a video goes on playing without this
      near.unobserve(element); // observed again, it says whether it is near
    }
    seen.set(element, name);
    element.setAttribute("data-asset-state", "waiting");
    near.observe(element);
  };
  new MutationObserver(changes => {
    for (const {target, addedNodes, type} of changes) {
      if (type === "attributes") {
        if (target.matches(media)) watch(target);
        continue;
      }
      for (const node of addedNodes) {
        if (node.nodeType !== 1) continue;
        if (node.matches(media)) watch(node);
        node.querySelectorAll(media).forEach(watch);
      }
    }
  }).observe(document, {childList:true, subtree:true, attributes:true, attributeFilter:["data-asset"]});
  window.addEventListener("error", ({target}) => {
    const name = target?.getAttribute?.("data-asset");
    if (name && addresses.get(name) === target.src) post({capability, action:"asset-error", name}, "*");
  }, true);
  window.addEventListener("message", event => {
    if (event.source !== parent || event.data?.action !== "asset") return;
    const {name, blob} = event.data;
    const waiting = (asking.get(name) ?? []).filter(element => element.getAttribute("data-asset") === name);
    if (!blob) {
      for (const element of waiting) element.setAttribute("data-asset-state", "missing");
      return;
    }
    asking.delete(name);
    if (!addresses.has(name)) addresses.set(name, URL.createObjectURL(blob));
    for (const element of waiting) show(element, addresses.get(name));
  });
  window.aegis = Object.freeze({
    ready(fn) { fn({state:structuredClone(latest), theme:initial.theme}); },
    state(value) {
      latest = decode(encode(value));
      publish("state");
    },
    onState(fn) { subscribers.push(fn); },
  });
  window.addEventListener("message", event => {
    if (event.source !== parent || event.data?.action !== "saved") return;
    for (const fn of subscribers) fn(event.data.value);
  });
}
