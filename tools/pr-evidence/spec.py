"""Parse a single-file PR spec (pr.md) into the evidence manifest shape, with a line map for error reporting.

The LLM fills four things: title, the What/Why/How summary, an Evidence list (`- path: caption`) and an `ab` JSON file.
Front matter is parsed by a strict line-based reader (no YAML dependency). Every problem is collected and raised
together as SpecError, each item formatted `<file>:<line> <section>: <short problem>` (A/B file content problems read
`<ab file> <field>: <problem>` and sort at the line of the `ab:` key).
"""

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

SECTIONS = ("What", "Why", "How", "Evidence")
FRONT = "front matter"
FRONT_KEYS = (
    "title",
    "ab",
    "base",
    "head",
    "repo",
    "draft",
    "architecture",
    "before",
    "pr",
    "hashes",
)
HASH_KEYS = (
    "title",
    "what",
    "why",
    "how",
    "ab_results",
    "architecture_before",
    "architecture_after",
    "screenshot_evidence",
)
AB_TEXT = ("scenario", "protocol", "baseline", "candidate", "quality", "limitations")
AB_KEYS = ("method", "results", "sources") + AB_TEXT
RESULT_KEYS = ("metric", "before", "after")
METHODS = ("paired-before-after", "randomized-ab")
MAX_EVIDENCE = 3

KEY_LINE = re.compile(r"^([A-Za-z_][\w-]*):[ \t]*(.*)$")
HASH_LINE = re.compile(r"^[ \t]+([A-Za-z_]\w*):[ \t]*(.*)$")
HASH_VALUE = re.compile(r"^[0-9a-f]{16}$")
COMMENT = re.compile(r"[ \t]+#(?:[ \t].*)?$")
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
WAIVER = re.compile(r"^unchanged(?:$|[\s\u2014:]|-\s)(.*)$", re.S)
WAIVER_SEPARATORS = " \t\u2014-:"
WAIVER_HINT = (
    "architecture: unchanged needs a reason, e.g. 'architecture: unchanged \u2014 config-only'"
)
CHORE_SECTIONS = ()


class SpecError(Exception):
    """All problems found in one pr.md, each already formatted as `pr.md:<line> <section>: <problem>`."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


@dataclass
class Spec:
    path: Path
    title: str
    base: str = None
    head: str = None
    repo: str = None
    draft: bool = False
    pr_number: int = None
    hashes: dict = field(default_factory=dict)
    manifest: dict = field(default_factory=dict)
    lines: dict = field(default_factory=dict)
    ab_path: str = None
    architecture: str = None
    before: str = None
    arch_waiver: str = None


@dataclass
class Section:
    name: str
    line: int
    rows: list


def split_rows(text):
    """Split on LF only, keeping each line ending, so a rewrite stays byte-identical."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def read_rows(path):
    return split_rows(Path(path).read_bytes().decode("utf-8"))


def find_closing(rows):
    return next((idx for idx in range(1, len(rows)) if rows[idx].strip() == "---"), None)


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


class AbReader:
    """Validate one ab.json and turn it into the comparison dict; problems go to `fail(text)` as `<file> <field>: <msg>`."""

    def __init__(self, name, data, fail, lines):
        self.name, self.data, self.fail, self.lines = name, data, fail, lines

    def problem(self, where, message):
        self.fail(f"{self.name} {where}: {message}")

    def text(self, key):
        value = self.data.get(key)
        if not nonempty(value):
            self.problem(
                key, "missing or empty" if key not in self.data else "must be a non-empty string"
            )
        self.lines[f"comparison.{key}"] = f"{self.name} {key}"
        return value if isinstance(value, str) else ""

    def method(self):
        value = self.data.get("method")
        if value not in METHODS:
            self.problem("method", "must be paired-before-after or randomized-ab")
        return value if value in METHODS else ""

    def results(self):
        rows = self.data.get("results")
        if not isinstance(rows, list) or not rows:
            self.problem("results", "must be a non-empty list")
            return []
        return [self.result(idx, row) for idx, row in enumerate(rows)]

    def result(self, idx, row):
        if not isinstance(row, dict):
            self.problem(f"results[{idx}]", "must be an object with metric, before, after")
            return {}
        out = {}
        for key in RESULT_KEYS:
            self.lines[f"comparison.results[{idx}].{key}"] = f"{self.name} results[{idx}].{key}"
            if not nonempty(row.get(key)):
                self.problem(f"results[{idx}].{key}", "missing or not a non-empty string")
            out[key] = row.get(key) if isinstance(row.get(key), str) else ""
        for key in sorted(set(row) - set(RESULT_KEYS)):
            self.problem(f"results[{idx}].{key}", "unknown key")
        return out

    def sources(self):
        rows = self.data.get("sources")
        if not isinstance(rows, list) or not rows:
            self.problem("sources", "must be a non-empty list")
            return []
        for idx, row in enumerate(rows):
            self.lines[f"comparison.sources[{idx}]"] = f"{self.name} sources[{idx}]"
            if not nonempty(row):
                self.problem(f"sources[{idx}]", "must be a non-empty string")
        return [row if isinstance(row, str) else "" for row in rows]

    def read(self):
        for key in sorted(set(self.data) - set(AB_KEYS)):
            self.problem(key, "unknown key")
        out = {"method": self.method()}
        out.update({key: self.text(key) for key in AB_TEXT[:4]})
        out["results"] = self.results()
        out["quality"] = self.text("quality")
        out["sources"] = self.sources()
        out["limitations"] = self.text("limitations")
        return out


class Parser:
    def __init__(self, path, chore=False):
        self.chore = chore
        self.path = Path(path)
        self.name = self.path.name
        self.base = self.path.resolve().parent
        self.rows = [row.rstrip("\r\n") for row in read_rows(path)]
        self.problems = []
        self.lines = {}

    def fail(self, line, section, message):
        self.problems.append((line, f"{self.name}:{line} {section}: {message}"))

    # ---- front matter ----

    def front_matter(self):
        if not self.rows or self.rows[0].strip() != "---":
            if self.chore:
                return {}, 0
            self.fail(1, FRONT, "missing opening ---")
            return {}, 0
        end = find_closing(self.rows)
        if end is None:
            self.fail(1, FRONT, "missing closing ---")
            return {}, len(self.rows)
        return self.front_values(end), end + 1

    def front_values(self, end):
        meta, current = {}, None
        for idx in range(1, end):
            text = COMMENT.sub("", self.rows[idx]).rstrip()
            if not text.strip():
                continue
            if text[0] in " \t":
                self.hash_entry(meta, current, text, idx + 1)
            else:
                current = self.key_line(meta, text, idx + 1)
        for key in () if self.chore else ("title", "ab"):
            if key not in meta:
                self.fail(1, FRONT, f"missing {key}")
        return meta

    def key_line(self, meta, text, line):
        match = KEY_LINE.match(text)
        if not match:
            self.fail(line, FRONT, "expected key: value")
            return None
        key, value = match.group(1), match.group(2).strip()
        if key not in FRONT_KEYS:
            self.fail(line, FRONT, f"unknown key {key}")
        elif key in meta:
            self.fail(line, FRONT, f"duplicate key {key}")
        else:
            self.lines[key] = line
            meta[key] = (
                self.map_start(value, line) if key == "hashes" else self.scalar(key, value, line)
            )
            return key
        return None

    def map_start(self, value, line):
        if value:
            self.fail(line, FRONT, "hashes must be an indented map")
        return {}

    def scalar(self, key, value, line):
        if not value:
            self.fail(line, FRONT, f"empty value for {key}")
            return None
        if key == "draft":
            return self.boolean(value, line)
        if key == "pr":
            return self.number(value, line)
        if key == "architecture" and waiver_reason(value) == "":
            self.fail(line, FRONT, WAIVER_HINT)
        if key == "repo" and not REPO.match(value):
            self.fail(line, FRONT, "repo must be owner/name")
        return value

    def boolean(self, value, line):
        if value not in ("true", "false"):
            self.fail(line, FRONT, "draft must be true or false")
        return value == "true"

    def number(self, value, line):
        if not value.isdigit() or int(value) < 1:
            self.fail(line, FRONT, "pr must be a positive integer")
            return None
        return int(value)

    def hash_entry(self, meta, current, text, line):
        match = HASH_LINE.match(text)
        if current != "hashes" or not match:
            self.fail(line, FRONT, "unexpected indented line")
            return
        key, value = match.groups()
        if key not in HASH_KEYS:
            self.fail(line, FRONT, f"unknown hash key {key}")
        elif not HASH_VALUE.match(value):
            self.fail(line, FRONT, f"hash {key} must be 16 hex characters")
        else:
            meta["hashes"][key] = value
            self.lines[f"hashes.{key}"] = line

    # ---- sections ----

    def headings(self, start):
        found, fenced = [], False
        for idx in range(start, len(self.rows)):
            row = self.rows[idx]
            if row.startswith("```"):
                fenced = not fenced
            elif not fenced and row.startswith("## "):
                found.append((row[3:].strip(), idx + 1))
        return found

    def sections(self, start):
        heads = self.headings(start)
        ends = [line - 1 for _, line in heads[1:]] + [len(self.rows)]
        found = {}
        last_rank = -1
        for (name, line), end in zip(heads, ends, strict=False):
            rank = SECTIONS.index(name) if name in SECTIONS else None
            if self.heading_ok(name, line, rank, found, last_rank):
                last_rank = max(last_rank, rank)
                rows = [(num, self.rows[num - 1]) for num in range(line + 1, end + 1)]
                found[name] = Section(name, line, rows)
        self.report_missing(found)
        return found

    def heading_ok(self, name, line, rank, found, last_rank):
        if rank is None:
            self.fail(line, "sections", f"unknown section {name}")
        elif name in found:
            self.fail(line, name, "duplicate section")
        else:
            if rank < last_rank:
                self.fail(line, name, "out of order")
            return True
        return False

    def report_missing(self, found):
        for rank, name in enumerate(SECTIONS):
            if name in found or (self.chore and name not in CHORE_SECTIONS):
                continue
            later = [found[other].line for other in SECTIONS[rank + 1 :] if other in found]
            self.fail(min(later) if later else len(self.rows) + 1, name, "missing section")

    def bullets(self, section):
        out = []
        for line, text in section.rows:
            if not text.strip():
                continue
            if not text.startswith("- ") or not text[2:].strip():
                self.fail(line, section.name, "expected a '- ' bullet with text")
            else:
                out.append((line, text[2:].strip()))
        return out

    def text_list(self, section, key):
        items = self.bullets(section)
        if not items:
            self.fail(section.line, section.name, "no bullets")
        for idx, (line, _) in enumerate(items):
            self.lines[f"{key}[{idx}]"] = line
        return [text for _, text in items]

    # ---- A/B results ----

    def comparison(self, meta):
        name, line = meta.get("ab"), self.lines.get("ab", 1)
        if not name:
            return {}
        path = Path(os.path.normpath(os.path.join(self.base, name)))
        if not path.is_file():
            self.fail(line, "ab", "file not found")
            return {}
        try:
            data = json.loads(path.read_text())
        except ValueError as error:
            self.fail(line, "ab", f"{path.name} is not valid JSON: {error}")
            return {}
        if not isinstance(data, dict):
            self.fail(line, "ab", f"{path.name} must be a JSON object")
            return {}
        return AbReader(
            path.name, data, lambda text: self.problems.append((line, text)), self.lines
        ).read()

    # ---- evidence ----

    def existing_file(self, target, line, section_name):
        resolved = Path(os.path.normpath(os.path.join(self.base, target)))
        if not resolved.is_file():
            self.fail(line, section_name, f"file not found {target}")
        return str(resolved)

    def evidence(self, section):
        rows = self.bullets(section)
        if not 1 <= len(rows) <= MAX_EVIDENCE:
            self.fail(
                section.line,
                section.name,
                f"expected 1-{MAX_EVIDENCE} '- path: caption' lines, found {len(rows)}",
            )
        items = [
            self.evidence_item(section.name, idx, line, text)
            for idx, (line, text) in enumerate(rows[:MAX_EVIDENCE])
        ]
        kind = (
            "motion" if any(item["path"].lower().endswith(".gif") for item in items) else "static"
        )
        if kind == "motion":
            self.require_gifs(section.name, items)
        return {"type": kind, "items": items}

    def require_gifs(self, section_name, items):
        for idx, item in enumerate(items):
            if item["path"] and not item["path"].lower().endswith(".gif"):
                self.fail(
                    self.lines[f"evidence.items[{idx}].path"],
                    section_name,
                    "motion evidence must be all .gif files",
                )

    def evidence_item(self, section_name, idx, line, text):
        target, separator, caption = text.partition(": ")
        prefix = f"evidence.items[{idx}]"
        if not separator or not target.strip() or not caption.strip():
            self.fail(line, section_name, "expected '- path: caption'")
            return {"path": "", "alt": "", "caption": ""}
        for key in ("path", "alt", "caption"):
            self.lines[f"{prefix}.{key}"] = line
        path = self.existing_file(target.strip(), line, section_name)
        return {"path": path, "alt": caption.strip(), "caption": caption.strip()}

    # ---- assembly ----

    def run(self):
        meta, start = self.front_matter()
        found = self.sections(start)
        manifest = self.manifest(meta, found)
        if self.problems:
            raise SpecError(text for _, text in sorted(self.problems, key=lambda item: item[0]))
        waiver = waiver_reason(meta.get("architecture")) or None
        title = meta.get("title") or last_subject(self.path.resolve().parent)
        return Spec(
            self.path,
            title,
            meta.get("base"),
            meta.get("head"),
            meta.get("repo"),
            bool(meta.get("draft")),
            meta.get("pr"),
            meta.get("hashes", {}),
            manifest,
            self.lines,
            meta.get("ab"),
            None if waiver is not None else meta.get("architecture"),
            meta.get("before"),
            waiver,
        )

    def manifest(self, meta, found):
        out = {}
        for key, name in (("what", "What"), ("why", "Why"), ("how", "How")):
            if name in found:
                out[key] = self.text_list(found[name], key)
        out["comparison"] = self.comparison(meta)
        if "Evidence" in found:
            out["evidence"] = self.evidence(found["Evidence"])
        return out


def waiver_reason(value):
    """The reason of an `architecture: unchanged <sep> reason` waiver ('' when empty), or None for a path or absent value."""
    match = WAIVER.match(value) if isinstance(value, str) else None
    return match.group(1).strip(WAIVER_SEPARATORS) if match else None


def last_subject(folder):
    """Subject of the latest commit in the repo around `folder`; empty when git has none."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        cwd=str(folder),
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def parse(path, chore=False):
    """Parse pr.md. Raises SpecError listing every problem. Chore mode: optional front matter and no required sections; What, Why and How are optional."""
    return Parser(path, chore).run()


def front_base(path):
    """The front matter `base` value, or None; never raises on a missing, unreadable or partial spec."""
    try:
        rows = read_rows(path)
    except (OSError, ValueError):
        return None
    if not rows or rows[0].strip() != "---":
        return None
    end = find_closing(rows) or len(rows)
    for row in rows[1:end]:
        match = KEY_LINE.match(COMMENT.sub("", row.rstrip("\r\n")).rstrip())
        if match and match.group(1) == "base":
            return match.group(2).strip() or None
    return None


# ---- state write-back ----


def state_lines(hashes, pr_number, eol):
    """Return (pr_line_or_None, hashes_lines_or_None) in file form."""
    for key, value in hashes.items():
        if key not in HASH_KEYS or not HASH_VALUE.match(str(value)):
            raise ValueError(f"invalid hash entry {key}")
    pr_line = None if pr_number is None else f"pr: {int(pr_number)}{eol}"
    hash_lines = [f"hashes:{eol}"] + [f"  {key}: {value}{eol}" for key, value in hashes.items()]
    return pr_line, hash_lines


def replace_block(block, prefix, new_lines):
    """Replace the key line starting with `prefix` (and its indented children) or append new lines."""
    start = next((idx for idx, row in enumerate(block) if row.startswith(prefix)), None)
    if start is None:
        return block + new_lines
    stop = start + 1
    while stop < len(block) and block[stop][:1] in (" ", "\t") and block[stop].strip():
        stop += 1
    return block[:start] + new_lines + block[stop:]


def write_state(path, hashes, pr_number):
    """Rewrite only the `pr:` and `hashes:` front matter lines; everything else stays byte-identical.

    Missing lines are inserted just before the closing `---`. `pr_number=None` leaves any `pr:` line untouched.
    """
    path = Path(path)
    rows = read_rows(path)
    end = find_closing(rows) if rows and rows[0].strip() == "---" else None
    if end is None and not (rows and rows[0].strip() == "---"):
        rows = [
            "---\n",
            "---\n",
        ] + rows  # no front matter at all (chore pr.md): create it for pr and hashes
        end = 1
    if end is None:
        raise SpecError([f"{path.name}:1 {FRONT}: missing opening or closing ---"])
    eol = "\r\n" if rows[0].endswith("\r\n") else "\n"
    pr_line, hash_lines = state_lines(hashes, pr_number, eol)
    block = rows[1:end]
    if pr_line is not None:
        block = replace_block(block, "pr:", [pr_line])
    if hashes or any(row.startswith("hashes:") for row in block):
        block = replace_block(block, "hashes:", hash_lines)
    path.write_bytes("".join([rows[0]] + block + rows[end:]).encode("utf-8"))
