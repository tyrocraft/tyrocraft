// The edits behind the Create page's canvas and node forms, on a parsed workflow definition
// (changed in place). No DOM, so they run in Node too (the tests do).
"use strict";

(function (root) {
  // Node ID lists a container edits, by node type
  const MEMBER_LISTS = {
    group: { label: "Members (group_nodes)", get: (n) => n.group_nodes, set: (n, v) => { n.group_nodes = v; } },
    loop: {
      label: "Loop body (loop_config.loop_body)",
      get: (n) => n.loop_config?.loop_body,
      set: (n, v) => { n.loop_config = { ...(n.loop_config || {}), loop_body: v }; },
    },
    aggregator: {
      label: "Sources (aggregation_config.source_nodes)",
      get: (n) => n.aggregation_config?.source_nodes,
      set: (n, v) => { n.aggregation_config = { ...(n.aggregation_config || {}), source_nodes: v }; },
    },
  };

  const nodeOf = (definition, id) => definition.nodes.find((node) => node && node.node_id === id);

  // base, or base_2, base_3, ...: the first that no node has
  function uniqueId(definition, base) {
    const taken = new Set(definition.nodes.map((node) => node && node.node_id));
    if (!taken.has(base)) return base;
    let number = 2;
    while (taken.has(`${base}_${number}`)) number += 1;
    return `${base}_${number}`;
  }

  // Adds a node of a type from its template (node_templates.json), depending on after if given.
  // Returns its ID (<type>_1, <type>_2, ...).
  function addNode(definition, type, template, after = null) {
    let number = 1;
    while (nodeOf(definition, `${type}_${number}`)) number += 1;
    const id = `${type}_${number}`;
    const node = { node_id: id, name: id, ...structuredClone(template) };
    if (after !== null && nodeOf(definition, after)) node.dependencies = [after];
    definition.nodes.push(node);
    return id;
  }

  // Makes node to depend on node from. Returns why it can't (nothing changed), or null.
  // A cycle is left for validation to report.
  function connect(definition, from, to) {
    if (from === to) return "A step can't depend on itself";
    const target = nodeOf(definition, to);
    if (!nodeOf(definition, from) || !target) return "No such step";
    const dependencies = Array.isArray(target.dependencies) ? target.dependencies : [];
    if (dependencies.includes(from)) return `'${to}' already depends on '${from}'`;
    target.dependencies = [...dependencies, from];
    return null;
  }

  // Makes node id depend on the nodes that a mapping entry reads: but for itself and the steps
  // of a loop around it, which it can read without. Returns whether that added any.
  function connectReads(definition, mapping, id) {
    const paths = [];
    if ("value" in mapping) changeTemplates(mapping.value, (path) => { paths.push(path); return path; });
    else paths.push(String(mapping.from ?? ""));
    const body = new Set(definition.nodes.filter((node) => node?.node_type === "loop" && isInside(definition, id, node.node_id))
      .flatMap((node) => node.loop_config?.loop_body || []));
    const roots = new Set(paths.map((path) => path.split(".")[0]).filter((root) => !body.has(root)));
    return [...roots].filter((root) => connect(definition, root, id) === null).length > 0;
  }

  // Whether node id is in a container, directly or in one inside it
  function isInside(definition, id, container) {
    const seen = new Set();
    for (let outer = containerOf(definition, id); outer !== null && !seen.has(outer); outer = containerOf(definition, outer)) {
      if (outer === container) return true;
      seen.add(outer);
    }
    return false;
  }

  // Where a schema is kept that isn't inline: its name (as GET api/schemas/{name} takes it) and,
  // for a reference, the part of it (#/$defs/order); null: inline, or not given
  function schemaPlace(source) {
    const [file, part = ""] = String((source?.source_type === "file" ? source.file_path
      : source?.source_type === "reference" ? source.reference : null) ?? "").split("#");
    return file ? { name: file.replace(/\.json$/, ""), part } : null;
  }

  // The names of the schemas that the workflow's input and its nodes keep in files
  function schemaNames(definition) {
    const sources = [definition.workflow_input?.schema, ...definition.nodes.filter(Boolean).flatMap((node) => {
      const config = node.agent_component || node.tool_config || node.function_config;
      return [config?.input_schema, config?.output_schema];
    })];
    return [...new Set(sources.map(schemaPlace).filter(Boolean).map(({ name }) => name))];
  }

  // A schema source's schema, if it is inline or among schemas (resolved, by name)
  function schemaOf(source, schemas) {
    const place = schemaPlace(source);
    if (!place) return source?.inline;
    return place.part.split("/").slice(1).reduce((at, key) => at?.[key], schemas[place.name]);
  }

  // The inputs a node takes: its tool's parameters (tools: GET api/tools), else the fields of
  // its input schema; the required ones first
  function inputNames(node, tools = [], schemas = {}) {
    if (node.node_type === "tool") {
      const tool = tools.find(({ tool_id: id }) => id === `${node.tool_config?.server}/${node.tool_config?.tool}`);
      return [...new Set([...(tool?.required_parameters || []), ...(tool?.parameters || [])])];
    }
    const schema = schemaOf(node.agent_component?.input_schema, schemas);
    const names = Object.keys(schema?.properties || {});
    const required = Array.isArray(schema?.required) ? schema.required : [];
    return [...names.filter((name) => required.includes(name)), ...names.filter((name) => !required.includes(name))];
  }

  // Removes to's dependency on from. Returns whether there was one.
  function disconnect(definition, from, to) {
    const target = nodeOf(definition, to);
    if (!target || !Array.isArray(target.dependencies) || !target.dependencies.includes(from)) return false;
    target.dependencies = target.dependencies.filter((id) => id !== from);
    return true;
  }

  // A copy of a node right after it, with a new ID (<id>_copy) and the same dependencies;
  // nothing refers to the copy yet. Returns its ID.
  function duplicateNode(definition, id) {
    const at = definition.nodes.findIndex((node) => node && node.node_id === id);
    if (at < 0) return null;
    const copy = structuredClone(definition.nodes[at]);
    copy.node_id = uniqueId(definition, `${id}_copy`);
    if (typeof copy.name === "string") copy.name = `${copy.name} (copy)`;
    definition.nodes.splice(at + 1, 0, copy);
    return copy.node_id;
  }

  // Drops the nodes that keep refuses from what a human node's actions approve (approves)
  function keepApproved(node, keep) {
    for (const action of node.human_config?.actions || []) {
      if (!Array.isArray(action.approves)) continue;
      action.approves = action.approves.filter(keep);
      if (!action.approves.length) delete action.approves;
    }
  }

  // Copies a node from another workflow: its ID kept, or made unique; depending on after (if
  // given) or nothing; member lists, branch targets, consumed_by and its fallback emptied of
  // node IDs the definition doesn't have. Schema and prompt sources and mappings are copied as they are.
  // Returns its ID.
  function copyNode(definition, node, after = null) {
    const copy = structuredClone(node);
    const has = (id) => Boolean(nodeOf(definition, id));
    copy.node_id = uniqueId(definition, String(node.node_id));
    copy.dependencies = after !== null && has(after) ? [after] : [];
    const members = MEMBER_LISTS[copy.node_type];
    if (members && Array.isArray(members.get(copy))) members.set(copy, members.get(copy).filter(has));
    const conditional = copy.conditional_config;
    if (conditional) {
      for (const key of ["if_true", "if_false"]) if (conditional[key] && !has(conditional[key])) conditional[key] = "";
    }
    const switchConfig = copy.switch_config;
    if (switchConfig) {
      for (const [key, target] of Object.entries(switchConfig.cases || {})) if (!has(target)) delete switchConfig.cases[key];
      if (switchConfig.default && !has(switchConfig.default)) switchConfig.default = "";
      const checked = switchConfig.control?.cases || {};
      for (const [key, target] of Object.entries(checked)) if (!has(target)) delete checked[key];
    }
    if (Array.isArray(copy.output_mapping?.consumed_by)) {
      copy.output_mapping.consumed_by = copy.output_mapping.consumed_by.filter(has);
    }
    keepApproved(copy, has);
    if (copy.error_handling?.fallback_node && !has(copy.error_handling.fallback_node)) {
      delete copy.error_handling.fallback_node;
    }
    definition.nodes.push(copy);
    return copy.node_id;
  }

  // Changes the paths of the ${...} templates in a fixed value (not \${, a literal ${)
  function changeTemplates(value, change) {
    if (typeof value === "string") {
      return value.replace(/\\\$\{|\$\{([^}]*)\}/g, (found, path) => (path === undefined ? found : `\${${change(path)}}`));
    }
    if (Array.isArray(value)) return value.map((item) => changeTemplates(item, change));
    if (value && typeof value === "object") {
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, changeTemplates(item, change)]));
    }
    return value;
  }

  // A fixed value as the text of a field: JSON, but a text without its quotes unless it would
  // then be read as something else ("5"); parseValue reads it back
  function valueText(value) {
    return typeof value === "string" && parseValue(value) === value ? value : JSON.stringify(value);
  }
  function parseValue(text) {
    try { return JSON.parse(text); } catch { return text; }
  }

  // An input mapping entry in one line: the path it copies, with its transform, or its fixed value
  function mappingText(mapping) {
    if (!mapping || typeof mapping !== "object") return String(mapping);
    const source = "value" in mapping ? JSON.stringify(mapping.value) : mapping.from ?? JSON.stringify(mapping);
    return mapping.transform ? `${source} (${mapping.transform})` : source;
  }

  // The entry with a fixed value in place of the path it copies, or the other way round: a path
  // becomes its template, and a value that is only a template its path
  function switchMapping(mapping) {
    const { from, value, ...rest } = mapping;
    if (from !== undefined) return { value: `\${${from}}`, ...rest };
    const path = typeof value === "string" ? /^\$\{([^}]*)\}$/.exec(value)?.[1] : null;
    return { from: path || "workflow_input", ...rest };
  }

  // Paths that node id could read: the workflow input, the item of the loops around it and the
  // other nodes' outputs, each with the fields that an inline schema declares
  function sourcePaths(definition, id, schemas = {}) {
    const fields = (path, source) => [path, ...Object.keys(schemaOf(source, schemas)?.properties || {}).map((name) => `${path}.${name}`)];
    const paths = fields("workflow_input", definition.workflow_input?.schema);
    for (let inner = id, seen = new Set(); inner !== null && !seen.has(inner); inner = containerOf(definition, inner)) {
      seen.add(inner);
      if (inner !== id && nodeOf(definition, inner).node_type === "loop") paths.push(`${inner}_current_item.output`);
    }
    for (const node of definition.nodes) {
      if (!node || !node.node_id || node.node_id === id) continue;
      paths.push(...fields(`${node.node_id}.output`, (node.agent_component || node.tool_config || node.function_config)?.output_schema));
    }
    return paths;
  }

  // Renames a node and every reference to it: dependencies, member lists, branch targets,
  // fallbacks, approved calls, and paths that start with the node ID (input mappings, also in the templates of
  // fixed values, conditions, switch fields)
  function renameNode(definition, from, to) {
    const swap = (id) => (id === from ? to : id);
    const swapList = (list) => (Array.isArray(list) ? list.map(swap) : list);
    const path = new RegExp(`(^|[^\\w.])${from.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?=\\.)`, "g");
    const swapPath = (text) => (typeof text === "string" ? text.replace(path, `$1${to}`) : text);
    const fallback = (handling) => {
      if (handling && typeof handling === "object" && handling.fallback_node === from) handling.fallback_node = to;
    };
    fallback(definition.global_config?.default_error_handling);
    for (const node of definition.nodes) {
      if (node.node_id === from) node.node_id = to;
      node.dependencies = swapList(node.dependencies);
      node.group_nodes = swapList(node.group_nodes);
      if (node.loop_config) {
        node.loop_config.loop_body = swapList(node.loop_config.loop_body);
        node.loop_config.iterate_over = swapPath(node.loop_config.iterate_over);
      }
      for (const action of node.human_config?.actions || []) if (action.approves) action.approves = swapList(action.approves);
      if (node.aggregation_config) node.aggregation_config.source_nodes = swapList(node.aggregation_config.source_nodes);
      const conditional = node.conditional_config;
      if (conditional) {
        conditional.if_true = swap(conditional.if_true);
        conditional.if_false = swap(conditional.if_false);
        conditional.condition = swapPath(conditional.condition);
        if (conditional.control) conditional.control.condition = swapPath(conditional.control.condition);
      }
      const switchConfig = node.switch_config;
      if (switchConfig) {
        for (const cases of [switchConfig.cases, switchConfig.control?.cases]) {
          for (const key of Object.keys(cases || {})) cases[key] = swap(cases[key]);
        }
        switchConfig.default = swap(switchConfig.default);
        switchConfig.switch_field = swapPath(switchConfig.switch_field);
      }
      fallback(node.error_handling);
      for (const mapping of Object.values(node.input_mapping || {})) {
        if (mapping && typeof mapping === "object") {
          if ("from" in mapping) mapping.from = swapPath(mapping.from);
          if ("value" in mapping) mapping.value = changeTemplates(mapping.value, swapPath);
        }
        else if (typeof mapping === "string") node.input_mapping = Object.fromEntries(
          Object.entries(node.input_mapping).map(([k, v]) => [k, swapPath(v)]));
      }
    }
  }

  // Removes a node and the dependencies and member-list entries naming it (branch targets
  // are left for validation to report, since a branch needs some node)
  function removeNode(definition, id) {
    definition.nodes = definition.nodes.filter((node) => node.node_id !== id);
    const without = (list) => (Array.isArray(list) ? list.filter((item) => item !== id) : list);
    for (const node of definition.nodes) {
      node.dependencies = without(node.dependencies);
      keepApproved(node, (other) => other !== id);
      const members = MEMBER_LISTS[node.node_type];
      if (members && Array.isArray(members.get(node))) members.set(node, without(members.get(node)));
    }
  }

  // Containers whose members are drawn inside them (and run by them)
  const CONTAINERS = ["group", "loop"];
  const membersOf = (node) => (CONTAINERS.includes(node?.node_type) && Array.isArray(MEMBER_LISTS[node.node_type].get(node))
    ? MEMBER_LISTS[node.node_type].get(node) : []);

  // The group or loop that lists node id as a member (the first, as the graph draws it), or null
  function containerOf(definition, id) {
    return definition.nodes.find((node) => membersOf(node).includes(id))?.node_id ?? null;
  }

  // Takes a node out of every group or loop that lists it. Returns whether one did.
  function moveOut(definition, id) {
    let found = false;
    for (const node of definition.nodes) {
      if (!membersOf(node).includes(id)) continue;
      MEMBER_LISTS[node.node_type].set(node, membersOf(node).filter((member) => member !== id));
      found = true;
    }
    return found;
  }

  // Makes a node the last member of a group or loop, taking it out of any other one first, and
  // drops dependencies between the two (the container runs it). Returns why it can't (nothing
  // changed), or null. A containment cycle is left for validation.
  function moveInto(definition, id, container) {
    const target = nodeOf(definition, container);
    if (!nodeOf(definition, id) || !target) return "No such step";
    if (!CONTAINERS.includes(target.node_type)) return `'${container}' is not a group or loop`;
    if (id === container) return "A step can't contain itself";
    if (membersOf(target).includes(id)) return `'${id}' is already in '${container}'`;
    moveOut(definition, id);
    MEMBER_LISTS[target.node_type].set(target, [...membersOf(target), id]);
    disconnect(definition, container, id);
    disconnect(definition, id, container);
    return null;
  }

  // The dependency a graph edge (of the API's graph) draws: {from, to} node IDs, or null for
  // other edges (from the start, between a box's members, to an end, branches, fallbacks)
  function dependencyOf(graph, definition, edge) {
    if (edge.kind !== "sequence") return null;
    const byId = new Map(graph.nodes.map((element) => [element.id, element]));
    const from = byId.get(edge.source)?.node_id;
    const to = byId.get(edge.target)?.node_id;
    if (from == null || to == null || from === to || byId.get(edge.target).kind === "end") return null;
    const dependencies = nodeOf(definition, to)?.dependencies;
    return Array.isArray(dependencies) && dependencies.includes(from) ? { from, to } : null;
  }

  // global_config.memory with the schema's defaults filled in. control_share has none: null, as
  // the engine chooses it then
  const MEMORY_DEFAULTS = {
    enabled: true, max_injected: 5, workflow_scope: false, retire_after: 30, control_share: null, learn_from_people: false, improve: true,
  };
  const memoryOf = (definition) => ({ ...MEMORY_DEFAULTS, ...definition.global_config?.memory });

  // Writes changes (e.g. {enabled, max_injected}) into global_config.memory
  function setMemory(definition, changes) {
    const config = definition.global_config ?? (definition.global_config = {});
    config.memory = { ...config.memory, ...changes };
    return config.memory;
  }

  // Switches a memory setting for which 0 means off (max_injected, retire_after, control_share).
  // Its value stays in switched_off meanwhile; without one, on takes the default (null: no entry),
  // as it does if fresh
  function switchMemory(definition, key, on, fresh = false) {
    const memory = memoryOf(definition);
    const { [key]: last, ...others } = memory.switched_off ?? {};
    if (!on && (memory[key] || last)) others[key] = memory[key] || last;
    const written = setMemory(definition, { [key]: on ? (!fresh && (memory[key] || last)) || MEMORY_DEFAULTS[key] : 0, switched_off: others });
    if (!Object.keys(others).length) delete written.switched_off;
    if (written[key] === null) delete written[key];
    return written;
  }

  // Where validation errors point: {nodes: Map node ID -> its errors, pairs: Set of "a b" for the
  // neighbouring nodes of a reported cycle "a -> b -> a" (both orders; dependencies or containment)}
  function problems(errors, ids) {
    const nodes = new Map();
    const pairs = new Set();
    const escape = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    for (const error of errors) {
      for (const id of ids) {
        if (!new RegExp(`(^|[^\\w])${escape(id)}([^\\w]|$)`).test(error)) continue;
        if (!nodes.has(id)) nodes.set(id, []);
        nodes.get(id).push(error);
      }
      const cycle = /(?:dependency detected|in a cycle): ([^(]*)/i.exec(error);
      const chain = cycle ? cycle[1].split(" -> ").map((s) => s.trim()) : [];
      for (let i = 1; i < chain.length; i++) {
        pairs.add(`${chain[i - 1]} ${chain[i]}`);
        pairs.add(`${chain[i]} ${chain[i - 1]}`);
      }
    }
    return { nodes, pairs };
  }

  const api = {
    MEMBER_LISTS, CONTAINERS, containerOf, moveInto, moveOut, uniqueId, addNode, copyNode, connect, disconnect, duplicateNode, renameNode, removeNode, dependencyOf, problems, memoryOf, setMemory, switchMemory,
    valueText, parseValue, mappingText, switchMapping, sourcePaths, connectReads, inputNames, schemaNames,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.WorkflowEdit = api;
})(this);
