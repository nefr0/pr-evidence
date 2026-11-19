"""Derive the PR's before/after architecture specs from one spec file read at the merge base and at HEAD.

Every `status` is stripped first, so both inputs are pure architecture. `before` is the base spec as is; `after` is the
head spec with computed node and edge statuses (added, modified, unchanged) plus base-only nodes and edges as removed.
"""

import copy
import json
import os
import subprocess
from pathlib import Path

DEFAULT_SPEC = "docs/architecture.json"
NODE_FIELDS = ("label", "tech", "desc", "icon", "color")
ICON_SUFFIXES = (".svg", ".png")


class ArchError(Exception):
    """A problem with the architecture spec, phrased as the text after `pr.md:<line> architecture: `."""


# ---- status stripping and icons --------------------------------------------


def strip_status(node):
    if isinstance(node, dict):
        return {key: strip_status(child) for key, child in node.items() if key != "status"}
    if isinstance(node, list):
        return [strip_status(item) for item in node]
    return node


def icon_path(value, base):
    local = (
        isinstance(value, str)
        and value.lower().endswith(ICON_SUFFIXES)
        and not value.startswith("d2:")
        and "://" not in value
        and not os.path.isabs(value)
    )
    return os.path.normpath(os.path.join(base, value)) if local else value


def absolutize_icons(node, base):
    if isinstance(node, dict):
        return {
            key: icon_path(child, base) if key == "icon" else absolutize_icons(child, base)
            for key, child in node.items()
        }
    if isinstance(node, list):
        return [absolutize_icons(item, base) for item in node]
    return node


# ---- tree helpers ----------------------------------------------------------


def is_group(item):
    return isinstance(item, dict) and "group" in item


def walk_nodes(items, group=None):
    """Yield (node, enclosing group name or None) for every leaf node, however deeply grouped."""
    for item in items or []:
        if is_group(item):
            yield from walk_nodes(item.get("items"), item["group"])
        elif isinstance(item, dict):
            yield item, group


def find_group(items, name):
    for item in items or []:
        if is_group(item):
            if item["group"] == name:
                return item
            found = find_group(item.get("items"), name)
            if found:
                return found
    return None


def endpoint_ids(items):
    """Ids of every node and every group that has one: the valid edge endpoints."""
    found = set()
    for item in items or []:
        if "id" in item:
            found.add(item["id"])
        if is_group(item):
            found |= endpoint_ids(item.get("items"))
    return found


# ---- node statuses ---------------------------------------------------------


def node_status(node, old):
    if old is None:
        return "added"
    return (
        "modified" if any(node.get(name) != old.get(name) for name in NODE_FIELDS) else "unchanged"
    )


def label_items(items, old_nodes):
    labeled = []
    for item in items:
        if is_group(item):
            labeled.append({**item, "items": label_items(item.get("items") or [], old_nodes)})
        else:
            labeled.append({**item, "status": node_status(item, old_nodes.get(item.get("id")))})
    return labeled


def place_removed(items, node, group, old_items):
    """Append a removed node to its same-named group, creating that group from the base group when absent."""
    target = find_group(items, group) if group else None
    if group and target is None:
        fields = {
            key: value for key, value in find_group(old_items, group).items() if key != "items"
        }
        target = {**fields, "items": []}
        items.append(target)
    (target["items"] if target else items).append({**node, "status": "removed"})


def add_removed(items, old_spec, new_ids):
    for node, group in walk_nodes(old_spec.get("items")):
        if node.get("id") not in new_ids:
            place_removed(items, node, group, old_spec.get("items"))


# ---- edge statuses ---------------------------------------------------------


def edge_key(edge):
    return edge.get("from"), edge.get("to")


def edge_status(edge, old):
    if old is None:
        return "added"
    return "modified" if edge.get("label") != old.get("label") else "unchanged"


def label_edges(new_edges, old_edges, valid_ids):
    old = {edge_key(edge): edge for edge in old_edges}
    labeled = [{**edge, "status": edge_status(edge, old.get(edge_key(edge)))} for edge in new_edges]
    kept = {edge_key(edge) for edge in new_edges}
    for key, edge in old.items():
        if key not in kept and key[0] in valid_ids and key[1] in valid_ids:
            labeled.append({**edge, "status": "removed"})
    return labeled


# ---- derivation ------------------------------------------------------------


def derive(old_spec, new_spec):
    """Return (before, after) specs; before is old as is, after is new with computed statuses."""
    old_spec, new_spec = strip_status(old_spec), strip_status(new_spec)
    old_nodes = {node.get("id"): node for node, _ in walk_nodes(old_spec.get("items"))}
    new_ids = {node.get("id") for node, _ in walk_nodes(new_spec.get("items"))}
    after = copy.deepcopy(new_spec)
    after["items"] = label_items(after.get("items") or [], old_nodes)
    add_removed(after["items"], old_spec, new_ids)
    if "edges" in new_spec or "edges" in old_spec:
        after["edges"] = label_edges(
            new_spec.get("edges") or [], old_spec.get("edges") or [], endpoint_ids(after["items"])
        )
    return old_spec, after


# ---- reading specs from git and disk ---------------------------------------


def git(root, *args):
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=60)


def repo_root(cwd):
    result = git(cwd, "rev-parse", "--show-toplevel")
    if result.returncode:
        raise ArchError("not inside a git repository")
    return Path(result.stdout.strip())


def merge_base(root, base):
    for ref in (f"origin/{base}", base):
        result = git(root, "merge-base", "HEAD", ref)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise ArchError(f"no merge-base with origin/{base} or {base}; set before: <path>")


def parse_spec(text, label):
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ArchError(f"{label} is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ArchError(f"{label} must be a JSON object")
    return data


def read_file(path, label):
    if not path.is_file():
        raise ArchError(f"{label} not found")
    return parse_spec(path.read_text(), label)


def read_base(root, spec_path, base, before_path):
    """The base spec: the `before:` file when given, else the file at the merge base."""
    if before_path:
        return read_file(before_path, f"before {before_path}"), before_path.parent
    sha = merge_base(root, base)
    result = git(root, "show", f"{sha}:{spec_path}")
    if result.returncode:
        raise ArchError(f"missing at base {sha[:7]}; set before: <path>")
    return parse_spec(result.stdout, f"{spec_path} at base {sha[:7]}"), (root / spec_path).parent


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def canonical(spec):
    return json.dumps(strip_status(spec), sort_keys=True)


class SpecPaths(dict):
    """`{"before": path, "after": path}` plus `unchanged`: base and HEAD specs are canonically identical."""

    unchanged = False


def build(options, out):
    """Write `<out>/specs/{before,after}.json` and return their paths (a dict with an `unchanged` attribute).

    `options` keys: architecture (spec path, default docs/architecture.json), before (path or None), base (branch name),
    cwd (inside the git repo), pr_dir (folder of pr.md, base for `before`). Raises ArchError.
    """
    root = repo_root(options["cwd"])
    spec_path = options.get("architecture") or DEFAULT_SPEC
    head_file = root / spec_path
    new_spec = read_file(head_file, spec_path)
    before_path = options.get("before") and Path(
        os.path.normpath(os.path.join(options["pr_dir"], options["before"]))
    )
    old_spec, old_dir = read_base(root, spec_path, options.get("base") or "main", before_path)
    before, after = derive(old_spec, new_spec)
    paths = SpecPaths(
        before=Path(out) / "specs" / "before.json", after=Path(out) / "specs" / "after.json"
    )
    paths.unchanged = canonical(old_spec) == canonical(new_spec)
    write_json(paths["before"], absolutize_icons(before, str(old_dir)))
    write_json(paths["after"], absolutize_icons(after, str(head_file.parent)))
    return paths
