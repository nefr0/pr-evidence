"""Validate HTML architecture specs, layout checks, and failure handling with synthetic diagrams."""

import importlib.machinery
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
helper = importlib.machinery.SourceFileLoader(
    "pr_architecture", str(ROOT / "bin/pr-architecture")
).load_module()
TOOLS_INSTALLED = (helper.MODULES / "playwright-core").is_dir() and (
    helper.MODULES / "libavoid-js"
).is_dir()

SPEC = {
    "title": "Example",
    "items": [
        {"id": "web", "label": "Web app", "tech": "React", "icon": "monitor"},
        {
            "group": "Backend",
            "items": [
                {
                    "id": "api",
                    "label": "API",
                    "tech": "Node",
                    "icon": "server",
                    "status": "modified",
                    "step": 1,
                },
                {"id": "db", "label": "Database", "icon": "database", "status": "added"},
            ],
        },
    ],
    "edges": [
        {"from": "web", "to": "api", "label": "HTTPS", "step": 1},
        {"from": "api", "to": "db", "label": "SQL", "status": "added"},
    ],
}


def page(spec):
    return helper.build_page(spec, ROOT)


class SpecValidationTests(unittest.TestCase):
    def test_page_contains_nodes_groups_status_and_legend(self):
        html = page(SPEC)
        for text in (
            'data-id="api"',
            'class="node modified"',
            '<span class="pill">Added</span>',
            'class="group dashed unchanged quiet"',
            "Legend",
            "Removed flow",
            "Step order",
        ):
            self.assertIn(text, html)
        self.assertIn("lucide-server", html)
        self.assertIn("@font-face{font-family:Inter", html)

    def test_spec_text_is_escaped_and_edge_json_cannot_close_script(self):
        spec = json.loads(json.dumps(SPEC))
        spec["title"] = "<b>x</b>"
        spec["edges"][0]["label"] = "</script><b>"
        html = page(spec)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
        self.assertNotIn("</script><b>", html)

    def test_rejections_name_the_problem(self):
        cases = [
            (
                lambda schema: schema["edges"].append({"from": "web", "to": "nope"}),
                "must reference a node or group id",
            ),
            (
                lambda schema: schema["items"].append({"id": "web", "label": "Again"}),
                "duplicate id 'web'",
            ),
            (lambda schema: schema["items"][0].update(icon="githubb"), "unknown Lucide icon"),
            (lambda schema: schema["items"][0].update(status="new"), "status must be one of"),
            (lambda schema: schema["items"][0].update(color="green"), "color must be one of"),
            (lambda schema: schema["items"][0].update(extra=1), "unknown keys"),
            (lambda schema: schema["edges"][0].update(label="x" * 41), "40 characters or fewer"),
            (lambda schema: schema.pop("title"), "title must be a non-empty string"),
            (lambda schema: schema["items"][1].update(items=[]), "items must be a non-empty list"),
        ]
        for mutate, message in cases:
            spec = json.loads(json.dumps(SPEC))
            mutate(spec)
            with self.subTest(message=message), self.assertRaisesRegex(helper.SpecError, message):
                page(spec)

    def test_status_colors_avoid_icon_palette(self):
        self.assertFalse({"green", "amber", "red"} & set(helper.COLORS))

    def test_comparison_page_embeds_pngs_without_script(self):
        png = b"\x89PNG\r\n\x1a\n"
        html = helper.comparison_page(
            {"before": png, "after": png}, {"before": (10, 10), "after": (10, 10)}
        )
        self.assertIn("data:image/png;base64,", html)
        self.assertNotIn("<script", html)
        self.assertIn("Content-Security-Policy", html)
        self.assertIn("@media (max-width: 900px)", html)


class ArchitectureInputTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        cache = patch.dict(os.environ, {"PR_ARCHITECTURE_CACHE": str(self.root / "cache")})
        cache.start()
        self.addCleanup(cache.stop)
        self.before = self.root / "before.json"
        self.after = self.root / "after.json"
        before = json.loads(json.dumps(SPEC))
        before["items"][1]["items"].pop()
        before["items"][1]["items"][0].pop("status")
        before["edges"].pop()
        self.before.write_text(json.dumps(before))
        self.after.write_text(json.dumps(SPEC))
        self.output = self.root / "output"

    def test_existing_output_is_untouched(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("preserve")
        with self.assertRaisesRegex(ValueError, "already exists"):
            helper.render(self.before, self.after, self.output)
        self.assertEqual(marker.read_text(), "preserve")

    def test_dangling_symlink_is_not_overwritten(self):
        self.output.symlink_to(self.root / "missing", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "already exists"):
            helper.render(self.before, self.after, self.output)
        self.assertTrue(self.output.is_symlink())

    def test_missing_source_does_not_create_output(self):
        self.after.unlink()
        with self.assertRaisesRegex(ValueError, "spec does not exist"):
            helper.render(self.before, self.after, self.output)
        self.assertFalse(self.output.exists())

    def test_invalid_json_reports_line_and_leaves_no_output(self):
        self.after.write_text('{\n  "title": \n}')
        with self.assertRaisesRegex(ValueError, "after: after.json: invalid JSON at line 3"):
            helper.render(self.before, self.after, self.output)
        self.assertFalse(self.output.exists())

    def test_before_rejects_change_statuses_at_every_level(self):
        baseline = json.loads(self.before.read_text())
        baseline["items"][1]["items"] = [
            {
                "group": "Nested",
                "items": baseline["items"][1]["items"],
            }
        ]
        for target in ("node", "group", "nested group", "nested node", "edge"):
            for status in ("added", "modified", "removed"):
                spec = json.loads(json.dumps(baseline))
                locations = {
                    "node": spec["items"][0],
                    "group": spec["items"][1],
                    "nested group": spec["items"][1]["items"][0],
                    "nested node": spec["items"][1]["items"][0]["items"][0],
                    "edge": spec["edges"][0],
                }
                locations[target]["status"] = status
                original = json.dumps(spec)
                self.before.write_text(original)
                with (
                    self.subTest(target=target, status=status),
                    patch.object(helper, "capture") as capture,
                ):
                    with self.assertRaisesRegex(
                        helper.SpecError, "before: .*before status must be 'unchanged'"
                    ):
                        helper.render(self.before, self.after, self.output)
                    capture.assert_not_called()
                    self.assertFalse(self.output.exists())
                    self.assertEqual(self.before.read_text(), original)

    def test_neutral_before_and_all_after_change_statuses_reach_capture(self):
        baseline = json.loads(self.before.read_text())
        baseline["items"][0]["status"] = "unchanged"
        self.before.write_text(json.dumps(baseline))
        for status in ("added", "modified", "removed"):
            spec = json.loads(json.dumps(SPEC))
            spec["items"][1]["status"] = status
            spec["items"][1]["items"][0]["status"] = status
            spec["edges"][0]["status"] = status
            self.after.write_text(json.dumps(spec))
            with (
                self.subTest(status=status),
                patch.object(
                    helper, "capture", side_effect=RuntimeError("capture reached")
                ) as capture,
            ):
                with self.assertRaisesRegex(RuntimeError, "capture reached"):
                    helper.render(self.before, self.after, self.output)
                capture.assert_called_once()


@unittest.skipUnless(TOOLS_INSTALLED, "run npm ci --prefix tools/pr-architecture for browser tests")
class ArchitectureRenderingTests(ArchitectureInputTests):
    def test_render_writes_pngs_html_specs_and_comparison(self):
        helper.render(self.before, self.after, self.output)
        self.assertEqual(
            {path.name for path in self.output.iterdir()},
            {
                "before.png",
                "before.html",
                "before.json",
                "after.png",
                "after.html",
                "after.json",
                "index.html",
            },
        )
        for name in ("before", "after"):
            self.assertTrue(
                (self.output / f"{name}.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
            )
        self.assertEqual(list(self.root.glob(".pr-architecture-*")), [])

    def test_large_diagram_with_extra_group_renders_within_two_minutes(self):
        # Extra groups exposed the slow whole-diagram crossing search.
        spec = json.loads((ROOT / "config/pr-architecture/before.json").read_text())
        spec["items"].append(
            {
                "group": "Catalog tools",
                "items": [
                    {"id": "catalog", "label": "Catalog", "icon": "list"},
                    {"id": "prices", "label": "Prices", "icon": "coins"},
                ],
            }
        )
        spec["edges"].extend(
            [
                {"from": "claude", "to": "catalog", "label": "query"},
                {"from": "catalog", "to": "prices", "label": "lookup"},
            ]
        )
        self.before.write_text(json.dumps(spec))
        self.after.write_text(json.dumps(spec))
        with patch.dict(os.environ, {"PR_ARCHITECTURE_TIMEOUT": "120"}):
            helper.render(self.before, self.after, self.output)
        self.assertTrue((self.output / "before.png").is_file())
        self.assertTrue((self.output / "after.png").is_file())

    def test_identical_second_render_is_a_cache_hit(self):
        helper.render(self.before, self.after, self.output)
        with patch.object(helper, "capture", side_effect=AssertionError("cache miss")):
            helper.render(self.before, self.after, self.root / "again")
        self.assertEqual(
            (self.output / "after.png").read_bytes(),
            (self.root / "again" / "after.png").read_bytes(),
        )

    def test_timeout_reports_edges_and_leaves_no_output(self):
        with patch.dict(os.environ, {"PR_ARCHITECTURE_TIMEOUT": "1"}):
            with self.assertRaisesRegex(ValueError, r"render timed out after 1s routing \d+ edges"):
                helper.render(self.before, self.after, self.output)
        self.assertFalse(self.output.exists())

    def test_clipped_text_fails_layout_checks(self):
        spec = json.loads(self.after.read_text())
        spec["items"][0]["label"] = "Supercalifragilisticexpialidocious-service-name"
        self.after.write_text(json.dumps(spec))
        with self.assertRaisesRegex(ValueError, "text is clipped"):
            helper.render(self.before, self.after, self.output)
        self.assertFalse(self.output.exists())

    def test_examples_render_without_layout_problems(self):
        examples = ROOT / "config/pr-architecture"
        helper.render(examples / "before.json", examples / "after.json", self.output)
        self.assertTrue((self.output / "after.png").is_file())


if __name__ == "__main__":
    unittest.main()
