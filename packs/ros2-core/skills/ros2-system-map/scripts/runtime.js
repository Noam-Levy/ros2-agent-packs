
// Runtime layer. viewer.js runs first, so this part holds functions only.

function snapshotLabel() {
  return `<span class="observed">observed ${escape(graph.runtime.captured_at)}</span>`;
}

function observedBoxes() {
  return graph.runtime.nodes.map(node => ({...node, observed: true, starts: true, conditions: [], loops: []}));
}

function runtimeScene() {
  const boxes = observedBoxes().filter(node => !node.infrastructure);
  const items = graph.runtime.endpoints.filter(item => item.drawn);
  return {...makeScene(null, boxes, items, graph.runtime.connections), layer: 'runtime'};
}

/** A launch view and the observed graph in one scene. Findings keep the layer that they come from. */
function overlayScene(view) {
  const comparison = graph.runtime.comparisons[view.id], base = launchScene(view);
  const compared = new Map(comparison.nodes.map(item => [item.node, item]));
  const alone = new Map(comparison.alone.map(item => [item.id, item.state]));
  const owners = new Map(comparison.nodes.filter(item => item.state === 'matched').map(item => [item.observed, item.node]));
  const boxes = [...[...base.nodes.values()].map(node => ({...node, compared: compared.get(node.id)})),
    ...observedBoxes().filter(node => alone.has(node.id)).map(node => ({...node, state: alone.get(node.id)}))];
  const items = [...base.endpoints, ...graph.runtime.endpoints.filter(item => (comparison.states[item.id] ?? 'both') !== 'both')
    .map(item => ({...item, node: owners.get(item.node) ?? item.node}))].map(item => ({...item, state: comparison.states[item.id]}));
  const mark = (connection, layer) => (connection?.findings ?? []).map(item => ({...item, layer}));
  const connections = comparison.connections.map(item => {
    const written = item.static === null ? null : view.connections[item.static];
    return {...item, conditional: written?.conditional, findings: [...mark(written, 'in source'),
      ...item.observed.flatMap(index => mark(graph.runtime.connections[index], 'at runtime'))]};
  });
  return {...makeScene(view, boxes, items, connections), layer: 'both', comparison};
}

function layerMark(state) {
  const text = {source: 'not observed', runtime: 'runtime only', unknown: 'cannot be compared'}[state];
  return text ? ` <span class="warn">${text}</span>` : '';
}

function stateTexts() {
  return {different: 'Different', source: 'Only in source, not observed',
  runtime: 'Only at runtime, not found in source', unknown: 'Cannot be compared'};
}

function observedById(id) {
  return graph.runtime?.nodes.find(node => node.id === id);
}

function observedLink(node) {
  return select('observed', node.id, node.name) + (node.count > 1 ? ` <small>${node.count} nodes with this name</small>` : '');
}

function comparedValue(setting, value) {
  return code(typeof value === 'number' && setting !== 'depth' ? `${value} s` : value);
}

// Overview

function overviewRuntime() {
  const {runtime} = graph;
  if (!runtime) return '';
  const {environment, discovery} = runtime;
  const shown = value => value === null ? '<span class="warn">unknown</span>' : code(value);
  const facts = `<h3>Runtime snapshot</h3><dl><dt>Captured</dt><dd>${code(runtime.captured_at)}</dd>
    <dt>ROS distribution</dt><dd>${shown(environment.ros_distro)}</dd><dt>Middleware</dt><dd>${shown(environment.rmw)}</dd>
    <dt>Domain id</dt><dd>${code(environment.domain_id)}</dd>
    <dt>Discovery</dt><dd>${discovery.settled ? `No change for ${discovery.quiet} s, after ${discovery.waited} s in total. A node that was not discovered in this time is missing.`
      : `<span class="warn">not settled</span> The graph still changed after ${discovery.waited} s, so the snapshot can be incomplete.`}</dd></dl>`;
  if (!scene.layer) return (scene.launch ? '<p>This is the static layer. Choose “Both” under Layer to compare this launch view with the snapshot.</p>'
    : '<p>This is the static layer. Observed nodes are compared with a launch view, because source code alone does not give final names.</p>') + viewMatches() + facts;
  return (scene.layer === 'both' ? overlayNodes() : observedNodes()) + infrastructure() + facts;
}

/** The launch views that have observed nodes, so that the reader can find the one that was running. */
function viewMatches() {
  const found = Object.entries(graph.runtime.comparisons).map(([id, {nodes}]) =>
    ({id, matched: nodes.filter(item => item.state === 'matched').length, all: nodes.filter(item => item.state !== 'off').length}));
  if (!found.length) return '<p>The source has no launch file, so no observed node can be compared.</p>';
  const some = found.filter(item => item.matched).sort((a, b) => b.matched - a.matched || a.all - b.all);
  return section('Launch views with observed nodes', some.map(({id, matched, all}) =>
    `${showView(id, id, 'both')} <small>${matched} of ${all} nodes observed</small>`))
    || '<p>No observed node has the final name of a node in a launch view.</p>';
}

function folded(text, items) {
  return items.length ? `<details><summary>${text}</summary>${list(items)}</details>` : '';
}

function observedNodes() {
  return '<p>This layer shows only what was observed. Nothing here comes from source.</p>'
    + section('Observed nodes', [...scene.nodes.values()].map(observedLink)) + viewMatches();
}

function overlayNodes() {
  const {nodes: compared, alone} = scene.comparison;
  const differences = item => item.endpoints.filter(entry => ['different', 'source', 'runtime'].includes(entry.state)).length;
  const of = test => compared.filter(test).map(item => {
    const count = differences(item);
    return launchedLink(scene.nodes.get(item.node)) + (count ? ` <small>${counted(count, 'difference')}</small>` : '')
      + (item.note ? `<div class="meta">${escape(item.note)}</div>` : '');
  });
  const matched = item => item.state === 'matched';
  const observed = state => alone.filter(item => item.state === state).map(item => observedLink(scene.nodes.get(item.id)));
  const unresolved = compared.filter(item => scene.nodes.get(item.node).name === null).length;
  return '<p>A node is in both layers only when the full names are equal.</p>'
    + section('Observed, with differences', of(item => matched(item) && differences(item)))
    + section('Expected but not observed', of(item => item.state === 'source'))
    + section('Runtime only', observed('runtime'))
    + (observed('runtime').length && unresolved ? `<p>${counted(unresolved, 'node')} of this launch view ${unresolved === 1 ? 'has' : 'have'} an unresolved name.
      A runtime-only node can be one of them.</p>` : '')
    + section('Cannot be compared', [...of(item => item.state === 'unknown'), ...observed('unknown')])
    + section('Observed, no difference', of(item => matched(item) && !differences(item)))
    + section('Not started by default, not observed', of(item => item.state === 'off'));
}

/** What ROS adds to the graph without a line in the code of a node. It is no difference, but it is counted. */
function infrastructure() {
  const {runtime} = graph, nodes = runtime.nodes.filter(node => node.infrastructure), items = runtime.endpoints.filter(item => item.infrastructure);
  const reasons = [...new Set(items.map(item => item.infrastructure))].sort().map(reason =>
    `${escape(title(reason))}: ${items.filter(item => item.infrastructure === reason).length}`);
  return folded(`${counted(nodes.length, 'node')} of ROS tools, not on the canvas`, nodes.map(node => `${observedLink(node)} <small>${escape(node.infrastructure)}</small>`))
    + folded(`${counted(items.length, 'endpoint')} that ROS adds, on the canvas only when a project node uses the same name`, reasons)
    + folded(`${counted(runtime.unattributed.length, 'observed endpoint')} without a known node`, runtime.unattributed.map(item => endpointItem(item, observedName)));
}

// Observed node

function observedName(item) {
  return scene.channels.has(channelKey(item)) ? select('channel', channelKey(item), item.name) : code(item.name);
}

function observedState(node) {
  const several = node.count > 1 ? `<div class="finding warn">${node.count} running nodes have this name. ROS cannot tell them apart:
    the topics are those of all of them, the services and actions are those of only one.</div>` : '';
  const state = scene.nodes.get(node.id)?.state;
  const text = {runtime: 'Runtime only: no node of this launch view has this full name.',
    unknown: 'Cannot be compared: several nodes of this launch view have this full name.'}[state];
  return `<p>${snapshotLabel()}</p>${several}${text ? `<div class="finding warn">${text}</div>` : ''}`
    + (node.infrastructure ? `<p>Made by ROS or its tools: ${escape(node.infrastructure)}.</p>` : '');
}

function observedEndpoints(node) {
  const own = graph.runtime.endpoints.filter(item => item.node === node.id);
  const items = test => own.filter(test).map(item => endpointItem(item, observedName));
  const added = items(item => item.infrastructure);
  return (section('Endpoints', items(item => !item.infrastructure)) || '<p>No endpoints of its own were observed.</p>')
    + folded(`${counted(added.length, 'endpoint')} that ROS adds`, added);
}

function observedMatches(node) {
  const found = Object.entries(graph.runtime.comparisons).filter(([, {nodes}]) => nodes.some(item => item.observed === node.id && item.state === 'matched'));
  return section('Launch views with this name', found.map(([id]) => showView(id, id, 'both')));
}

// Launched node and connection in the overlay

function endpointComparison(entry) {
  const byKey = id => scene.endpoints.find(item => item.id === id) ?? graph.runtime.endpoints.find(item => item.id === id);
  const side = (name, ids) => ids.map(id => `${name}: ${placeOf(byKey(id))}`);
  const lines = [...side('In source', entry.source), ...side('At runtime', entry.observed)];
  if (entry.note) lines.push(`${escape(title(entry.note))}.`);
  if (entry.not_compared.length) lines.push(`Not compared, because one side does not give the value: ${escape(entry.not_compared.join(', ').replaceAll('_', ' '))}`);
  const values = (setting, found) => found.map(value => comparedValue(setting, value)).join(' or ');
  const label = entry.name === null ? unresolvedText({expression: byKey(entry.source[0]).expression}) : observedName(entry);
  const rows = entry.differences.map(item => `<tr><th scope="row">${escape(item.setting.replaceAll('_', ' '))}</th>
    <td>${values(item.setting, item.source)}</td><td>${values(item.setting, item.observed)}</td></tr>`).join('');
  return `${chip(entry)} ${label}<div class="meta">${lines.join('<br>')}</div>`
    + (rows && `<table class="settings"><tr><th scope="col">Setting</th><th scope="col">In source</th><th scope="col">At runtime</th></tr>${rows}</table>`);
}

function launchedComparison(node) {
  const item = node.compared;
  if (!item) return '';
  const seen = observedById(item.observed);
  const texts = {matched: `Observed: a running node has this full name. ${snapshotLabel()}${item.note ? `<br>${escape(title(item.note))}.` : ''}`, source: `Not observed in the snapshot. ${snapshotLabel()}`,
    unknown: `Cannot be compared: ${escape(item.note)}.`, off: item.note ? `Not compared: ${escape(item.note)}.` : 'Not observed, as the default arguments predict.'};
  const state = `<h3>Compared with the snapshot</h3><div class="finding${item.state === 'matched' ? '' : ' warn'}">${texts[item.state]}</div>`
    + (seen?.count > 1 ? observedState(seen) : '');
  const entries = (name, text) => section(text, item.endpoints.filter(entry => entry.state === name).map(endpointComparison));
  return state + Object.entries(stateTexts()).map(([name, text]) => entries(name, text)).join('')
    + folded(`${item.endpoints.filter(entry => entry.state === 'same').length} the same in both layers`,
      item.endpoints.filter(entry => entry.state === 'same').map(endpointComparison));
}

function connectionLayers(link) {
  if (scene.layer !== 'both') return '';
  const text = {both: 'In both layers.', source: 'Only in source: at least one endpoint was not observed.',
    runtime: 'Only at runtime: the launch view does not have this connection.',
    unknown: 'Cannot be compared: the map does not know the final name or the source of an end.'}[link.state];
  const changed = [link.from, link.to].filter(item => scene.nodes.get(item.node).compared?.endpoints
    .some(entry => entry.state === 'different' && entry.source.includes(item.id)));
  return `<div class="finding${link.state === 'both' ? '' : ' warn'}">${text}</div>`
    + changed.map(item => `<div class="finding warn">The ${escape(item.role)} is different at runtime. See ${launchedLink(scene.nodes.get(item.node))}</div>`).join('');
}

/** The observed side of a connection that is also in source. */
function connectionObserved(link) {
  if (scene.layer !== 'both' || link.static === null) return '';
  return link.observed.map(index => graph.runtime.connections[index]).map(({source: from, target: to}) => {
    const ends = [from, to].map(id => graph.runtime.endpoints.find(item => item.id === id));
    return `<h3>At runtime</h3>${list(ends.map(item => endpointItem(item, end => code(observedById(end.node).name))))}`
      + ends.filter(item => item.qos).map(qosSettings).join('');
  }).join('');
}

// Layer control

function hasOverlay(id) {
  return Boolean(graph.runtime?.comparisons[id]);
}

function updateLayers(id) {
  for (const input of document.querySelectorAll('[name=layer]')) {
    input.checked = input.value === layer;
    if (input.value === 'both') input.disabled = !hasOverlay(id);
  }
  for (const item of document.querySelectorAll('.overlay')) item.hidden = layer !== 'both';
  // The observed graph is the same for each view.
  if (byId('view')) byId('view').disabled = layer === 'runtime';
}
