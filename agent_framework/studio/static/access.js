// What keeps the Studio usable by keyboard and screen reader while pages redraw themselves: the
// focus stays where it was, a new page is announced by its title, a change by one short message.
"use strict";

const FOCUSABLE = "a[href], button, input, select, textarea, summary, [tabindex]";

// What an element is, whatever drawing of the page it is in: its row, then its own name
function focusKey(element) {
  const named = (e) => {
    const text = [...e.childNodes].find((n) => n.nodeType === Node.TEXT_NODE && n.textContent.trim())?.textContent.trim();
    return e.id || e.dataset.focus || e.dataset.id || e.getAttribute("name") || e.getAttribute("href")
      || e.getAttribute("aria-label") || e.getAttribute("placeholder") || text || e.className;
  };
  const row = element.closest("tr");
  return [rowKey(row), element.localName, element === row ? "row" : named(element)].join("|");
}

// Which record a table's row shows
function rowKey(row) {
  return row ? row.dataset.id ?? row.dataset.nodeRun ?? row.querySelector("a[href]")?.getAttribute("href") ?? row.cells[0]?.textContent : "";
}

// Call it before a redraw of root, and what it returns after it: the focus goes back to the same
// row or control, else to its row, the row now in its place or the page's title. A text keeps what was typed
function keepFocus(root) {
  const focused = document.activeElement;
  if (!focused || !root.contains(focused) || focused === root) return () => {};
  const all = (within) => [...within.querySelectorAll(FOCUSABLE)];
  const key = focusKey(focused);
  const nth = all(root).filter((e) => focusKey(e) === key).indexOf(focused);
  const row = focused.closest("tbody tr");
  const rowName = rowKey(row);
  const rowIndex = row ? [...row.parentElement.rows].indexOf(row) : -1;
  const tables = row ? [...root.querySelectorAll("table")].indexOf(row.closest("table")) : -1;
  const typed = focused.matches("input[type=search], input[type=text], input:not([type]), textarea")
    ? { value: focused.value, start: focused.selectionStart, end: focused.selectionEnd } : null;
  return () => {
    if (document.activeElement !== document.body) return; // the page chose a place itself
    const same = all(root).filter((e) => focusKey(e) === key);
    let next = same[nth] ?? same[0];
    if (next && typed) {
      if (next.type === "search") next.value = typed.value; // forms keep their own text
      next.focus({ preventScroll: true });
      if (next.value === typed.value) next.setSelectionRange(typed.start, typed.end);
      return;
    }
    if (!next && row) {
      const rows = root.querySelectorAll("table")[tables]?.tBodies[0]?.rows ?? [];
      const near = [...rows].find((r) => rowKey(r) === rowName) ?? rows[Math.min(rowIndex, rows.length - 1)];
      next = near?.matches("[tabindex]") ? near : near?.querySelector(FOCUSABLE);
    }
    if (next) next.focus({ preventScroll: true });
    if (document.activeElement === document.body) focusTitle(root);
  };
}

function focusTitle(root) {
  const title = root.querySelector("h1");
  if (!title) return;
  title.tabIndex = -1;
  title.focus({ preventScroll: true });
}

// The browser's title: what the page is about, first what changes
function setTitle(...parts) {
  document.title = [...parts.filter(Boolean), "Workflow Studio"].join(" · ");
}

// Says a short message to a screen reader
function announce(message) {
  if (message) document.getElementById("announce").textContent = message;
}

// What is new in a list since it was last drawn, in a few words; name(item) and state(item) of its items
function whatChanged(before, after, key, { one, name, state }) {
  const known = new Map(before.map((item) => [item[key], state(item)]));
  const added = after.filter((item) => !known.has(item[key]));
  const changed = after.filter((item) => known.has(item[key]) && known.get(item[key]) !== state(item));
  if (changed.length === 1 && !added.length) return `${name(changed[0])}: ${state(changed[0])}`;
  return [added.length ? `${added.length} new ${one}${added.length === 1 ? "" : "s"}` : null,
    changed.length ? `${changed.length} ${one}${changed.length === 1 ? "" : "s"} changed` : null].filter(Boolean).join(", ");
}

// A table wider than its place can be scrolled by keyboard, and shows that it goes on
const wideTables = new ResizeObserver((entries) => {
  for (const { target } of entries) {
    const box = target.classList.contains("table-scroll") ? target : target.closest(".table-scroll");
    if (!box) continue;
    const over = box.scrollWidth > box.clientWidth + 1;
    box.classList.toggle("overflows", over);
    if (over) for (const [name, value] of [["tabindex", "0"], ["role", "group"], ["aria-label", "Table, scrolls sideways"]]) box.setAttribute(name, value);
    else for (const name of ["tabindex", "role", "aria-label"]) box.removeAttribute(name);
  }
});
function watchTables(root) {
  for (const table of root.querySelectorAll("table")) {
    if (table.closest(".table-scroll")) continue;
    const box = document.createElement("div");
    box.className = "table-scroll";
    table.replaceWith(box);
    box.append(table);
  }
  for (const box of root.querySelectorAll(".table-scroll")) {
    wideTables.observe(box);
    if (box.firstElementChild) wideTables.observe(box.firstElementChild);
  }
}
