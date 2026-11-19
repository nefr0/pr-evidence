"""Test the pr.md parser and front matter write-back."""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pr_spec", ROOT / "tools/pr-evidence/spec.py")
pr_spec = importlib.util.module_from_spec(SPEC)
sys.modules["pr_spec"] = pr_spec
SPEC.loader.exec_module(pr_spec)

FRONT = "---\ntitle: Fix the thing  # trailing note\nab: ab.json\nbase: main\nrepo: owner/repo\ndraft: true\n---\n"
HASH = "0123456789abcdef"
AB_PROOF = {
    "method": "randomized-ab",
    "scenario": "scenario text",
    "protocol": "protocol text",
    "baseline": "base rev",
    "candidate": "cand rev",
    "results": [
        {"metric": "latency ms", "before": "120", "after": "80"},
        {"metric": "errors", "before": "3", "after": "0"},
    ],
    "quality": "tests pass in both arms",
    "sources": ["run-1", "run-2"],
    "limitations": "one machine",
}
EVIDENCE = "## Evidence\n- one.png: first caption\n- two.png: second caption\n"


def build(front=FRONT, what="- w1\n- w2\n", evidence=EVIDENCE, skip=()):
    sections = {"What": what, "Why": "- why\n", "How": "- how\n"}
    parts = [f"## {name}\n{text}" for name, text in sections.items() if name not in skip]
    return front + "".join(parts) + evidence


class SpecCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        for name in ("one.png", "two.png", "clip.gif"):
            (self.dir / name).write_bytes(b"x")
        self.write_ab(AB_PROOF)

    def write_ab(self, data):
        (self.dir / "ab.json").write_text(json.dumps(data))

    def write(self, text):
        path = self.dir / "pr.md"
        path.write_text(text)
        return path

    def problems(self, text):
        with self.assertRaises(pr_spec.SpecError) as caught:
            pr_spec.parse(self.write(text))
        return caught.exception.problems


class ParseTests(SpecCase):
    def test_minimal_four_field_spec(self):
        text = "---\ntitle: T\nab: ab.json\n---\n## What\n- w\n## Why\n- y\n## How\n- h\n## Evidence\n- one.png: cap\n"
        spec = pr_spec.parse(self.write(text))
        self.assertEqual(
            (spec.title, spec.ab_path, spec.base, spec.architecture, spec.before),
            ("T", "ab.json", None, None, None),
        )
        self.assertEqual(
            spec.manifest["evidence"],
            {
                "type": "static",
                "items": [{"path": str(self.dir / "one.png"), "alt": "cap", "caption": "cap"}],
            },
        )

    def test_full_parse(self):
        spec = pr_spec.parse(self.write(build()))
        self.assertEqual(
            (spec.title, spec.base, spec.repo, spec.draft, spec.pr_number),
            ("Fix the thing", "main", "owner/repo", True, None),
        )
        self.assertEqual(spec.manifest["what"], ["w1", "w2"])
        self.assertEqual((spec.lines["title"], spec.lines["ab"], spec.lines["what[1]"]), (2, 3, 10))

    def test_ab_file_becomes_comparison(self):
        spec = pr_spec.parse(self.write(build()))
        self.assertEqual(spec.manifest["comparison"], AB_PROOF)
        self.assertEqual(spec.lines["comparison.results[1].after"], "ab.json results[1].after")

    def test_evidence_items_absolute_with_line_map(self):
        spec = pr_spec.parse(self.write(build()))
        evidence = spec.manifest["evidence"]
        self.assertEqual(evidence["type"], "static")
        self.assertEqual(
            evidence["items"][1],
            {
                "path": str(self.dir / "two.png"),
                "alt": "second caption",
                "caption": "second caption",
            },
        )
        self.assertEqual(
            spec.lines["evidence.items[1].path"], spec.lines["evidence.items[0].path"] + 1
        )

    def test_gif_makes_motion(self):
        spec = pr_spec.parse(self.write(build(evidence="## Evidence\n- clip.gif: it moves\n")))
        self.assertEqual(spec.manifest["evidence"]["type"], "motion")

    def test_example_config_parses(self):
        (self.dir / "result.png").write_bytes(b"x")
        (self.dir / "ab.json").write_text((ROOT / "config/pr-evidence-ab-example.json").read_text())
        example = (ROOT / "config/pr-evidence-example.md").read_text()
        self.assertLess(len(example.encode()), 1024)
        spec = pr_spec.parse(self.write(example))
        self.assertEqual(spec.manifest["comparison"]["method"], "paired-before-after")


class ErrorTests(SpecCase):
    def test_missing_section_reports_insertion_line(self):
        text = build(skip=("Why",))
        line = text.split("\n").index("## How") + 1
        self.assertEqual(self.problems(text), [f"pr.md:{line} Why: missing section"])

    def test_missing_trailing_section_reports_after_last_line(self):
        text = build(evidence="")
        self.assertEqual(
            self.problems(text), [f"pr.md:{len(text.split(chr(10)))} Evidence: missing section"]
        )

    def test_extra_and_out_of_order_sections(self):
        extra = build() + "## Extras\n- more\n"
        self.assertEqual(
            self.problems(extra),
            [f"pr.md:{len(extra.split(chr(10))) - 2} sections: unknown section Extras"],
        )
        swapped = build(what="- w\n## Why\n- again\n")
        self.assertTrue(any("Why: duplicate section" in item for item in self.problems(swapped)))

    def test_unknown_front_key_and_missing_ab(self):
        problems = self.problems(build(front="---\ntitle: T\nfoo: bar\n---\n"))
        self.assertIn("pr.md:3 front matter: unknown key foo", problems)
        self.assertIn("pr.md:1 front matter: missing ab", problems)

    def test_bad_evidence_line_has_its_line_number(self):
        text = build(evidence="## Evidence\n- one.png: fine\n- no caption here\n")
        line = text.split("\n").index("- no caption here") + 1
        self.assertEqual(
            self.problems(text), [f"pr.md:{line} Evidence: expected '- path: caption'"]
        )

    def test_missing_evidence_file(self):
        problems = self.problems(build(evidence="## Evidence\n- nope.png: cap\n"))
        self.assertTrue(problems[0].endswith("Evidence: file not found nope.png"))

    def test_mixed_gif_and_png_motion_set(self):
        text = build(evidence="## Evidence\n- clip.gif: moves\n- one.png: still\n")
        line = text.split("\n").index("- one.png: still") + 1
        self.assertEqual(
            self.problems(text), [f"pr.md:{line} Evidence: motion evidence must be all .gif files"]
        )

    def test_ab_file_not_found(self):
        (self.dir / "ab.json").unlink()
        self.assertEqual(self.problems(build()), ["pr.md:3 ab: file not found"])

    def test_ab_field_problems_name_the_file(self):
        bad = {**AB_PROOF, "method": "guess", "scenario": ""}
        bad["results"] = [{"metric": "m", "before": "1"}]
        self.write_ab(bad)
        problems = self.problems(build())
        self.assertEqual(
            problems,
            [
                "ab.json method: must be paired-before-after or randomized-ab",
                "ab.json scenario: must be a non-empty string",
                "ab.json results[0].after: missing or not a non-empty string",
            ],
        )

    def test_problems_are_sorted_by_line(self):
        problems = self.problems(
            build(front=FRONT.replace("base: main", "foo: bar"), skip=("How",))
        )
        lines = [int(item.split(":")[1].split()[0]) for item in problems]
        self.assertEqual(lines, sorted(lines))


class ChoreWaiverTests(SpecCase):
    def test_chore_needs_only_what_and_why(self):
        spec = pr_spec.parse(self.write("## What\n- w\n## Why\n- y\n"), chore=True)
        self.assertEqual((spec.manifest["what"], spec.manifest["why"]), (["w"], ["y"]))
        self.assertTrue(spec.title is not None)

    def test_chore_front_matter_title_wins(self):
        spec = pr_spec.parse(
            self.write("---\ntitle: T\n---\n## What\n- w\n## Why\n- y\n"), chore=True
        )
        self.assertEqual(spec.title, "T")

    def test_chore_missing_why_passes(self):
        spec = pr_spec.parse(self.write("## What\n- w\n"), chore=True)
        self.assertEqual(spec.manifest["what"], ["w"])

    def test_chore_empty_and_how_only_pass(self):
        self.assertNotIn("what", pr_spec.parse(self.write(""), chore=True).manifest)
        self.assertEqual(
            pr_spec.parse(self.write("## How\n- h\n"), chore=True).manifest["how"], ["h"]
        )

    def test_chore_unknown_section_fails(self):
        with self.assertRaises(pr_spec.SpecError) as caught:
            pr_spec.parse(self.write("## Notes\n- n\n"), chore=True)
        self.assertIn("unknown section Notes", caught.exception.problems[0])

    def test_non_chore_still_requires_front_matter(self):
        self.assertIn("missing opening ---", self.problems("## What\n- w\n## Why\n- y\n")[0])

    def waiver(self, value):
        return pr_spec.parse(
            self.write(f"---\narchitecture: {value}\n---\n## What\n- w\n## Why\n- y\n"), chore=True
        )

    def test_waiver_with_reason(self):
        spec = self.waiver("unchanged \u2014 config-only")
        self.assertEqual((spec.arch_waiver, spec.architecture), ("config-only", None))

    def test_waiver_without_reason_errors(self):
        for value in ("unchanged", "unchanged \u2014", "unchanged: -"):
            with self.assertRaises(pr_spec.SpecError) as caught:
                self.waiver(value)
            self.assertIn(
                "architecture: unchanged needs a reason, e.g. 'architecture: unchanged \u2014 config-only'",
                caught.exception.problems[0],
            )

    def test_path_value_is_not_a_waiver(self):
        spec = self.waiver("docs/arch.json")
        self.assertEqual((spec.arch_waiver, spec.architecture), (None, "docs/arch.json"))

    def test_unchanged_prefixed_path_stays_a_path(self):
        spec = self.waiver("unchanged-arch.json")
        self.assertEqual((spec.arch_waiver, spec.architecture), (None, "unchanged-arch.json"))

    def test_front_base_is_tolerant(self):
        self.assertIsNone(pr_spec.front_base(self.dir / "absent.md"))
        self.assertIsNone(pr_spec.front_base(self.write("no front\n")))
        self.assertEqual(pr_spec.front_base(self.write("---\nbase: dev  # c\ntitle")), "dev")


class WriteStateTests(SpecCase):
    def test_round_trip_changes_only_state_lines(self):
        original = build()
        path = self.write(original)
        hashes = {"title": HASH, "what": HASH}
        pr_spec.write_state(path, hashes, 19)
        rewritten = path.read_text()
        added = [row for row in rewritten.split("\n") if row not in original.split("\n")]
        self.assertEqual(added, ["pr: 19", "hashes:", f"  title: {HASH}", f"  what: {HASH}"])
        self.assertEqual(
            rewritten.replace("pr: 19\nhashes:\n" + f"  title: {HASH}\n  what: {HASH}\n", ""),
            original,
        )
        spec = pr_spec.parse(path)
        self.assertEqual((spec.pr_number, spec.hashes), (19, hashes))

    def test_rewrite_replaces_existing_block_and_is_idempotent(self):
        path = self.write(build())
        pr_spec.write_state(path, {"title": HASH, "how": HASH}, 19)
        pr_spec.write_state(path, {"why": HASH.replace("0", "a")}, 20)
        text = path.read_text()
        self.assertEqual(text.count("pr:"), 1)
        self.assertIn("pr: 20\nhashes:\n  why: a123456789abcdef\n---", text)
        self.assertNotIn("title: " + HASH, text)
        self.assertEqual(text.split("---\n")[2], build().split("---\n")[2])

    def test_crlf_and_invalid_hash(self):
        path = self.dir / "pr.md"
        path.write_bytes(build().replace("\n", "\r\n").encode())
        pr_spec.write_state(path, {"title": HASH}, 5)
        self.assertIn(
            b"pr: 5\r\nhashes:\r\n  title: " + HASH.encode() + b"\r\n---\r\n", path.read_bytes()
        )
        with self.assertRaises(ValueError):
            pr_spec.write_state(path, {"bogus": HASH}, 5)


if __name__ == "__main__":
    unittest.main()
