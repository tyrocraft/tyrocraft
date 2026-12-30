"use strict";
// Workflow Studio: help (#/help[/<page>][?section=]). Shows the user guide, the Markdown pages
// in guide/, which GitHub shows too. Uses el and show from app.js (loaded after this file,
// called later); the parser has no DOM and is tested with Node (module.exports).

// The guide's pages, in reading order: file name without .md, title (its # heading)
const HELP_PAGES = [
  ["getting-started", "Getting Started with the Studio"],
  ["answer-requests", "Answer Requests"],
  ["run-workflows", "Run a Workflow"],
  ["create-workflows", "Create a Workflow"],
  ["failed-runs", "When a Run Fails"],
  ["track-quality", "Track Quality"],
  ["roles-and-groups", "Roles, Tokens and Groups"],
];

// The help for the page at a location hash (without #): "page" or "page#section"
const HELP_FOR = [
  [/^\/members/, "roles-and-groups#add-people-to-your-group"],
  [/^\/users/, "roles-and-groups#users-and-groups"],
  [/^\/(inbox|escalations)/, "answer-requests"],
  [/^\/create\/bpmn/, "create-workflows#import-a-bpmn-process"],
  [/^\/create/, "create-workflows"],
  [/^\/analytics/, "track-quality"],
  [/^\/learning/, "track-quality#see-whether-learning-works"],
  [/^\/schedules/, "run-workflows#run-on-a-schedule"],
  [/^\/workflows/, "run-workflows#start-a-run"],
  [/^\/runs\//, "run-workflows#read-the-result"],
  [/^\/(\?|$)/, "run-workflows#follow-a-run"],
  [/^\/settings\/project/, "getting-started#set-up-a-model"],
  [/^\/settings/, "getting-started#set-your-name"],
];

// The address of a guide page: "run-workflows#start-a-run" -> "#/help/run-workflows?section=start-a-run"
function helpHref(target) {
  const [page, section] = target.split("#");
  return `#/help/${page}${section ? `?section=${section}` : ""}`;
}

// Where Help leads from a page; data: what the page shows (a run that didn't succeed has its own help)
function helpFor(hash, data = null) {
  if (/^\/runs\//.test(hash) && ["failed", "cancelled", "abandoned"].includes(data?.status)) return helpHref("failed-runs");
  return helpHref(HELP_FOR.find(([pattern]) => pattern.test(hash))?.[1] ?? "getting-started");
}

// GitHub's anchor for a heading
function headingId(text) {
  return text.trim().toLowerCase().replace(/[^\p{L}\p{N}_\- ]/gu, "").replaceAll(" ", "-");
}

// Markdown text within a line: strings and { type: code | image | link | strong | em, … }
function parseInline(text) {
  const pattern = /`([^`]+)`|!\[([^\]]*)\]\(([^)]+)\)|\[([^\]]+)\]\(([^)]+)\)|\*\*(.+?)\*\*|\*(?=\S)(.+?)(?<=\S)\*/g;
  const parts = [];
  let end = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > end) parts.push(text.slice(end, match.index));
    const [all, code, alt, src, label, href, strong, em] = match;
    if (code !== undefined) parts.push({ type: "code", text: code });
    else if (src !== undefined) parts.push({ type: "image", alt, src });
    else if (href !== undefined) parts.push({ type: "link", href, children: parseInline(label) });
    else if (strong !== undefined) parts.push({ type: "strong", children: parseInline(strong) });
    else parts.push({ type: "em", children: parseInline(em) });
    end = match.index + all.length;
  }
  if (end < text.length) parts.push(text.slice(end));
  return parts;
}

// The guide's Markdown as blocks: headings, paragraphs, flat lists and tables, one line each
// (what the guide uses); comments (the screenshots' places), a line each, are left out
function parseGuide(text) {
  const blocks = [];
  const add = (type, item) => { // a line of a list or table joins the one above it
    const last = blocks[blocks.length - 1];
    if (last?.type === type && !last.closed) last.items.push(item);
    else blocks.push({ type, items: [item] });
  };
  for (const line of text.split("\n")) {
    let match;
    if (!line.trim() || (line.startsWith("<!--") && line.endsWith("-->"))) {
      if (blocks.length) blocks[blocks.length - 1].closed = true;
    } else if ((match = /^(#{1,6}) (.+)$/.exec(line))) {
      blocks.push({ type: "heading", level: match[1].length, id: headingId(match[2]), children: parseInline(match[2]) });
    } else if ((match = /^- (.+)$/.exec(line))) add("ul", parseInline(match[1]));
    else if ((match = /^\d+\. (.+)$/.exec(line))) add("ol", parseInline(match[1]));
    else if (/^\|[-| :]+\|$/.test(line)) continue; // the line below a table's head
    else if ((match = /^\| ?(.*?) ?\|$/.exec(line))) add("table", match[1].split(" | ").map(parseInline));
    else blocks.push({ type: "p", children: parseInline(line) });
  }
  return blocks;
}

function guideInline(parts) {
  return parts.map((part) => {
    if (typeof part === "string") return part;
    if (part.type === "code") return el("code", {}, part.text);
    if (part.type === "image") return el("img", { src: `guide/${part.src}`, alt: part.alt });
    const children = guideInline(part.children);
    if (part.type !== "link") return el(part.type, {}, children);
    // Pages outside the guide (for developers) don't come with the Studio: their name only
    const target = /^([\w-]+)\.md(#.+)?$/.exec(part.href);
    return target ? el("a", { href: helpHref(target[1] + (target[2] ?? "")) }, children) : children;
  });
}

function guideBlock(block) {
  if (block.type === "heading") return el(block.level === 1 ? "h1" : `h${block.level + 1}`, { id: block.id }, guideInline(block.children));
  if (block.type === "p") return el("p", {}, guideInline(block.children));
  if (block.type !== "table") return el(block.type, {}, block.items.map((item) => el("li", {}, guideInline(item))));
  const [head, ...rows] = block.items;
  return el("div", { class: "table-scroll" }, el("table", {},
    el("thead", {}, el("tr", {}, head.map((cell) => el("th", {}, guideInline(cell))))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map((cell) => el("td", {}, guideInline(cell))))))));
}

// GET guide/<page>.md
async function fetchGuide(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("There is no such help page.");
  return response.text();
}

function renderHelp(text, page, section) {
  show(el("div", { class: "help-layout" },
    el("nav", { class: "help-nav", "aria-label": "Help pages" }, HELP_PAGES.map(([name, title]) =>
      el("a", { href: helpHref(name), ...(name === page ? { class: "active", "aria-current": "page" } : {}) }, title))),
    el("article", { class: "help-page" }, parseGuide(text).map(guideBlock))));
  if (section) document.getElementById(section)?.scrollIntoView();
}

if (typeof module !== "undefined" && module.exports) module.exports = { HELP_PAGES, HELP_FOR, helpFor, helpHref, parseGuide };
