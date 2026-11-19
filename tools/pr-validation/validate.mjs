#!/usr/bin/env node
// Validate bulleted PR Markdown and rendered architecture evidence.
import { readFileSync } from "node:fs";
import { lexer } from "marked";

const REQUIRED = [
  "what",
  "why",
  "how",
  "a/b results",
  "architecture before",
  "architecture after",
  "screenshot evidence",
];
const MOTION =
  /\blayout[\s-]+(?:shift|jump|jank)s?\b|\b(?:flicker(?:ing)?|jitter(?:ing)?|jank|scroll(?:ing)?|scroll[\s-]+anchoring|animations?|animated|transitions?|timing|race[\s-]+conditions?|loading[\s-]+(?:indicators?|spinners?|states?)|responsive[\s-]+reflow|resiz(?:e|es|ed|ing))\b/i;

function fail(message) {
  throw new Error(message);
}

function collectImages(tokens, section) {
  for (const token of tokens || []) {
    if (token.type === "image") section.images.push(token.href);
    if (token.type === "html") section.html.push(token.text);
    if (token.tokens) collectImages(token.tokens, section);
  }
}

function usableImage(source) {
  try {
    const url = new URL(source);
    return (
      url.protocol === "https:" &&
      url.hostname &&
      !["localhost", "127.0.0.1", "[::1]", "example.com", "example.org", "example.net"].includes(
        url.hostname,
      ) &&
      !/\.(?:localhost|example|invalid|test)$/.test(url.hostname) &&
      url.pathname !== "/" &&
      !/placeholder|replace[-_]?me|your[-_](?:image|screenshot)/i.test(source)
    );
  } catch {
    return false;
  }
}

function diagramContentOnly(token) {
  if (token.type === "image") return usableImage(token.href);
  if (token.type === "html") return /^(?:\s*<img\b[^>]*>\s*)+$/i.test(token.text);
  if (["space", "br"].includes(token.type)) return true;
  if (["paragraph", "text", "link"].includes(token.type)) {
    if (token.tokens?.length) return token.tokens.every(diagramContentOnly);
    return !token.text?.trim();
  }
  return false;
}

// Tokens a list item may hold besides lists and paragraphs: blank space or a single bare <img>.
function allowedStandalone(token) {
  return (
    token.type === "space" || (token.type === "html" && /^\s*<img\b[^>]*>\s*$/i.test(token.text))
  );
}

function recordParagraph(token, section, counter) {
  section.prose.push(token.text);
  counter.paragraphs++;
  if (counter.paragraphs > 1) fail("Use short bullets without multiple paragraphs in a list item.");
}

function checkDiagramOnly(token, section) {
  if (section.diagramOnly && token.type !== "list" && !diagramContentOnly(token)) {
    fail(
      "Architecture sections must contain rendered diagram images only; move explanations to What, Why, or How.",
    );
  }
}

function routeItemToken(token, section, counter) {
  if (token.type === "list") return listDiagrams(token, section);
  if (token.type === "code")
    fail(
      "Embed rendered architecture diagrams only; keep D2/C4 source in local files, not PR bodies.",
    );
  if (token.type === "paragraph" || token.type === "text")
    return recordParagraph(token, section, counter);
  if (!allowedStandalone(token))
    fail("Keep PR content in bullets with embedded images; remove standalone prose.");
}

function checkItemToken(token, section, counter) {
  checkDiagramOnly(token, section);
  routeItemToken(token, section, counter);
  collectImages([token], section);
}

function listDiagrams(list, section) {
  if (list.ordered) fail("Use unordered bullets, not numbered lists.");
  for (const item of list.items) {
    if (!item.text.trim()) fail("Fill every bullet with meaningful content.");
    const counter = { paragraphs: 0 };
    for (const token of item.tokens) checkItemToken(token, section, counter);
  }
}

function newSection(name) {
  return {
    lists: 0,
    images: [],
    html: [],
    prose: [],
    diagramOnly: ["architecture before", "architecture after"].includes(name),
  };
}

function parseSections(body) {
  const sections = new Map();
  let current;
  for (const token of lexer(body)) {
    if (token.type === "space") continue;
    if (token.type === "heading") {
      const name = token.text.trim().toLowerCase();
      if (sections.has(name)) fail(`Duplicate PR section: ${token.text}.`);
      current = newSection(name);
      sections.set(name, current);
    } else if (token.type === "list" && current) {
      current.lists++;
      listDiagrams(token, current);
    } else
      fail(
        "Use headings and unordered bullets only. Embed rendered diagrams; remove source fences and standalone prose.",
      );
  }
  return sections;
}

function checkRequired(sections) {
  for (const name of REQUIRED) {
    if (!sections.get(name)?.lists) fail(`Missing bulleted PR section: ${name}.`);
  }
}

function observedPayload(value) {
  if (
    !value?.trim() ||
    /[\r\n\x00-\x1f\x7f]/.test(value) ||
    /\b(?:TODO|TBD|N\/A|not measured|replace[-_ ]?me)\b/i.test(value)
  ) {
    fail("A/B results require nonempty observed values, not placeholders.");
  }
  if (/!\[|<img\b/i.test(value)) fail("A/B result metadata cannot contain image embeds.");
  return value.trim();
}

function comparisonRecord(text, records) {
  const match =
    /^(Method|Scenario|Protocol|Baseline|Candidate|Result|Quality|Source|Limitations): (.+)$/.exec(
      text,
    );
  if (!match) fail("A/B results require labeled metadata bullets and complete Result bullets.");
  const [, label, payload] = match;
  observedPayload(payload);
  if (!records.has(label)) records.set(label, []);
  records.get(label).push(payload);
  if (label === "Result") {
    const result = /^(.+); Before: (.+); After: (.+)$/.exec(payload);
    if (!result) fail("Use Result: <metric>; Before: <observation>; After: <observation>.");
    result.slice(1).forEach(observedPayload);
  }
}

function checkComparison(section) {
  if (section.images.length || section.html.length)
    fail("A/B results require observed metadata, not images or HTML.");
  const records = new Map();
  section.prose.forEach((text) => {
    comparisonRecord(text, records);
  });
  for (const label of [
    "Method",
    "Scenario",
    "Protocol",
    "Baseline",
    "Candidate",
    "Quality",
    "Limitations",
  ]) {
    if (records.get(label)?.length !== 1) fail(`A/B results require exactly one ${label} bullet.`);
  }
  for (const label of ["Result", "Source"]) {
    if (!records.get(label)?.length) fail(`A/B results require at least one ${label} bullet.`);
  }
  if (!["paired before/after", "randomized A/B"].includes(records.get("Method")[0]))
    fail("Method must be paired before/after or randomized A/B.");
  if (records.get("Baseline")[0].toLowerCase() === records.get("Candidate")[0].toLowerCase()) {
    fail("Baseline and candidate must identify different revisions or states.");
  }
}

function readEvidenceType(sections) {
  const evidence = sections.get("screenshot evidence");
  const modes = evidence.prose.flatMap((text) =>
    [...text.matchAll(/^Evidence type:\s*(\S+)\s*$/gm)].map((match) => match[1]),
  );
  if (modes.length !== 1 || !["static", "motion"].includes(modes[0]))
    fail("Include exactly one bullet: Evidence type: static or Evidence type: motion.");
  const evidenceType = modes[0];
  const behavior = ["what", "why", "how"].flatMap((name) => sections.get(name).prose).join("\n");
  if (evidenceType === "static" && MOTION.test(behavior))
    fail(
      "This PR describes behavior over time. Set Evidence type: motion and embed an animated GIF; a static screenshot is insufficient.",
    );
  return evidenceType;
}

// Parse real HTML image elements rather than accepting image-shaped code examples.
function resolveSectionImages(section, name, dom) {
  if (section.html.length) {
    const html = dom.window.document.createElement("template");
    html.innerHTML = section.html.join("\n");
    section.images.push(
      ...[...html.content.querySelectorAll("img")].map((image) => image.getAttribute("src")),
    );
  }
  section.images = section.images.filter(usableImage);
  if (!section.images.length)
    fail(
      `Embed a real HTTPS image in ${name}; inline code and links alone do not render as images.`,
    );
}

function collectDiagrams(sections, imageSections, dom) {
  const diagrams = [];
  for (const name of imageSections) {
    const section = sections.get(name);
    resolveSectionImages(section, name, dom);
    if (name !== "screenshot evidence") diagrams.push({ stage: name, images: section.images });
  }
  return diagrams;
}

async function validate(body) {
  const sections = parseSections(body);
  checkRequired(sections);
  checkComparison(sections.get("a/b results"));
  const evidenceType = readEvidenceType(sections);
  const imageSections = ["screenshot evidence", "architecture before", "architecture after"];
  const hasHtml = imageSections.some((name) => sections.get(name).html.length);
  const dom = hasHtml ? new (await import("jsdom")).JSDOM("") : null;
  try {
    const diagrams = collectDiagrams(sections, imageSections, dom);
    return { evidenceType, images: sections.get("screenshot evidence").images, diagrams };
  } finally {
    dom?.window.close();
  }
}

try {
  const body = readFileSync(process.argv[2] || 0, "utf8");
  console.log(JSON.stringify(await validate(body)));
} catch (error) {
  console.error(String(error.message || error));
  process.exitCode = 2;
}
