// Workflow graphs as SVG: lays out and draws the graph of agent_framework.visualization.to_graph
// (schemas/workflow_graph_schema.json). No dependencies; layout() needs no DOM, so it runs in Node too.
"use strict";

(function (root) {
  const CHAR_WIDTH = 7.2; // estimate of a 13px system-ui character, when no measure is given
  const TASK_HEIGHT = 36;
  const TASK_PADDING = 14;
  const TASK_MIN_WIDTH = 80;
  const EVENT_SIZE = 28;
  const GATEWAY_SIZE = 40;
  const GATEWAY_LABEL_GAP = 6;
  const RANK_GAP = 44; // between layers
  const NODE_GAP = 24; // between neighbours in a layer
  const BOX_PADDING = 16;
  const BOX_LABEL = 20; // room for a box's label above its contents
  const DUMMY_WIDTH = 8; // a long edge's bend point, kept clear of nodes
  const MARGIN = 8;
  // The markers of tasks and boxes, drawn as the icon (icons.js) of the node's type
  const MARKER_ICONS = { "💬": "task", "👤": "human", "↻": "loop", "Σ": "aggregator", "ƒ": "function", "⚒": "tool", "⧉": "workflow" };
  const MARK_SIZE = 14;
  const MARK_GAP = 6;
  const GATEWAYS = new Set(["exclusive_gateway", "parallel_split", "parallel_join"]);
  const EDGE_STATUSES = ["succeeded", "rejected"]; // edge.status: data passed, input rejected

  // Tasks and boxes show their marker before the label (gateways inside the diamond): its width with the gap
  function markWidth(element) {
    return MARKER_ICONS[element.marker] ? MARK_SIZE + MARK_GAP : 0;
  }

  // The marker's icon, its left edge at x and centred on y
  function mark(element, x, y) {
    if (!markWidth(element)) return null;
    return drawIcon(svg("svg", { class: "mark", x, y: y - MARK_SIZE / 2, width: MARK_SIZE, height: MARK_SIZE }),
      MARKER_ICONS[element.marker]);
  }

  const estimate = (s) => Math.ceil(s.length * CHAR_WIDTH);

  function leafSize(element, measure) {
    if (element.kind === "start" || element.kind === "end") return { w: EVENT_SIZE, h: EVENT_SIZE };
    if (GATEWAYS.has(element.kind)) {
      // The label sits right of the diamond; the same room on the left keeps the diamond centred
      const label = element.label ? measure(element.label) + GATEWAY_LABEL_GAP : 0;
      return { w: GATEWAY_SIZE + 2 * label, h: GATEWAY_SIZE };
    }
    return { w: Math.max(TASK_MIN_WIDTH, markWidth(element) + measure(element.label) + 2 * TASK_PADDING), h: TASK_HEIGHT };
  }

  // Positions for a graph: {width, height, nodes: Map id -> {x, y, w, h, element}, edges: [{edge, points, back}]}.
  // A box is laid out on its own first, then placed in its parent as one block. Within a box (and at
  // the top) nodes are layered: ranked by longest path (ignoring edges that close a cycle), long edges
  // bent through points in the layers they cross, layers ordered by barycenter, then x by neighbours.
  function layout(graph, measure = estimate) {
    const byId = new Map(graph.nodes.map((element) => [element.id, element]));
    const chains = new Map(); // id -> [its outermost box, ..., the element itself]
    for (const element of graph.nodes) {
      const chain = [];
      const seen = new Set();
      for (let id = element.id; id !== null && byId.has(id) && !seen.has(id); id = byId.get(id).parent) {
        seen.add(id);
        chain.unshift(id);
      }
      chains.set(element.id, chain);
    }
    const children = new Map([["", []]]); // box id ("" for the top) -> its elements, in drawing order
    for (const element of graph.nodes) {
      const chain = chains.get(element.id);
      const parent = chain.length > 1 ? chain[chain.length - 2] : "";
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(element.id);
    }

    const local = new Map(); // id -> {x, y, w, h} relative to its container's content
    const bends = new Map(); // edge index -> {container, points} relative to that container's content
    const sizes = new Map(); // id -> {w, h}

    function layoutContainer(container) {
      const depth = container === "" ? 0 : chains.get(container).length;
      const items = children.get(container) || [];
      for (const id of items) {
        const element = byId.get(id);
        if (element.kind === "box") {
          const inner = layoutContainer(id);
          const label = markWidth(element) + measure(element.label) + 2 * TASK_PADDING;
          sizes.set(id, {
            w: Math.max(inner.w + 2 * BOX_PADDING, label),
            h: inner.h + 2 * BOX_PADDING + BOX_LABEL,
          });
        } else {
          sizes.set(id, leafSize(element, measure));
        }
      }
      if (!items.length) return { w: 0, h: 0 };

      // The edges of this level: those whose endpoints lie in different items of this container
      const inside = (id) => {
        const chain = chains.get(id);
        if (!chain || chain.length <= depth) return null;
        return depth === 0 || chain[depth - 1] === container ? chain[depth] : null;
      };
      const levelEdges = [];
      graph.edges.forEach((edge, index) => {
        const source = inside(edge.source);
        const target = inside(edge.target);
        if (source !== null && target !== null && source !== target) levelEdges.push({ index, source, target });
      });

      // Ranks: longest path over the edges that close no cycle (found by depth-first search)
      const out = new Map(items.map((id) => [id, []]));
      for (const edge of levelEdges) out.get(edge.source).push(edge);
      const state = new Map(); // 1: on the stack, 2: done
      const backEdges = new Set();
      const visit = (id) => {
        state.set(id, 1);
        for (const edge of out.get(id)) {
          const next = state.get(edge.target);
          if (next === 1) backEdges.add(edge);
          else if (next === undefined) visit(edge.target);
        }
        state.set(id, 2);
      };
      for (const id of items) if (!state.has(id)) visit(id);
      const forward = levelEdges.filter((edge) => !backEdges.has(edge));
      const rank = new Map(items.map((id) => [id, 0]));
      const indegree = new Map(items.map((id) => [id, 0]));
      for (const edge of forward) indegree.set(edge.target, indegree.get(edge.target) + 1);
      const queue = items.filter((id) => indegree.get(id) === 0);
      while (queue.length) {
        const id = queue.shift();
        for (const edge of out.get(id)) {
          if (backEdges.has(edge)) continue;
          rank.set(edge.target, Math.max(rank.get(edge.target), rank.get(id) + 1));
          indegree.set(edge.target, indegree.get(edge.target) - 1);
          if (indegree.get(edge.target) === 0) queue.push(edge.target);
        }
      }

      // Layers, with a bend point (dummy) wherever a forward edge crosses a layer
      const layerCount = Math.max(...rank.values()) + 1;
      const layers = Array.from({ length: layerCount }, () => []);
      for (const id of items) layers[rank.get(id)].push(id);
      const width = new Map(items.map((id) => [id, sizes.get(id).w]));
      const segments = []; // [upper, lower] between adjacent layers
      const dummies = new Map(); // edge index -> dummy keys, top to bottom
      for (const edge of levelEdges) {
        const from = rank.get(edge.source);
        const to = rank.get(edge.target);
        if (to <= from) continue; // drawn beside the nodes, not through the layers
        let previous = edge.source;
        const keys = [];
        for (let r = from + 1; r < to; r++) {
          const key = `\u0000${edge.index}:${r}`;
          layers[r].push(key);
          width.set(key, DUMMY_WIDTH);
          keys.push(key);
          segments.push([previous, key]);
          previous = key;
        }
        segments.push([previous, edge.target]);
        dummies.set(edge.index, keys);
      }
      const up = new Map();
      const down = new Map();
      for (const [a, b] of segments) {
        if (!down.has(a)) down.set(a, []);
        if (!up.has(b)) up.set(b, []);
        down.get(a).push(b);
        up.get(b).push(a);
      }

      // Order: barycenter sweeps, keeping the order with the fewest crossings
      const position = new Map();
      const index = () => layers.forEach((layer) => layer.forEach((key, i) => position.set(key, i)));
      const crossings = () => {
        let count = 0;
        for (let i = 0; i < segments.length; i++) {
          for (let j = i + 1; j < segments.length; j++) {
            const [a, b] = segments[i];
            const [c, d] = segments[j];
            if (layerOf.get(a) !== layerOf.get(c)) continue;
            const top = position.get(a) - position.get(c);
            const bottom = position.get(b) - position.get(d);
            if (top * bottom < 0) count++;
          }
        }
        return count;
      };
      const layerOf = new Map();
      layers.forEach((layer, r) => layer.forEach((key) => layerOf.set(key, r)));
      index();
      let best = layers.map((layer) => [...layer]);
      let fewest = crossings();
      for (let sweep = 0; sweep < 8 && fewest > 0; sweep++) {
        const downward = sweep % 2 === 0;
        const order = downward ? layers.keys() : [...layers.keys()].reverse();
        for (const r of order) {
          const neighbours = downward ? up : down;
          const value = new Map(layers[r].map((key) => {
            const near = neighbours.get(key) || [];
            const center = near.length
              ? near.reduce((sum, other) => sum + position.get(other), 0) / near.length
              : position.get(key);
            return [key, center];
          }));
          layers[r].sort((a, b) => value.get(a) - value.get(b));
          layers[r].forEach((key, i) => position.set(key, i));
        }
        const count = crossings();
        if (count < fewest) {
          fewest = count;
          best = layers.map((layer) => [...layer]);
        }
      }
      best.forEach((layer, r) => { layers[r] = layer; });
      index();

      // x: pack each layer, then pull nodes towards their neighbours, keeping order and gaps
      const x = new Map();
      for (const layer of layers) {
        let left = 0;
        for (const key of layer) {
          x.set(key, left + width.get(key) / 2);
          left += width.get(key) + NODE_GAP;
        }
        const shift = (left - NODE_GAP) / 2;
        for (const key of layer) x.set(key, x.get(key) - shift);
      }
      const place = (layer, neighbours) => {
        const desired = layer.map((key) => {
          const near = neighbours.get(key) || [];
          return near.length ? near.reduce((sum, other) => sum + x.get(other), 0) / near.length : null;
        });
        const centers = layer.map((key, i) => (desired[i] === null ? x.get(key) : desired[i]));
        for (let i = 1; i < layer.length; i++) {
          const gap = (width.get(layer[i - 1]) + width.get(layer[i])) / 2 + NODE_GAP;
          centers[i] = Math.max(centers[i], centers[i - 1] + gap);
        }
        const pulled = desired.map((d, i) => (d === null ? null : d - centers[i])).filter((d) => d !== null);
        const shift = pulled.length ? pulled.reduce((a, b) => a + b, 0) / pulled.length : 0;
        layer.forEach((key, i) => x.set(key, centers[i] + shift));
      };
      for (let pass = 0; pass < 4; pass++) {
        for (let r = 1; r < layers.length; r++) place(layers[r], up);
        for (let r = layers.length - 2; r >= 0; r--) place(layers[r], down);
      }

      // y: each layer as tall as its tallest node; nodes centred in their layer
      const heights = layers.map((layer) => Math.max(0, ...layer.map((key) => (sizes.get(key) || { h: 0 }).h)));
      const centersY = [];
      let top = 0;
      for (const h of heights) {
        centersY.push(top + h / 2);
        top += h + RANK_GAP;
      }
      let minX = Infinity;
      let maxX = -Infinity;
      for (const [key, center] of x) {
        minX = Math.min(minX, center - width.get(key) / 2);
        maxX = Math.max(maxX, center + width.get(key) / 2);
      }
      for (const id of items) {
        const { w, h } = sizes.get(id);
        local.set(id, { x: x.get(id) - w / 2 - minX, y: centersY[rank.get(id)] - h / 2, w, h });
      }
      for (const [edgeIndex, keys] of dummies) {
        bends.set(edgeIndex, {
          container,
          points: keys.map((key) => ({ x: x.get(key) - minX, y: centersY[layerOf.get(key)] })),
        });
      }
      return { w: maxX - minX, h: top - RANK_GAP };
    }

    const size = layoutContainer("");

    // Absolute positions: each box's contents start inside its padding, below its label
    const nodes = new Map();
    const origins = new Map([["", { x: MARGIN, y: MARGIN }]]);
    const place = (container) => {
      const origin = origins.get(container);
      for (const id of children.get(container) || []) {
        const box = local.get(id);
        nodes.set(id, { x: origin.x + box.x, y: origin.y + box.y, w: box.w, h: box.h, element: byId.get(id) });
        if (children.has(id)) {
          const inner = layoutInnerWidth(id);
          origins.set(id, {
            x: origin.x + box.x + (box.w - inner) / 2,
            y: origin.y + box.y + BOX_PADDING + BOX_LABEL,
          });
          place(id);
        }
      }
    };
    // Width of a box's contents (a box may be wider for its label: contents are centred)
    const layoutInnerWidth = (id) => {
      let right = 0;
      for (const child of children.get(id)) right = Math.max(right, local.get(child).x + local.get(child).w);
      return right;
    };
    place("");

    const edges = graph.edges.map((edge, index) => {
      const source = nodes.get(edge.source);
      const target = nodes.get(edge.target);
      if (!source || !target) return null;
      const bend = bends.get(index);
      const origin = bend ? origins.get(bend.container) : null;
      const middle = bend ? bend.points.map((p) => ({ x: origin.x + p.x, y: origin.y + p.y })) : [];
      const back = target.y < source.y + source.h && !middle.length;
      const points = back
        ? [{ x: source.x + source.w, y: source.y + source.h / 2 }, { x: target.x + target.w, y: target.y + target.h / 2 }]
        : [
          { x: source.x + source.w / 2, y: source.y + source.h },
          ...middle,
          { x: target.x + target.w / 2, y: target.y },
        ];
      return { edge, points, back, index };
    }).filter(Boolean);

    return { width: size.w + 2 * MARGIN, height: size.h + 2 * MARGIN, nodes, edges };
  }

  // ------------------------------------------------------------------ SVG
  const SVG = "http://www.w3.org/2000/svg";
  let graphCount = 0;

  function svg(tag, attrs = {}, ...children) {
    const node = document.createElementNS(SVG, tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value !== null && value !== undefined) node.setAttribute(key, value);
    }
    for (const child of children) {
      if (child !== null && child !== undefined) node.append(child instanceof Node ? child : String(child));
    }
    return node;
  }

  // A path through points: vertical curves for edges down, a loop beside the nodes for edges back up
  function pathOf({ points, back }) {
    if (back) {
      const [a, b] = points;
      const reach = 30 + Math.abs(a.y - b.y) / 6;
      return `M${a.x},${a.y} C${a.x + reach},${a.y} ${b.x + reach},${b.y} ${b.x},${b.y}`;
    }
    let d = `M${points[0].x},${points[0].y}`;
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1];
      const b = points[i];
      const bend = (b.y - a.y) / 2;
      d += ` C${a.x},${a.y + bend} ${b.x},${b.y - bend} ${b.x},${b.y}`;
    }
    return d;
  }

  // describe(nodeId): optional extra tooltip lines for a workflow node (e.g. its executions)
  function tooltip(element, describe) {
    const kind = element.kind.replace("_", " ");
    const name = element.node_id ?? "start";
    const head = element.status ? `${name} · ${kind} · ${element.status.replace("_", " ")}` : `${name} · ${kind}`;
    const more = describe && element.node_id !== null ? describe(element.node_id) : null;
    return more ? `${head}\n${more}` : head;
  }

  function nodeClass(element) {
    return ["node", element.kind.replace("_", "-"), element.status ? `status-${element.status}` : null]
      .filter(Boolean).join(" ");
  }

  function edgeClass(edge) {
    return `edge ${edge.kind} status-${edge.status || "none"}`;
  }

  function shape(element, box, describe, measure) {
    const cx = box.x + box.w / 2;
    const cy = box.y + box.h / 2;
    const group = svg("g", { class: nodeClass(element), "data-id": element.id, "data-node-id": element.node_id },
      svg("title", {}, tooltip(element, describe)));
    if (element.node_id !== null && element.kind !== "end") {
      // A workflow node: focusable, so it can be selected with the keyboard too
      group.setAttribute("tabindex", "0");
      group.setAttribute("role", "button");
      group.setAttribute("aria-label", tooltip(element, describe));
    }
    if (element.kind === "start" || element.kind === "end") {
      group.append(svg("circle", { cx, cy, r: box.h / 2 }));
    } else if (GATEWAYS.has(element.kind)) {
      const r = GATEWAY_SIZE / 2;
      group.append(
        svg("polygon", { points: `${cx},${cy - r} ${cx + r},${cy} ${cx},${cy + r} ${cx - r},${cy}` }),
        svg("text", { x: cx, y: cy, class: "marker" }, element.marker),
        element.label ? svg("text", { x: cx + r + GATEWAY_LABEL_GAP, y: cy, class: "side" }, element.label) : null);
    } else if (element.kind === "box") {
      group.append(
        svg("rect", { x: box.x, y: box.y, width: box.w, height: box.h, rx: 8 }),
        mark(element, box.x + 10, box.y + 14) ?? "",
        svg("text", { x: box.x + 10 + markWidth(element), y: box.y + 14, class: "side" }, element.label));
    } else {
      group.append(
        svg("rect", { x: box.x, y: box.y, width: box.w, height: box.h, rx: 10 }),
        mark(element, cx - (markWidth(element) + measure(element.label)) / 2, cy) ?? "",
        svg("text", { x: cx + markWidth(element) / 2, y: cy }, element.label));
    }
    return group;
  }

  // Measures label widths with the font the graph is drawn in
  function canvasMeasure() {
    const context = document.createElement("canvas").getContext("2d");
    if (!context) return estimate;
    const style = getComputedStyle(document.documentElement);
    context.font = `500 ${style.getPropertyValue("--text-s") || "13px"} ${style.fontFamily || "system-ui, sans-serif"}`;
    return (s) => Math.ceil(context.measureText(s).width);
  }

  // The graph as an <svg> element (its size is the layout's; scale it with CSS or its viewBox).
  // options.describe(nodeId): extra tooltip lines for a workflow node.
  function render(graph, options = {}) {
    const { describe } = options;
    const measure = canvasMeasure();
    const placed = layout(graph, measure);
    const arrow = `graph-arrow-${graphCount++}`;
    // One arrowhead per edge status (an arrowhead can't take its edge's colour everywhere)
    const markers = ["none", ...EDGE_STATUSES].map((status) => svg("marker", {
      id: `${arrow}-${status}`, class: `arrow status-${status}`, viewBox: "0 0 10 10", refX: 9, refY: 5,
      markerWidth: 7, markerHeight: 7, markerUnits: "userSpaceOnUse", orient: "auto-start-reverse",
    }, svg("path", { d: "M0,0 L10,5 L0,10 z" })));
    const root = svg("svg", {
      class: "graph",
      viewBox: `0 0 ${placed.width} ${placed.height}`,
      width: placed.width,
      height: placed.height,
      role: "group",
      "aria-label": "Workflow graph",
      "data-arrow": arrow,
    }, svg("defs", {}, ...markers));

    const boxes = svg("g", { class: "boxes" });
    const lines = svg("g", { class: "edges" });
    const shapes = svg("g", { class: "nodes" });
    const labels = svg("g", { class: "edge-labels" });
    for (const [, box] of placed.nodes) {
      (box.element.kind === "box" ? boxes : shapes).append(shape(box.element, box, describe, measure));
    }
    // Coloured edges (data passed, input rejected) are drawn over the others
    const rank = (routed) => (routed.edge.status ? 1 : 0);
    for (const routed of [...placed.edges].sort((a, b) => rank(a) - rank(b))) {
      const { edge, points, index } = routed;
      lines.append(svg("path", {
        class: edgeClass(edge), d: pathOf(routed), "marker-end": `url(#${arrow}-${edge.status || "none"})`,
        "data-index": index, "data-source": edge.source, "data-target": edge.target,
      }));
      if (edge.label) {
        const [a, b] = points;
        const at = routed.back ? { x: (a.x + b.x) / 2 + 30, y: (a.y + b.y) / 2 } : { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
        labels.append(svg("text", { x: at.x, y: at.y, class: `edge-label ${edge.kind}`, "data-index": index }, edge.label));
      }
    }
    root.append(boxes, lines, shapes, labels);
    return root;
  }

  // Whether two graphs differ only in status (so a drawing of one can show the other with update())
  function sameShape(a, b) {
    const shapeOf = (graph) => JSON.stringify([
      graph.nodes.map(({ status, ...rest }) => rest),
      graph.edges.map(({ status, ...rest }) => rest),
    ]);
    return shapeOf(a) === shapeOf(b);
  }

  // Sets the classes render() gives (base), keeping the others (e.g. "selected") but no old status
  function setClass(target, base) {
    const own = new Set(base.split(" "));
    const kept = [...target.classList].filter((name) => !own.has(name) && !name.startsWith("status-"));
    target.setAttribute("class", [base, ...kept].join(" "));
  }

  // Shows graph's statuses in a drawing of a graph of the same shape (see sameShape), keeping
  // everything else (zoom, focus, other classes such as a selection) as it is
  function update(drawing, graph, options = {}) {
    const { describe } = options;
    const arrow = drawing.dataset.arrow;
    for (const element of graph.nodes) {
      const group = drawing.querySelector(`g.node[data-id="${CSS.escape(element.id)}"]`);
      if (!group) continue;
      setClass(group, nodeClass(element));
      group.querySelector("title").textContent = tooltip(element, describe);
      if (group.hasAttribute("aria-label")) group.setAttribute("aria-label", tooltip(element, describe));
    }
    const lines = drawing.querySelector("g.edges");
    const paths = [...lines.querySelectorAll("path.edge")];
    for (const path of paths) {
      const edge = graph.edges[Number(path.dataset.index)];
      setClass(path, edgeClass(edge));
      path.setAttribute("marker-end", `url(#${arrow}-${edge.status || "none"})`);
    }
    // Coloured edges over the others, as render() draws them
    const coloured = (path) => (graph.edges[Number(path.dataset.index)].status ? 1 : 0);
    lines.append(...paths.sort((a, b) => coloured(a) - coloured(b)));
  }

  // The elements and edges connected to element id: everything upstream and downstream of it
  // (and of the members of a box). Returns {ids: Set of element ids, edges: Set of edge indices}.
  function related(graph, id) {
    const start = new Set([id]);
    let grew = true;
    while (grew) { // a box's members, nested boxes too
      grew = false;
      for (const element of graph.nodes) {
        if (element.parent !== null && start.has(element.parent) && !start.has(element.id)) {
          start.add(element.id);
          grew = true;
        }
      }
    }
    const ids = new Set(start);
    const edges = new Set();
    for (const [from, to] of [["source", "target"], ["target", "source"]]) { // downstream, then upstream
      const queue = [...start];
      const seen = new Set(start);
      while (queue.length) {
        const current = queue.shift();
        graph.edges.forEach((edge, index) => {
          if (edge[from] !== current) return;
          edges.add(index);
          ids.add(edge[to]);
          if (!seen.has(edge[to])) {
            seen.add(edge[to]);
            queue.push(edge[to]);
          }
        });
      }
    }
    return { ids, edges };
  }

  const api = { layout, render, update, related, sameShape };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.WorkflowGraph = api;
})(this);
