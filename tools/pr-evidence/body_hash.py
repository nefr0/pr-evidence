"""Canonical per-section hashes of a PR body, equal for the local pr.md form and the posted GitHub form.

Image targets are replaced by `sha256:<hex of image bytes>` before hashing, so `./x.png` locally and
`https://github.com/user-attachments/assets/<uuid>` on GitHub hash identically when the bytes match.
"""

import hashlib
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

SECTION_NAMES = (
    "what",
    "why",
    "how",
    "a/b results",
    "architecture before",
    "architecture after",
    "screenshot evidence",
)
SECTION_KEYS = (
    "what",
    "why",
    "how",
    "ab_results",
    "architecture_before",
    "architecture_after",
    "screenshot_evidence",
)
HASH_LENGTH = 16
FETCH_TIMEOUT = 10
IMAGE_LINK = re.compile(r"(!\[[^\]]*\]\()(<[^>]*>|[^)\s]+)(\))")
ATTACHMENT = re.compile(r"https://github\.com/user-attachments/assets/([0-9a-fA-F-]{36})")


class BodyHashError(Exception):
    """A body cannot be hashed. Messages never contain image URLs."""


def short_hash(data):
    return hashlib.sha256(data).hexdigest()[:HASH_LENGTH]


def title_hash(title):
    return short_hash(title.strip().encode("utf-8"))


def split_sections(body):
    """Return [(heading, [lines])] after CRLF to LF and trailing-whitespace normalization."""
    sections, current = [], None
    for row in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        row = row.rstrip()
        if row.startswith("## "):
            current = (row[3:].strip(), [])
            sections.append(current)
        elif current is not None:
            current[1].append(row)
        elif row:
            raise BodyHashError("text before the first section")
    return sections


def trim_blank(rows):
    start, stop = 0, len(rows)
    while start < stop and not rows[start]:
        start += 1
    while stop > start and not rows[stop - 1]:
        stop -= 1
    return rows[start:stop]


def check_sections(sections, expected=SECTION_NAMES):
    names = [name.lower() for name, _ in sections]
    if names != list(expected):
        raise BodyHashError(
            "sections differ from the required set or order; found: " + ", ".join(names)
        )


class ImageHasher:
    """Substitutes image targets with byte digests, numbering images across the whole body for errors."""

    def __init__(self, resolve):
        self.resolve = resolve
        self.count = 0

    def digest(self, target):
        self.count += 1
        try:
            return "sha256:" + hashlib.sha256(self.resolve(target)).hexdigest()
        except Exception:
            raise BodyHashError(f"image {self.count} unresolved") from None

    def replace(self, match):
        target = match.group(2)
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        return match.group(1) + self.digest(target) + match.group(3)


def section_hashes(body, resolve, names=None):
    """Return {key: 16-hex hash} for the seven required sections. `resolve(target) -> bytes` fetches image bytes.

    `names` (a subset of SECTION_KEYS, in order) hashes only those sections, e.g. ("what", "why") for a chore body; an empty tuple hashes no section.
    """
    keys = SECTION_KEYS if names is None else tuple(names)
    expected = [SECTION_NAMES[SECTION_KEYS.index(key)] for key in keys]
    sections = split_sections(body)
    check_sections(sections, expected)
    hasher = ImageHasher(resolve)
    out = {}
    for key, (_, rows) in zip(keys, sections, strict=False):
        text = IMAGE_LINK.sub(hasher.replace, "\n".join(trim_blank(rows)))
        out[key] = short_hash(text.encode("utf-8"))
    return out


def local_resolver(base_dir):
    """Resolve `./name` references to file bytes under base_dir."""
    root = Path(base_dir).resolve()

    def resolve(target):
        if not target.startswith("./"):
            raise ValueError("not a local ./ reference")
        file = (root / target[2:]).resolve()
        if root not in file.parents:
            raise ValueError("reference escapes the base directory")
        return file.read_bytes()

    return resolve


class ImageSources(HTMLParser):
    """Collect image sources from `<img>` and `<animated-image>` elements (attribute values arrive unescaped)."""

    def __init__(self):
        super().__init__()
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag in ("img", "animated-image"):
            source = dict(attrs).get("src")
            if source:
                self.sources.append(source)


def image_sources(body_html):
    parser = ImageSources()
    parser.feed(body_html)
    return parser.sources


def default_fetch(url):
    with urllib.request.urlopen(url, timeout=FETCH_TIMEOUT) as response:
        return response.read()


def download(fetch, url):
    try:
        return fetch(url)
    except Exception:
        return None


def posted_resolver(body, body_html, fetch=None):
    """Map each user-attachments URL in the raw body to the rendered image bytes, downloaded in parallel."""
    fetch = fetch or default_fetch
    sources = image_sources(body_html)
    uuids = list(dict.fromkeys(match.group(1).lower() for match in ATTACHMENT.finditer(body)))
    urls = {uuid: next((src for src in sources if uuid in src.lower()), None) for uuid in uuids}
    wanted = [url for url in urls.values() if url]
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(wanted)))) as pool:
        fetched = dict(
            zip(wanted, pool.map(lambda url: download(fetch, url), wanted), strict=False)
        )
    data = {uuid: fetched.get(url) for uuid, url in urls.items()}

    def resolve(target):
        match = ATTACHMENT.fullmatch(target)
        content = data.get(match.group(1).lower()) if match else None
        if content is None:
            raise ValueError("unresolved")
        return content

    return resolve


def compare(local, posted):
    """Return the keys whose hashes differ or exist on one side only."""
    keys = list(local) + [key for key in posted if key not in local]
    return [key for key in keys if local.get(key) != posted.get(key)]
