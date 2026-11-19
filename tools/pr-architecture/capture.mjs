// Load rendered diagram pages in Chromium, route edges with libavoid, check layout, and export PNGs.

import { pathToFileURL } from "node:url";
import { AvoidLib } from "libavoid-js";
import { chromium } from "playwright-core";

// libavoid throws on every failed side choice; capturing a stack each time dominates routing time.
Error.stackTraceLimit = 0;

await AvoidLib.load();
const Avoid = AvoidLib.getInstance();

// Side pairs for one edge: facing sides on the separated axis first, then the other axis, then
// mixed elbows. The other 12 pairs are left out: every trial reroutes the whole diagram, and
// searching all 16 pairs took minutes on large diagrams.
function candidates(source, target) {
  const across = source.l + source.r <= target.l + target.r ? ["r", "l"] : ["l", "r"];
  const down = source.t + source.b <= target.t + target.b ? ["b", "t"] : ["t", "b"];
  const separatedX = target.l >= source.r || source.l >= target.r,
    separatedY = target.t >= source.b || source.t >= target.b;
  const first = separatedY && !separatedX ? [down, across] : [across, down];
  return [...first, [across[0], down[1]], [down[0], across[1]]];
}

// One straight piece of a route as start/end coordinates.
function wireSegments(route) {
  return route.slice(1).map((point, index) => ({
    startX: route[index][0],
    startY: route[index][1],
    endX: point[0],
    endY: point[1],
  }));
}

function isVertical(segment) {
  return Math.abs(segment.startX - segment.endX) < 0.5;
}

function boundsOf(segment) {
  return {
    l: Math.min(segment.startX, segment.endX),
    r: Math.max(segment.startX, segment.endX),
    t: Math.min(segment.startY, segment.endY),
    b: Math.max(segment.startY, segment.endY),
  };
}

// Count segments crossing group titles, status pills, or step badges.
function crossings(route, _edge, headers, decor) {
  let count = 0;
  for (const segment of wireSegments(route)) {
    const bounds = boundsOf(segment);
    const hit = (item) =>
      bounds.l < item.r + 2 &&
      bounds.r > item.l - 2 &&
      bounds.t < item.b + 2 &&
      bounds.b > item.t - 2;
    count += headers.filter(hit).length + decor.filter(hit).length;
  }
  return count;
}

// A vertical and a horizontal segment that cross strictly inside both.
function perpendicularCrossing(vertical, horizontal) {
  return (
    vertical.startX > Math.min(horizontal.startX, horizontal.endX) + 1 &&
    vertical.startX < Math.max(horizontal.startX, horizontal.endX) - 1 &&
    horizontal.startY > Math.min(vertical.startY, vertical.endY) + 1 &&
    horizontal.startY < Math.max(vertical.startY, vertical.endY) - 1
  );
}

// Parallel wires closer than 10px read as one; collinear ones overlap outright.
function parallelPenalty(first, second, vertical) {
  const closeness = vertical
    ? Math.abs(first.startX - second.startX)
    : Math.abs(first.startY - second.startY);
  if (closeness >= 10) return 0;
  const [firstStart, firstEnd, secondStart, secondEnd] = vertical
    ? [first.startY, first.endY, second.startY, second.endY]
    : [first.startX, first.endX, second.startX, second.endX];
  const overlap =
    Math.min(Math.max(firstStart, firstEnd), Math.max(secondStart, secondEnd)) -
    Math.max(Math.min(firstStart, firstEnd), Math.min(secondStart, secondEnd));
  if (overlap <= 12) return 0;
  return closeness < 2 ? 2 : 1;
}

function segmentPairCrossings(first, second) {
  const firstVertical = isVertical(first),
    secondVertical = isVertical(second);
  if (firstVertical === secondVertical) return parallelPenalty(first, second, firstVertical);
  const [vertical, horizontal] = firstVertical ? [first, second] : [second, first];
  return perpendicularCrossing(vertical, horizontal) ? 1 : 0;
}

// Count wire-on-wire crossings and collinear overlaps between two routes.
function wireCrossings(first, second) {
  let count = 0;
  const secondSegments = wireSegments(second);
  for (const firstSegment of wireSegments(first)) {
    for (const secondSegment of secondSegments)
      count += segmentPairCrossings(firstSegment, secondSegment);
  }
  return count;
}

// Overlap of one segment with the borders of one group, where it reads as part of the boundary.
function borderOverlap(segment, group) {
  const vertical = isVertical(segment);
  const lines = vertical ? [group.l, group.r] : [group.t, group.b];
  const [low, high] = vertical ? [group.t, group.b] : [group.l, group.r];
  const [rangeStart, rangeEnd] = vertical
    ? [Math.min(segment.startY, segment.endY), Math.max(segment.startY, segment.endY)]
    : [Math.min(segment.startX, segment.endX), Math.max(segment.startX, segment.endX)];
  const position = vertical ? segment.startX : segment.startY;
  const overlap = Math.min(rangeEnd, high) - Math.max(rangeStart, low);
  return lines.some((line) => Math.abs(position - line) < 8) && overlap > 12 ? overlap : 0;
}

// Length of wire running along a group border, where it reads as part of the boundary.
function alongBorders(route, groups) {
  let count = 0;
  for (const segment of wireSegments(route)) {
    for (const group of groups) count += borderOverlap(segment, group);
  }
  return count;
}

// Outward unit normal and libavoid ConnDirFlags (up 1, down 2, left 4, right 8) per side.
const NORMAL = { t: [0, -1, 1], b: [0, 1, 2], l: [-1, 0, 4], r: [1, 0, 8] };
const STUB = 20;

function sidePoint(node, side, offset) {
  return side === "l" || side === "r"
    ? [side === "l" ? node.l : node.r, node.t + offset * (node.b - node.t)]
    : [node.l + offset * (node.r - node.l), side === "t" ? node.t : node.b];
}

// Pins are created on demand, one per distinct offset. libavoid routes centre to centre when a
// second pin shares a position with an existing pin, so shapes carry no default side pins.
function makeRouter(nodes, headers) {
  const router = new Avoid.Router(Avoid.RouterFlag.OrthogonalRouting.value);
  const routingParameter = Avoid.RoutingParameter,
    routingOption = Avoid.RoutingOption;
  router.setRoutingParameter(routingParameter.shapeBufferDistance, 18);
  router.setRoutingParameter(routingParameter.idealNudgingDistance, 14);
  router.setRoutingParameter(routingParameter.segmentPenalty, 40);
  // The outer search scores crossings. Native crossing minimization reroutes every
  // connector repeatedly inside every trial, making large diagrams take minutes.
  router.setRoutingParameter(routingParameter.crossingPenalty, 0);
  router.setRoutingOption(routingOption.nudgeOrthogonalSegmentsConnectedToShapes, true);
  router.setRoutingOption(routingOption.nudgeSharedPathsWithCommonEndPoint, true);
  const shapes = new Map();
  for (const node of nodes.filter((item) => !item.group)) {
    shapes.set(
      node.id,
      new Avoid.ShapeRef(
        router,
        new Avoid.Rectangle(new Avoid.Point(node.l, node.t), new Avoid.Point(node.r, node.b)),
      ),
    );
  }
  // Group titles are obstacles too, so wires never cross boundary labels.
  for (const header of headers)
    new Avoid.ShapeRef(
      router,
      new Avoid.Rectangle(new Avoid.Point(header.l, header.t), new Avoid.Point(header.r, header.b)),
    );
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const pins = new Map();
  let nextPin = 1;
  // Groups are boundaries, not obstacles: their ends start from a point just outside the
  // border; the perpendicular stub to the border is added after routing.
  const end = (id, side, offset) => {
    const node = byId.get(id);
    if (!shapes.has(id)) {
      const [pointX, pointY] = sidePoint(node, side, offset),
        [normalX, normalY] = NORMAL[side];
      return new Avoid.ConnEnd(new Avoid.Point(pointX + normalX * STUB, pointY + normalY * STUB));
    }
    const key = `${id}:${side}:${offset.toFixed(4)}`;
    if (!pins.has(key)) {
      const pin = nextPin++;
      const [pinX, pinY] =
        side === "l"
          ? [0, offset]
          : side === "r"
            ? [1, offset]
            : side === "t"
              ? [offset, 0]
              : [offset, 1];
      new Avoid.ShapeConnectionPin(
        shapes.get(id),
        pin,
        pinX,
        pinY,
        true,
        0,
        NORMAL[side][2],
      ).setExclusive(false);
      pins.set(key, pin);
    }
    return new Avoid.ConnEnd(shapes.get(id), pins.get(key));
  };
  const connect = (edge, [out, inn], [offOut, offIn]) => {
    const connector = new Avoid.ConnRef(
      router,
      end(edge.from, out, offOut),
      end(edge.to, inn, offIn),
    );
    connector.setHateCrossings(false);
    return connector;
  };
  return { router, connect, byId };
}

const nearlyEqual = (first, second) => Math.abs(first - second) < 0.5;

// Three points on one horizontal or vertical line: the middle one adds nothing.
function collinear(before, middle, after) {
  return (
    (nearlyEqual(before[0], middle[0]) && nearlyEqual(middle[0], after[0])) ||
    (nearlyEqual(before[1], middle[1]) && nearlyEqual(middle[1], after[1]))
  );
}

// Drop zero-length and collinear interior points.
function dropRedundantPoints(result) {
  const clean = [result[0]];
  for (let index = 1; index < result.length; index++) {
    const point = result[index],
      last = clean[clean.length - 1];
    if (nearlyEqual(point[0], last[0]) && nearlyEqual(point[1], last[1])) continue;
    if (clean.length >= 2 && collinear(clean[clean.length - 2], last, point)) clean.pop();
    clean.push(point);
  }
  return clean;
}

// Prepend/append the border stub for group ends so every wire meets its box at 90 degrees.
function addBorderStubs(route, edge, [out, inn], [offOut, offIn], byId) {
  const result = route.slice();
  const fromNode = byId.get(edge.from),
    toNode = byId.get(edge.to);
  if (fromNode.group) result.unshift(sidePoint(fromNode, out, offOut));
  if (toNode.group) result.push(sidePoint(toNode, inn, offIn));
  return result;
}

function finish(route, edge, sides, offsets, byId) {
  return dropRedundantPoints(addBorderStubs(route, edge, sides, offsets, byId));
}

function points(connector) {
  const line = connector.displayRoute();
  const result = [];
  for (let index = 0; index < line.size(); index++) {
    const point = line.at(index);
    result.push([Math.round(point.x * 10) / 10, Math.round(point.y * 10) / 10]);
  }
  return result;
}

const cost = (route) =>
  route
    .slice(1)
    .reduce(
      (sum, point, index) =>
        sum + Math.abs(point[0] - route[index][0]) + Math.abs(point[1] - route[index][1]),
      0,
    ) +
  200 * (route.length - 2);

// Ends sharing a side sit symmetrically about its centre, GAP px apart: an odd count puts the
// middle end on the centre, an even count straddles it. Ends are ordered by where the other box
// lies so neighbouring wires do not cross.
const GAP = 24;
function spread(edges, choices, byId) {
  const offsets = edges.map(() => [0.5, 0.5]);
  const ends = new Map();
  edges.forEach((edge, edgeIndex) => {
    for (const [endId, other, side, slot] of [
      [edge.from, edge.to, choices[edgeIndex][0], 0],
      [edge.to, edge.from, choices[edgeIndex][1], 1],
    ]) {
      const key = `${endId}:${side}`;
      if (!ends.has(key)) ends.set(key, []);
      const otherNode = byId.get(other),
        horizontal = side === "l" || side === "r";
      ends.get(key).push({
        edgeIndex,
        slot,
        node: byId.get(endId),
        side,
        aim: horizontal ? (otherNode.t + otherNode.b) / 2 : (otherNode.l + otherNode.r) / 2,
      });
    }
  });
  for (const list of ends.values()) {
    const { node, side } = list[0];
    const length = side === "l" || side === "r" ? node.b - node.t : node.r - node.l;
    const gap = Math.min(GAP / length, 0.8 / Math.max(1, list.length - 1));
    list.sort((first, second) => first.aim - second.aim || first.edgeIndex - second.edgeIndex);
    list.forEach((end, position) => {
      offsets[end.edgeIndex][end.slot] = 0.5 + (position - (list.length - 1) / 2) * gap;
    });
  }
  return offsets;
}

function layout(nodes, headers, edges, choices, byId) {
  const offsets = spread(edges, choices, byId);
  const { router, connect } = makeRouter(nodes, headers);
  // The search builds one router per candidate layout. WASM memory is capped at 2 GiB and
  // embind objects are never garbage collected, so free each router (and the shapes,
  // pins and connectors it owns) once its routes are copied out.
  try {
    const connectors = edges.map((edge, edgeIndex) =>
      connect(edge, choices[edgeIndex], offsets[edgeIndex]),
    );
    router.processTransaction();
    return connectors.map((connector, edgeIndex) =>
      finish(points(connector), edges[edgeIndex], choices[edgeIndex], offsets[edgeIndex], byId),
    );
  } finally {
    router.delete();
  }
}

// Whole-layout score: length and bends, sides used in both directions, wire crossings, and hard
// failures (decor crossings, wires through nodes, ends not at 90 degrees) priced out of reach.
function score(measured, routes, choices) {
  const { edges } = measured;
  let total = routes.reduce((sum, route) => sum + cost(route), 0);
  const directions = new Map();
  edges.forEach((edge, edgeIndex) => {
    for (const [key, direction] of [
      [`${edge.from}:${choices[edgeIndex][0]}`, "out"],
      [`${edge.to}:${choices[edgeIndex][1]}`, "in"],
    ]) {
      directions.set(key, (directions.get(key) || new Set()).add(direction));
    }
  });
  for (const set of directions.values()) if (set.size > 1) total += 150;
  // Each extra end on a crowded side costs a little, so wires spread over free sides.
  const counts = new Map();
  edges.forEach((edge, edgeIndex) => {
    for (const key of [
      `${edge.from}:${choices[edgeIndex][0]}`,
      `${edge.to}:${choices[edgeIndex][1]}`,
    ])
      counts.set(key, (counts.get(key) || 0) + 1);
  });
  for (const ends of counts.values()) total += 100 * (ends - 1);
  for (let first = 0; first < routes.length; first++)
    for (let second = first + 1; second < routes.length; second++)
      total += 900 * wireCrossings(routes[first], routes[second]);
  total += 4 * routes.reduce((sum, route) => sum + alongBorders(route, measured.groups), 0);
  total += 5000 * overDecor(measured, routes).length;
  total +=
    50000 *
    (throughNodes(measured, routes).length + perpendicular(measured, routes, choices).length);
  return total;
}

// Deterministic cap on full layout evaluations per diagram (never wall-clock based). Once spent,
// unseen layouts score Infinity, so the search keeps the best layout found so far.
const MAX_EVALS = Number.parseInt(process.env.PR_ARCHITECTURE_MAX_EVALS || "", 10) || 100;

// Memoised layout + score per side-choice vector.
function createEvaluator(measured, byId) {
  const { nodes, headers, edges } = measured;
  const seen = new Map();
  let evals = 0;
  return (choices) => {
    const key = JSON.stringify(choices);
    if (!seen.has(key)) {
      if (evals >= MAX_EVALS && evals > 0) return [Infinity, null];
      evals++;
      const routes = layout(nodes, headers, edges, choices, byId);
      seen.set(key, [score(measured, routes, choices), routes]);
    }
    return seen.get(key);
  };
}

// Try every alternative side pair for one edge; adopt each that scores better. Mutates state.
function improveEdge(state, edgeIndex, options, evaluate) {
  let improved = false;
  for (const sides of options[edgeIndex]) {
    if (sides === state.choices[edgeIndex]) continue;
    const trial = state.choices.map((current, position) =>
      position === edgeIndex ? sides : current,
    );
    const [trialScore, trialRoutes] = evaluate(trial);
    if (trialScore < state.score - 1) {
      Object.assign(state, { score: trialScore, choices: trial, routes: trialRoutes });
      improved = true;
    }
  }
  return improved;
}

function climb(start, options, evaluate) {
  const [startScore, startRoutes] = evaluate(start);
  const state = { score: startScore, choices: start, routes: startRoutes };
  for (let pass = 0, improved = true; improved && pass < 4; pass++) {
    improved = false;
    for (let edgeIndex = 0; edgeIndex < options.length; edgeIndex++) {
      if (improveEdge(state, edgeIndex, options, evaluate)) improved = true;
    }
  }
  return state;
}

// Start from each edge's preferred sides, then hill-climb: move one edge at a time to another
// side pair whenever the whole layout scores better.
function route(measured) {
  const { nodes, edges } = measured;
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const options = edges.map((edge) => candidates(byId.get(edge.from), byId.get(edge.to)));
  const evaluate = createEvaluator(measured, byId);
  // Hill-climb from the preferred sides, then from a few seeded shakes of the best layout so far,
  // which escapes local minima where two wires must move together.
  let seed = 7;
  const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  let top = climb(
    options.map((list) => list[0]),
    options,
    evaluate,
  );
  for (let restart = 0; restart < 3 && top.score > 0; restart++) {
    const shaken = top.choices.map((current, edgeIndex) =>
      random() < 0.4
        ? options[edgeIndex][Math.floor(random() * Math.min(6, options[edgeIndex].length))]
        : current,
    );
    const found = climb(shaken, options, evaluate);
    if (found.score < top.score) top = found;
  }
  const { score: best, routes, choices } = top;
  if (process.env.PR_ARCH_DEBUG) {
    console.error(
      JSON.stringify({
        best,
        choices,
        borders: routes.map((wire) => alongBorders(wire, measured.groups)),
        routes,
      }),
    );
  }
  return { routes, choices };
}

// No wire may cross a group title, status pill, or step badge.
function overDecor({ headers, decor, edges }, routes) {
  return routes.flatMap((wire, edgeIndex) =>
    crossings(wire, edges[edgeIndex], headers, decor)
      ? [
          `wire ${edges[edgeIndex].from} to ${edges[edgeIndex].to} crosses a group title, status pill, or step badge; rearrange items`,
        ]
      : [],
  );
}

// Every wire must leave and enter its box perpendicular to the side it touches.
function perpendicular({ nodes, edges }, routes, choices) {
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const problems = [];
  routes.forEach((wire, edgeIndex) => {
    const checks = [
      [edges[edgeIndex].from, choices[edgeIndex][0], wire[0], wire[1]],
      [edges[edgeIndex].to, choices[edgeIndex][1], wire[wire.length - 1], wire[wire.length - 2]],
    ];
    for (const [endpointId, side, tip, next] of checks) {
      const node = byId.get(endpointId),
        horizontal = side === "l" || side === "r";
      const onSide = horizontal
        ? Math.abs(tip[0] - (side === "l" ? node.l : node.r)) < 1
        : Math.abs(tip[1] - (side === "t" ? node.t : node.b)) < 1;
      const square = horizontal
        ? Math.abs(tip[1] - next[1]) < 0.5
        : Math.abs(tip[0] - next[0]) < 0.5;
      if (!onSide || !square)
        problems.push(
          `wire ${edges[edgeIndex].from} to ${edges[edgeIndex].to} does not meet "${endpointId}" at 90 degrees`,
        );
    }
  });
  return problems;
}

// Wires may touch a node border only at their own ends; any segment inside a node box is a layout error.
function throughNodes({ nodes, edges }, routes) {
  const boxes = nodes.filter((node) => !node.group);
  const problems = [];
  routes.forEach((wire, edgeIndex) => {
    for (const segment of wireSegments(wire)) {
      const bounds = boundsOf(segment);
      const hit = boxes.find(
        (node) =>
          bounds.r > node.l + 2 &&
          bounds.l < node.r - 2 &&
          bounds.b > node.t + 2 &&
          bounds.t < node.b - 2,
      );
      if (hit) {
        problems.push(
          `wire ${edges[edgeIndex].from} to ${edges[edgeIndex].to} runs through node "${hit.id}"; rearrange items`,
        );
        break;
      }
    }
  });
  return problems;
}

const [, , ...jobs] = process.argv;
const browser = await chromium.launch();
const results = {};
try {
  for (const job of jobs) {
    const [html, png] = job.split("::");
    const context = await browser.newContext({
      deviceScaleFactor: 2,
      viewport: { width: 2400, height: 1400 },
    });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", (error) => errors.push(String(error)));
    await page.goto(pathToFileURL(html).href);
    await page.waitForFunction(() => window.__ready, null, { timeout: 15000 });
    const measured = await page.evaluate(() => window.__measure());
    const { routes, choices } = route(measured);
    const report = await page.evaluate((drawn) => window.__draw(drawn), routes);
    await page.locator("#diagram").screenshot({ path: png, animations: "disabled" });
    results[html] = {
      ...report,
      problems: [
        ...errors,
        ...report.problems,
        ...throughNodes(measured, routes),
        ...perpendicular(measured, routes, choices),
        ...overDecor(measured, routes),
      ],
    };
    await context.close();
  }
} finally {
  await browser.close();
}
process.stdout.write(JSON.stringify(results));
