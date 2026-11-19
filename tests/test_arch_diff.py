"""Test architecture before/after derivation from one spec file at base and head."""

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("arch_diff", ROOT / "tools/pr-evidence/arch_diff.py")
arch = importlib.util.module_from_spec(SPEC)
sys.modules["arch_diff"] = arch
SPEC.loader.exec_module(arch)

OLD = {
    "title": "T",
    "items": [
        {"id": "a", "label": "Caller", "icon": "terminal", "status": "added"},
        {
            "group": "Backend",
            "sub": "svc",
            "border": "solid",
            "items": [
                {"id": "b", "label": "Service", "tech": "py"},
                {"id": "gone", "label": "Old part"},
            ],
        },
        {"id": "solo", "label": "Solo"},
    ],
    "edges": [
        {"from": "a", "to": "b", "label": "call"},
        {"from": "b", "to": "gone", "label": "use"},
        {"from": "a", "to": "solo", "label": "ping"},
        {"from": "a", "to": "gone"},
    ],
}
NEW = {
    "title": "T",
    "items": [
        {"id": "a", "label": "Caller", "icon": "terminal"},
        {
            "group": "Backend",
            "sub": "svc",
            "border": "solid",
            "items": [
                {"id": "b", "label": "Service", "tech": "rust"},
                {"id": "c", "label": "Fresh"},
            ],
        },
    ],
    "edges": [
        {"from": "a", "to": "b", "label": "invoke"},
        {"from": "b", "to": "c", "label": "new"},
        {"from": "a", "to": "c", "label": "x"},
    ],
}


def by_id(items):
    return {node["id"]: node for node, _ in arch.walk_nodes(items)}


class DeriveTests(unittest.TestCase):
    def setUp(self):
        self.before, self.after = arch.derive(OLD, NEW)
        self.nodes = by_id(self.after["items"])

    def test_before_is_neutral_base(self):
        self.assertNotIn("status", json.dumps(self.before))
        self.assertEqual(
            self.before["items"][0], {"id": "a", "label": "Caller", "icon": "terminal"}
        )

    def test_node_statuses(self):
        self.assertEqual(
            {key: node["status"] for key, node in self.nodes.items()},
            {"a": "unchanged", "b": "modified", "c": "added", "gone": "removed", "solo": "removed"},
        )

    def test_removed_node_goes_into_same_named_group(self):
        group = arch.find_group(self.after["items"], "Backend")
        self.assertEqual([item["id"] for item in group["items"]], ["b", "c", "gone"])
        self.assertEqual(self.after["items"][-1]["id"], "solo")

    def test_removed_node_creates_missing_group_from_base_fields(self):
        head = {"title": "T", "items": [{"id": "a", "label": "Caller"}], "edges": []}
        _, after = arch.derive(OLD, head)
        group = arch.find_group(after["items"], "Backend")
        self.assertEqual(
            (group["sub"], group["border"], [item["status"] for item in group["items"]]),
            ("svc", "solid", ["removed", "removed"]),
        )

    def test_edge_statuses(self):
        edges = {(edge["from"], edge["to"]): edge["status"] for edge in self.after["edges"]}
        self.assertEqual(
            edges,
            {
                ("a", "b"): "modified",
                ("b", "c"): "added",
                ("a", "c"): "added",
                ("b", "gone"): "removed",
                ("a", "solo"): "removed",
                ("a", "gone"): "removed",
            },
        )

    def test_removed_edge_dropped_without_endpoint(self):
        head = {"title": "T", "items": [{"id": "a", "label": "Caller"}], "edges": []}
        old = {
            "title": "T",
            "items": [{"id": "a", "label": "Caller"}, {"id": "b", "label": "B"}],
            "edges": [{"from": "a", "to": "b"}, {"from": "a", "to": "zzz"}],
        }
        _, after = arch.derive(old, head)
        self.assertEqual(
            [(edge["from"], edge["to"], edge["status"]) for edge in after["edges"]],
            [("a", "b", "removed")],
        )

    def test_unchanged_node_and_edge(self):
        before, after = arch.derive(OLD, OLD)
        self.assertEqual({node["status"] for node in by_id(after["items"]).values()}, {"unchanged"})
        self.assertEqual({edge["status"] for edge in after["edges"]}, {"unchanged"})


def git(folder, *args):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=folder,
        check=True,
        capture_output=True,
    )


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.out = self.root / "out"
        git(self.root, "init", "-q", "-b", "main")

    def write(self, data):
        path = self.root / "docs/architecture.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))

    def options(self, **extra):
        return {"cwd": self.root, "pr_dir": self.root, "base": "main", **extra}

    def branch(self):
        git(self.root, "checkout", "-q", "-b", "feat")
        self.write(NEW)

    def test_build_reads_base_from_git_and_writes_both_specs(self):
        self.write(OLD)
        git(self.root, "add", "."), git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")
        self.branch()
        paths = arch.build(self.options(), self.out)
        self.assertEqual(paths["before"], self.out / "specs/before.json")
        after = json.loads(paths["after"].read_text())
        self.assertEqual(by_id(after["items"])["gone"]["status"], "removed")
        self.assertEqual(by_id(after["items"])["c"]["status"], "added")

    def test_icons_resolve_against_spec_dir(self):
        self.write(
            {
                "title": "T",
                "items": [
                    {"id": "a", "label": "A", "icon": "icons/a.svg"},
                    {"id": "b", "label": "B", "icon": "d2:x/y.svg"},
                ],
            }
        )
        git(self.root, "add", "."), git(self.root, "commit", "-q", "-m", "base")
        paths = arch.build(self.options(), self.out)
        items = json.loads(paths["after"].read_text())["items"]
        self.assertEqual(
            (items[0]["icon"], items[1]["icon"]),
            (str(self.root / "docs/icons/a.svg"), "d2:x/y.svg"),
        )

    def test_missing_head_spec(self):
        git(self.root, "commit", "-q", "--allow-empty", "-m", "base")
        with self.assertRaises(arch.ArchError) as caught:
            arch.build(self.options(), self.out)
        self.assertEqual(str(caught.exception), "docs/architecture.json not found")

    def test_missing_base_spec_names_sha_and_before_hint(self):
        git(self.root, "commit", "-q", "--allow-empty", "-m", "base")
        sha = subprocess.run(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=self.root, capture_output=True, text=True
        ).stdout.strip()
        git(self.root, "checkout", "-q", "-b", "feat")
        self.write(NEW)
        with self.assertRaises(arch.ArchError) as caught:
            arch.build(self.options(), self.out)
        self.assertEqual(str(caught.exception), f"missing at base {sha}; set before: <path>")

    def test_before_override_skips_git_base(self):
        git(self.root, "commit", "-q", "--allow-empty", "-m", "base")
        self.write(NEW)
        (self.root / "old.json").write_text(json.dumps(OLD))
        paths = arch.build(self.options(before="old.json"), self.out)
        self.assertEqual(
            by_id(json.loads(paths["after"].read_text())["items"])["b"]["status"], "modified"
        )

    def test_unchanged_true_for_identical_specs(self):
        self.write(OLD)
        git(self.root, "add", "."), git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")
        git(self.root, "checkout", "-q", "-b", "feat")
        self.assertTrue(arch.build(self.options(), self.out).unchanged)

    def test_unchanged_ignores_status_keys(self):
        self.write(OLD)
        git(self.root, "add", "."), git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")
        git(self.root, "checkout", "-q", "-b", "feat")
        self.write(arch.strip_status(OLD))
        self.assertTrue(arch.build(self.options(), self.out).unchanged)

    def test_unchanged_false_for_changed_spec(self):
        self.write(OLD)
        git(self.root, "add", "."), git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "update-ref", "refs/remotes/origin/main", "main")
        self.branch()
        self.assertFalse(arch.build(self.options(), self.out).unchanged)


if __name__ == "__main__":
    unittest.main()
