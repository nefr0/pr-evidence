# PR architecture specs

- Render: `pr-architecture before.json after.json --out /tmp/architecture-review` (output dir must not exist).
- Setup once: `npm ci --prefix tools/pr-architecture` (Playwright, libavoid, Lucide, Inter).
- Output: `before.png`, `after.png` (2x), per-view `.html`, copied specs, and `index.html` side-by-side comparison.

## Spec

- Root: `title` (required), `subtitle`, `note`, `direction` (`row` default), `items`, `edges`.
- Node: `id`, `label` (required), `tech`, `desc`, `icon`, `color`, `status`, `step`.
- Group: `group` (title, required), `items` (required), `id` (to target edges), `sub`, `icon`, `color`, `border` (`dashed` default, `solid`, `none`), `direction` (`column` default, `row`), `status`, `step`.
- Edge: `from`, `to` (node or group ids), `label` (max 40 chars), `step`, `status`, `both` (arrow both ends), `dashed`.
- `icon`: any Lucide name (https://lucide.dev/icons); `d2:<path>` from D2's icon library (AWS, Azure, GCP, dev logos, essentials; catalog `tools/pr-architecture/d2-icons.txt`, browse https://icons.terrastruct.com, e.g. `d2:aws/Compute/AWS-Lambda`, `d2:dev/github`); or a local `.svg`/`.png` path relative to the spec. D2 icons download once into `~/.cache/pr-architecture/d2-icons`.
- `color` (icon tile/boundary): `blue`, `indigo`, `purple`, `pink`, `orange`, `teal`, `cyan`, `slate`. Green, amber, and red stay reserved for change status.
- `status`: `unchanged` (default), `added`, `modified`, `removed`.
- Before is a neutral snapshot of the actual pre-change architecture: every node, group, and edge must omit `status` or use `unchanged`. The renderer rejects change highlights in Before.
- After alone uses added, modified, and removed statuses to explain the modification.

## Layout tips

- Root row = left-to-right lanes, like producer, router, consumer. Groups stack children in a column unless `direction: row`.
- Order items so flows run left to right; edges between adjacent lanes route cleanly.
- Arrows leave and enter every box at 90 degrees to its side. Ends sharing a side sit 24px apart, symmetric about its centre: one or an odd count puts the middle end on the centre, an even count straddles it. The router searches side choices for the whole diagram, so crowded sides, bends, wire crossings, and wires hugging group borders are avoided. They avoid nodes, boundary titles, status pills, and step badges. The renderer fails on wires through nodes, overlapping labels, overlapping nodes, and clipped text.
- Keep labels short; put detail in the PR How section.
