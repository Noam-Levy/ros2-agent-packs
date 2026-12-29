'use strict';
const graph = JSON.parse(document.getElementById('graph-data').textContent);
const byId = id => document.getElementById(id);
const canvas = byId('canvas'), stage = byId('stage'), details = byId('details');
const search = byId('search'), results = byId('results');

// Graph lookups

const nodes = new Map(graph.nodes.map(node => [node.id, node]));
const endpoints = new Map(graph.endpoints.map(endpoint => [endpoint.id, endpoint]));
for (const item of [...graph.runtime?.endpoints ?? [], ...graph.runtime?.unattributed ?? []]) item.observed = true;
const launchViews = new Map((graph.launch_views ?? []).map(view => [view.id, view]));

// Relative names connect in the root namespace, as in the graph. A private name stays private.
const fullName = name => name.startsWith('~') ? name : '/' + name.replace(/^\/+/, '');
const channelKey = item => `${item.kind} ${fullName(item.name)}`;

/** What the canvas shows: the source, or the nodes that one launch file starts. */
function makeScene(launch, boxes, items, connections) {
  const byKey = new Map(items.map(item => [item.id, item]));
  const links = connections.map((connection, index) =>
    ({...connection, index, from: byKey.get(connection.source), to: byKey.get(connection.target)}));
  // A channel is one topic, service or action with all its endpoints.
  const channels = new Map();
  const channelOf = item => {
    const key = channelKey(item);
    if (!channels.has(key)) channels.set(key, {kind: item.kind, name: fullName(item.name), endpoints: [], links: []});
    return channels.get(key);
  };
  for (const item of items) if (item.name !== null) channelOf(item).endpoints.push(item);
  for (const link of links) channelOf(link).links.push(link);
  return {launch, nodes: new Map(boxes.map(node => [node.id, node])), endpoints: items, links, channels};
}

function launchScene(view) {
  const boxes = view.nodes.map(node => ({...node, inPackage: node.package, package: nodes.get(node.implementation)?.package ?? node.package?.value}));
  // An endpoint of a launched node has the evidence, interface and QoS of its endpoint in source.
  return makeScene(view, boxes, view.endpoints.map(item => ({...endpoints.get(item.source), written: endpoints.get(item.source), ...item})),
    view.connections);
}

const sourceScene = makeScene(null, graph.nodes, [...graph.endpoints, ...graph.unattributed], graph.connections);
let scene = sourceScene, layer = 'static';

/** The boxes on the canvas that run a node implementation. */
const boxesOf = id => scene !== sourceScene ? [...scene.nodes.values()].filter(node => node.implementation === id).map(node => node.id) : [id];

const instances = new Map((graph.instances ?? []).map(instance => [instance.id, instance]));
const launchFiles = new Map((graph.launch_files ?? []).map(file => [file.id, file]));
const symbols = new Map((graph.symbols ?? []).map(symbol => [symbol.id, symbol]));
const externals = new Map((graph.external_packages ?? []).map(item => [item.name, item]));
const fileOf = symbol => symbol.id.split('::')[0];
const callers = new Map(), members = new Map(), sourceFiles = new Map();
function addTo(map, key, value) {
  if (map.has(key)) map.get(key).push(value);
  else map.set(key, [value]);
}
for (const symbol of symbols.values()) {
  symbol.calls.forEach(id => addTo(callers, id, symbol));
  if (symbol.parent) addTo(members, symbol.parent, symbol);
  addTo(sourceFiles, fileOf(symbol), symbol);
}

// HTML parts for the details panel

const escape = value => String(value).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const title = text => text.charAt(0).toUpperCase() + text.slice(1);
const counted = (number, one, many = `${one}s`) => `${number} ${number === 1 ? one : many}`;
// Long names and paths may break after a separator.
const breakable = value => escape(value).replace(/\/|::/g, '$&<wbr>');
const code = value => `<code>${breakable(value)}</code>`;
const select = (kind, key, text) =>
  `<button type="button" class="link" data-select="${kind}" data-key="${escape(key)}">${escape(text)}</button>`;
const list = items => `<ul>${items.map(item => `<li>${item}</li>`).join('')}</ul>`;
const section = (heading, items) => items.length ? `<h3>${escape(heading)} <small>${items.length}</small></h3>${list(items)}` : '';
const chip = item => `<span class="chip ${kindClass(item.kind)}">${escape(item.kind)} ${escape(item.role)}</span>`;
const kindClass = kind => `kind-${['topic', 'service', 'action'].includes(kind) ? kind : 'other'}`;

/** A link to another site. The page itself loads nothing from it. */
const outside = (url, html) => /^https?:\/\//i.test(url)
  ? `<a class="source" href="${escape(url)}" target="_blank" rel="noopener noreferrer">${html}</a>` : html;

function source({path, line, url}) {
  if (url) return outside(url, `${breakable(path)}:${escape(line)}`);
  const href = path.split('/').map(encodeURIComponent).join('/');
  return `<a class="source" href="${href}#L${escape(line)}">${breakable(path)}:${escape(line)}</a>`;
}

// The graph names the file of a node only when its package has more nodes with that name.
const nodeName = node => node.file ? `${node.name} (${node.file})` : node.name;

function endpointName(item) {
  if (item.name === null) return `<span class="warn">unresolved</span> ${code(item.expression ?? item.name_expression)}`;
  if (item.observed) return observedName(item) + layerMark(item.state);
  // A name in source is not a name in a launch view.
  if (scene !== sourceScene && !item.written) return code(item.name);
  return select('channel', channelKey(item), item.name) + layerMark(item.state);
}

function endpointNode(item) {
  if (item.written || item.observed) return launchedLink(scene.nodes.get(item.node)) + layerMark(item.state);
  return item.node ? select('node', item.node, item.node) : '<span class="warn">no known node</span>';
}

const placeOf = item => item.observed ? snapshotLabel() : source(item.evidence);

function endpointItem(item, subject) {
  const type = item.interface ? code(item.interface) : 'unknown type';
  return `${chip(item)} ${subject(item)}<div class="meta">${type}<br>${placeOf(item)}</div>`;
}

// Details panel: a section is a function from the entity to HTML, or to '' when it has nothing to show.

const views = {
  overview: {
    find: () => graph,
    title: () => scene.layer === 'runtime' ? ['Runtime layer', 'Observed nodes']
      : scene.launch ? [scene.layer ? 'Launch view and runtime' : 'Launch view', scene.launch.id] : ['Map', 'Overview'],
    sections: [overviewCounts, overviewChanges, overviewRuntime, overviewFindings, overviewLaunch, overviewRevision, overviewPackages],
  },
  changes: {
    find: () => graph.comparison,
    title: () => ['Map', 'Changes'],
    sections: [changesIntroduction, changesByGroup],
  },
  change: {
    find: index => graph.comparison?.changes[index],
    title: change => [title(change.entity), change.name],
    sections: [changeState, changeParts, changeImpact],
  },
  launched: {
    find: id => scene.launch ? scene.nodes.get(id) : undefined,
    title: node => ['Launched node', launchedName(node)],
    sections: [launchedState, launchedComparison, launchedSource, launchedEndpoints],
  },
  observed: {
    find: observedById,
    title: node => ['Observed node', node.name],
    sections: [observedState, observedEndpoints, observedMatches],
  },
  unattributed: {
    find: () => graph,
    title: () => ['Not placed on the canvas', 'Endpoints without a known node'],
    sections: [unattributedEndpoints],
  },
  package: {
    find: name => graph.packages.includes(name) || externals.has(name) ? name : undefined,
    title: name => [externals.has(name) ? 'External package' : 'Package', name],
    sections: [externalSource, externalVersions, externalUses, packageNodes],
  },
  external: {
    find: () => graph,
    title: () => ['Map', 'External packages'],
    sections: [externalIndex, externalUnresolved, externalRepositories],
  },
  node: {
    find: id => nodes.get(id),
    title: node => ['Node', nodeName(node)],
    sections: [nodeDescription, nodeImplementation, nodeEndpoints, nodeInstances, nodeCode],
  },
  launch: {
    find: () => graph,
    title: () => ['Map', 'Launch files'],
    sections: [launchIndex],
  },
  'launch-file': {
    find: id => launchFiles.get(id),
    title: file => ['Launch file', file.id],
    sections: [launchFileView, launchFileInstances, launchFileIncludes, launchFileArguments, launchFileUnresolved, launchFileUsers],
  },
  instance: {
    find: id => instances.get(id),
    title: instance => [`Node instance (${instance.kind})`, instanceName(instance)],
    sections: [instanceSource, instanceImplementation, instanceCircumstances, configuration, instanceLaunch],
  },
  code: {
    find: () => graph,
    title: () => ['Map', 'Code'],
    sections: [codeIndex],
  },
  'source-file': {
    find: path => sourceFiles.has(path) ? path : undefined,
    title: path => ['Source file', path],
    sections: [sourceFileSymbols],
  },
  symbol: {
    find: id => symbols.get(id),
    title: symbol => [title(symbol.kind), symbol.name],
    sections: [symbolDescription, symbolSource, symbolBases, symbolMembers, symbolCalls, symbolCallers, symbolUnresolved],
  },
  channel: {
    find: key => scene.channels.get(key),
    title: channel => [title(channel.kind), channel.name],
    sections: [channelNote, channelEndpoints, channelConnections],
  },
  connection: {
    find: index => scene.links[index],
    title: link => [`${title(link.kind)} connection`, link.name],
    sections: [connectionLayers, connectionState, connectionFindings, connectionEnds, connectionInterface, connectionQos, connectionObserved],
  },
};

const countList = counts =>
  `<dl class="counts">${counts.map(([name, count]) => `<div><dt>${name}</dt><dd>${count}</dd></div>`).join('')}</dl>`;

function overviewCounts() {
  const off = [...scene.nodes.values()].filter(node => node.starts === false).length;
  const counts = [['nodes', scene.nodes.size - off], ['connections', scene.links.length]];
  if (scene.layer) return countList(counts);
  if (!scene.launch) counts.unshift(['packages', graph.packages.length]);
  return `${countList(counts)}
    ${scene.launch ? '<p>The nodes that this launch file starts, with their final names. The view uses the default of each launch argument.'
      + `${off ? ` With these defaults, ${counted(off, 'more node')} ${off === 1 ? 'does' : 'do'} not start.` : ''}</p>`
    : launchViews.size ? '<p>The canvas shows the node implementations in source. Choose a launch file under “View” to see what it starts.</p>' : ''}
    <p>Select a node or connection on the canvas, or search. A missing connection means that the source did not
    establish it. It can still exist at runtime.</p>`;
}

function overviewPackages() {
  if (scene !== sourceScene) return '';
  const count = name => counted(graph.nodes.filter(node => node.package === name).length, 'node');
  return section('Packages', graph.packages.map(name => `${select('package', name, name)} <small>${count(name)}</small>`));
}

function unattributedEndpoints() {
  return section('Endpoints', graph.unattributed.map(item => endpointItem(item, endpointName)));
}

function packageNodes(name) {
  const members = graph.nodes.filter(node => node.package === name);
  if (!members.length && externals.has(name)) return '';
  return section('Nodes', members.map(node => select('node', node.id, nodeName(node)))) || '<p>No nodes found in this package.</p>';
}

function nodeImplementation(node) {
  return `<dl><dt>Package</dt><dd>${select('package', node.package, node.package)}</dd>
    <dt>Implementation</dt><dd>${source(node.evidence)}</dd></dl>`;
}

function nodeEndpoints(node) {
  const own = graph.endpoints.filter(item => item.node === node.id);
  return section('Endpoints', own.map(item => endpointItem(item, endpointName))) || '<p>No endpoints found in source.</p>';
}

function channelNote(channel) {
  if (channel.name.startsWith('~')) return '<p>This name is private to each node, so it is not connected.</p>';
  return channel.links.length ? '' : `<p>No connection ${scene.layer === 'runtime' ? 'observed' : 'found in source'}.</p>`;
}

function channelEndpoints(channel) {
  const roles = [...new Set(channel.endpoints.map(item => item.role))].sort();
  return roles.map(role => section(`${title(role)}s`, channel.endpoints.filter(item => item.role === role)
    .map(item => endpointItem(item, endpointNode)))).join('');
}

const boxName = id => scene !== sourceScene ? launchedName(scene.nodes.get(id)) : id;
const endLabel = item => boxName(item.node) + (item.observed ? '' : `:${item.evidence.line}`);

function channelConnections(channel) {
  return section('Connections', channel.links.map(link =>
    select('connection', link.index, `${endLabel(link.from)} → ${endLabel(link.to)}`)
    + findingsOf(link).map(item => ` ${levelLabel(item.level)}`).join('')));
}

function connectionEnds(link) {
  return `<p>${select('channel', channelKey(link), `All endpoints of ${link.name}`)}</p>`
    + list([link.from, link.to].map(item => endpointItem(item, endpointNode)));
}

// External packages

const externalState = name => `<span class="external">external${externals.get(name)?.source ? '' : ', not read'}</span>`;
const externalLink = name => `${select('package', name, name)} ${externalState(name)}`;

function externalIndex() {
  // A use in a file of another external package is not a use by the selected source.
  const isDirect = item => item.uses.some(use => use.places.some(place => !place.url));
  const entry = item => `${externalLink(item.name)} <small>${counted(item.uses.length, 'use')}${item.conflict ? ', versions conflict' : ''}</small>`;
  const all = [...externals.values()];
  return section('Used by the selected source', all.filter(isDirect).map(entry))
    + section('Other external packages', all.filter(item => !isDirect(item)).map(entry));
}

function externalUnresolved() {
  return section('Uses of a package that source does not name', (graph.external_unresolved ?? []).map(item =>
    configured(`${escape(title(item.kind))}: ${unresolvedText(item)}`, item)));
}

const versionItem = item => configured(`${item.version === null ? '<span class="warn">no version known</span>' : code(item.version)}
  <small>${escape(item.kind)}</small>${item.condition ? `<br>only ${code(item.condition)}` : ''}${item.url ? `<br>${outside(item.url, breakable(item.url))}` : ''}<br>${code(item.expression)}`, item);

function externalRepositories() {
  return section('Repositories in dependency files', (graph.dependency_repositories ?? []).map(item =>
    `${escape(item.name ?? 'not read')}<br>${versionItem(item)}`));
}

function externalSource(name) {
  const item = externals.get(name);
  if (!item) return '';
  if (!item.source) return '<p class="external">External, not read. Only its uses are known.</p>';
  const {url, commit, package_url: page, version} = item.source;
  return `<p>${externalState(name)} Files read at a fixed commit.</p><dl><dt>Origin</dt><dd>${outside(url, breakable(url))}</dd>
    <dt>Commit</dt><dd>${outside(page, code(commit))}</dd><dt>Version there</dt><dd>${version ? code(version) : 'not written'}</dd></dl>`;
}

function externalVersions(name) {
  const item = externals.get(name);
  if (!item) return '';
  return (item.conflict ? '<div class="finding warn">These declarations do not agree.</div>' : '')
    + (section('Declared versions', item.versions.map(versionItem)) || '<p>The source declares no version of this package.</p>');
}

function externalUses(name) {
  const item = externals.get(name);
  const missing = item?.source ? 'not found in the files that were read' : 'not read';
  const definition = use => (graph.interfaces ?? []).find(entry => entry.name === use.name)?.definitions
    .map(entry => `<pre>${escape(entry.content)}</pre>${source(entry.evidence)}`).join('') ?? '';
  return section('Uses', (item?.uses ?? []).map(use => `${code(use.name)} <small>${escape(use.kind)}</small>
    ${use.read ? '' : `<span class="external">${missing}</span>`}${use.kind === 'interface' ? definition(use) : ''}
    <div class="meta">${use.note ? `${escape(use.note)}<br>` : ''}Used at: ${use.places.map(source).join('<br>')}</div>`));
}

// Launch configuration

function setting(item) {
  if (!item) return 'not set';
  if (item.value !== null) return code(typeof item.value === 'string' ? item.value : JSON.stringify(item.value));
  const fallback = item.default === null ? '' : `, default ${code(typeof item.default === 'string' ? item.default : JSON.stringify(item.default))}`;
  return `<span class="warn">unresolved</span> ${code(item.expression)}${fallback}`;
}

const conditional = item => (item.conditions ?? []).map(text => `<br>only ${code(text)}`).join('');
const configured = (html, item) => `${html}<div class="meta">${source(item.evidence)}${conditional(item)}</div>`;
const unresolvedText = item => `<span class="warn">unresolved</span> ${code(item.expression)}`;

function instanceName(instance) {
  const shown = instance.name ?? instance.plugin ?? instance.executable;
  return String(shown?.value ?? shown?.expression ?? 'unnamed');
}

const instanceLink = instance =>
  `${select('instance', instance.id, instanceName(instance))}<div class="meta">${breakable(instance.launch_file)}</div>`;

function launchIndex() {
  return section('Launch files', [...launchFiles.keys()].map(id => {
    const count = [...instances.values()].filter(instance => instance.launch_file === id).length;
    return `${select('launch-file', id, id)} <small>${counted(count, 'node instance')}</small>`;
  }));
}

function launchFileInstances(file) {
  const own = [...instances.values()].filter(instance => instance.launch_file === file.id);
  return `<p>${source(file.evidence)}</p>` + (section('Node instances', own.map(instance =>
    select('instance', instance.id, instanceName(instance)))) || '<p>No node instance found in this file.</p>');
}

const includedFile = include => include.file && [...launchFiles.values()].find(file => file.evidence.path === include.file.path);

function includeItem(include, name) {
  const given = include.arguments.map(item => `<br>${code(item.name ?? '?')} = ${setting(item.value)}`).join('');
  const loops = include.loops.map(text => `<br>repeated ${code(text)}`).join('');
  return configured(name, include) + `<div class="meta">${[given && `Arguments:${given}`, loops].join('')}</div>` + configuration(include);
}

function launchFileIncludes(file) {
  return section('Includes', file.includes.map(include => {
    const target = includedFile(include);
    return includeItem(include, target ? select('launch-file', target.id, target.id)
      : `${setting(include.path)} ${include.file ? source(include.file)
        : include.external_package ? externalLink(include.external_package) : '(not found in source)'}`);
  }));
}

function launchFileArguments(file) {
  return section('Launch arguments', file.arguments.map(item =>
    configured(`${code(item.name ?? item.name_expression)}, default ${setting(item.default)}`, item)));
}

function launchFileUnresolved(file) {
  return section('Not interpreted', file.unresolved.map(item =>
    configured(`${unresolvedText(item)}<br>${escape(item.reason)}`, item)));
}

function launchFileUsers(file) {
  const users = [...launchFiles.values()].flatMap(user => user.includes.filter(include => includedFile(include) === file)
    .map(include => includeItem(include, select('launch-file', user.id, user.id))));
  return section('Included by', users);
}

function instanceSource(instance) {
  const program = instance.plugin ? ['Plugin', instance.plugin] : ['Executable', instance.executable];
  const rows = [['Package', instance.package], program, ['Name', instance.name], ['Namespace', instance.namespace]];
  if (instance.container) rows.push(['Container', instance.container]);
  const untraced = instance.traced ? '' : '<p class="warn">No launch description that uses this action was found.</p>';
  return `<dl>${rows.map(([name, value]) => `<dt>${name}</dt><dd>${setting(value)}</dd>`).join('')}
    ${externals.has(instance.package?.value) ? `<dt>External package</dt><dd>${externalLink(instance.package.value)}</dd>` : ''}
    <dt>Launch file</dt><dd>${select('launch-file', instance.launch_file, instance.launch_file)}<br>${source(instance.evidence)}</dd></dl>${untraced}`;
}

function instanceImplementation(instance) {
  return (section('Implementation', instance.implementations.map(id => select('node', id, id)))
    || `<h3>Implementation</h3><p><span class="warn">not known</span> ${escape(instance.implementation_note)}</p>`)
    + section('Evidence for the implementation', instance.implementation_evidence.map(source));
}

function instanceCircumstances(instance) {
  return section('Only when', instance.conditions.map(code)) + section('Repeated', instance.loops.map(code));
}

function configuration(item) {
  const remapping = entry => configured(entry.from && entry.to
    ? `${setting(entry.from)} → ${setting(entry.to)}` : unresolvedText(entry), entry);
  const parameter = entry => {
    if (entry.kind === 'value') return configured(`${code(entry.name)} = ${setting(entry.value)}`, entry);
    if (entry.kind !== 'file') return configured(unresolvedText(entry), entry);
    const found = entry.file ? source(entry.file) : 'not found in source';
    return configured(`File ${setting(entry.path)}<br>${found}${entry.rewritten ? ', changed at launch' : ''}`, entry);
  };
  return section('Namespaces from groups', item.pushed_namespaces.map(entry => configured(setting(entry), entry)))
    + section('Remappings', item.remappings.map(remapping)) + section('Parameters', item.parameters.map(parameter));
}

function instanceLaunch(instance) {
  const raw = [['arguments', instance.arguments], ['ros_arguments', instance.ros_arguments], ['more settings', instance.unpacked_arguments]];
  return section('Not interpreted', raw.filter(([, text]) => text).map(([name, text]) => `${name} ${code(text)}`))
    + launchFileUsers(launchFiles.get(instance.launch_file));
}

// Launch views

const launchedName = node => node.name ?? `${node.expression} (unresolved)`;
const stateLabel = node => node.starts === true ? '' : ` <span class="warn">${node.starts === null ? 'conditional' : 'not started by default'}</span>`;
const launchedLink = node => node.observed ? observedLink(node) : select('launched', node.id, launchedName(node)) + stateLabel(node);
const given = item => !item ? 'nothing' : item.value === '' ? '(empty)' : item.value === null ? unresolvedText(item) : code(item.value);
const showView = (id, text, wanted = '') => `<button type="button" class="link" data-view="${escape(id)}" data-layer="${wanted}">${escape(text)}</button>`;
const conditionItem = item => `${code(item.text)} <small>${item.holds === null ? 'not decided in source'
  : `${item.holds ? 'true' : 'false'} with the default arguments`}</small>`;

function overviewLaunch() {
  if (!scene.launch) return '';
  const include = item => {
    const passed = item.arguments.map(entry => `<br>${code(entry.name ?? '?')} = ${given(entry.value)}`).join('');
    const target = item.reason ? `${code(item.path)} <span class="warn">not followed</span> ${escape(item.reason)}` : select('launch-file', item.file, item.file);
    return `${target}${stateLabel(item)}<div class="meta">${source(item.evidence)}${passed && `<br>Arguments:${passed}`}</div>`;
  };
  const open = scene.launch.files.map(id => [id, launchFiles.get(id).unresolved.length]).filter(([, count]) => count);
  return `<p>${select('launch-file', scene.launch.id, 'Show the launch file')}</p>`
    + section('Includes', scene.launch.includes.map(include))
    + section('Launch arguments', scene.launch.arguments.map(item => `${code(item.name)} = ${item.default ? given(item.default)
      : '<span class="warn">no default</span>'}<div class="meta">${source(item.evidence)}</div>`))
    + section('Parts that are not interpreted', open.map(([id, count]) => `${select('launch-file', id, id)} <small>${count}</small>`));
}

function launchedState(node) {
  const text = node.starts === true ? '' : node.starts === null ? 'Conditional: the source does not decide whether this node starts.'
    : 'Not started: a condition is false with the default arguments.';
  return (text && `<div class="finding warn">${text}</div>`)
    + (node.name === null ? `<div class="finding warn">The final name is unresolved: ${escape(node.reason)}.</div>` : '')
    + section('Conditions', node.conditions.map(conditionItem)) + section('Repeated', node.loops.map(code));
}

function launchedSource(node) {
  const implementation = nodes.get(node.implementation);
  const instance = instances.get(node.instance);
  return `<dl><dt>Name from</dt><dd>${escape(node.origin)}</dd>
    <dt>Implementation</dt><dd>${implementation ? select('node', implementation.id, implementation.id)
      : `<span class="warn">not known</span> ${escape(node.note)}. Its endpoints are not known.`}</dd>
    <dt>Starts</dt><dd>${given(node.inPackage)} ${given(node.target)}</dd>
    <dt>Configured in</dt><dd>${select('instance', node.instance, instance.launch_file)}<br>${source(instance.evidence)}</dd></dl>`;
}

const origins = {'launch file': 'set in the launch file', 'parameter file': 'set in a parameter file',
  'default in code': 'default in the code', 'not set': 'not set'};

function stepText(step) {
  if (step.kind === 'remapping') return `${step.applies ? 'Remapped' : step.applies === null
    ? 'Not remapped (ROS 2 Humble remaps only the topics and services of an action)' : 'Can be remapped'} by ${code(step.expression)}<br>${source(step.evidence)}`;
  const place = step.evidence ? `<br>${source(step.evidence)}` : '';
  return `Parameter ${code(step.parameter)} = ${given(step.value)}, ${escape(origins[step.origin])}${step.note ? `: ${escape(step.note)}` : ''}${place}`;
}

function launchedEndpoints(node) {
  if (!node.implementation) return '';
  const own = scene.endpoints.filter(item => item.node === node.id && item.written);
  return section('Endpoints', own.map(item => endpointItem(item, endpointName)
    + `<div class="meta">In source: ${code(item.written.name ?? item.written.name_expression)}
      ${[...item.steps.map(stepText), ...(item.reason ? [`Unresolved: ${escape(item.reason)}`] : [])].map(text => `<br>${text}`).join('')}</div>`))
    || '<p>The map found no endpoints of this node in source.</p>';
}

function launchFileView(file) {
  return launchViews.has(file.id) && scene.launch?.id !== file.id ? `<p>${showView(file.id, 'Show the nodes that this file starts')}</p>` : '';
}

function connectionState(link) {
  return link.conditional ? '<div class="finding warn">Conditional: the source does not decide whether both nodes start.</div>' : '';
}

function nodeInstances(node) {
  if (!launchFiles.size) return '';
  const own = [...instances.values()].filter(instance => instance.implementations.includes(node.id));
  return section('Node instances', own.map(instanceLink)) || '<p>No launch file in source is known to start this node.</p>';
}

// Functions and classes

const description = symbol => symbol.description
  ? `${escape(symbol.description.text)} <small>(${escape(symbol.description.provenance)})</small>` : '<span class="warn">No description</span>';
const symbolLink = symbol => `${select('symbol', symbol.id, symbol.name)}<div class="meta">${description(symbol)}</div>`;

/** The class of a node, or the functions around a node that has no class. */
function symbolsOf(node) {
  const classes = [...symbols.values()].filter(symbol => symbol.node === node.id);
  return classes.length ? classes : [...symbols.values()].filter(symbol => !symbol.parent
    && symbol.evidence.path === node.evidence.path && symbol.evidence.line <= node.evidence.line && node.evidence.line <= symbol.end_line);
}

function nodeDescription(node) {
  return symbolsOf(node).slice(0, 1).map(symbolDescription).join('');
}

function nodeCode(node) {
  return symbolsOf(node).map(symbol => section('Code', [symbolLink(symbol)]) + symbolMembers(symbol)).join('');
}

function codeIndex() {
  const missing = [...symbols.values()].filter(symbol => !symbol.description).length;
  return `<p>${counted(symbols.size, 'function or class', 'functions and classes')}, ${missing} without a description.</p>`
    + section('Source files', [...sourceFiles].map(([path, own]) => `${select('source-file', path, path)} <small>${own.length}</small>`));
}

function sourceFileSymbols(path) {
  return section('Functions and classes', sourceFiles.get(path).map(symbolLink));
}

function symbolDescription(symbol) {
  return `<p>${description(symbol)}</p>`;
}

function symbolMembers(symbol) {
  return section('Members', (members.get(symbol.id) ?? []).map(symbolLink));
}

function symbolCalls(symbol) {
  return section('Uses', symbol.calls.map(id => symbolLink(symbols.get(id))));
}

function symbolCallers(symbol) {
  return section('Used by', (callers.get(symbol.id) ?? []).map(symbolLink));
}

function symbolSource(symbol) {
  const rows = [['Source', source(symbol.evidence)], ['File', select('source-file', fileOf(symbol), fileOf(symbol))]];
  if (symbol.node) rows.push(['Node', select('node', symbol.node, symbol.node)]);
  if (symbol.parent) rows.push(['Part of', select('symbol', symbol.parent, symbols.get(symbol.parent).name)]);
  return `<dl>${rows.map(([name, value]) => `<dt>${name}</dt><dd>${value}</dd>`).join('')}</dl>`;
}

function symbolBases(symbol) {
  return section('Inherits from', symbol.bases.map(base => base.symbol ? symbolLink(symbols.get(base.symbol)) : code(base.name)));
}

function symbolUnresolved(symbol) {
  return section('Calls that source does not resolve', symbol.unresolved_calls.map(call => configured(code(call.name), call)));
}

// Findings, interfaces and QoS of a connection

const levels = {error: ['error', 'Error'], warning: ['warn', 'Warning'], incomplete: ['meta', 'Not established']};
const findingsOf = link => link.findings ?? [];
const levelLabel = level => `<span class="${(levels[level] ?? levels.incomplete)[0]}">${escape((levels[level] ?? ['', level])[1])}</span>`;

function overviewFindings() {
  const entries = level => scene.links.flatMap(link => findingsOf(link).filter(item => item.level === level).map(item =>
    `${select('connection', link.index, link.name)} <small>${escape(boxName(link.from.node))} → ${escape(boxName(link.to.node))}</small>
    <div class="meta">${item.layer ? `${title(item.layer)}: ` : ''}${escape(item.message)}</div>`));
  const more = (items, text) => folded(`${items.length} ${text}`, items);
  return section('Errors: these cannot communicate', entries('error'))
    + more(entries('warning'), 'with a warning: compatible, but the QoS is not equal')
    + more(entries('incomplete'), `not established${scene.layer === 'runtime' ? '' : ' from source'}`);
}

function connectionFindings(link) {
  return findingsOf(link).map(item =>
    `<div class="finding ${(levels[item.level] ?? levels.incomplete)[0]}">${levelLabel(item.level)}${item.layer ? ` ${item.layer}` : ''}<br>${escape(item.message)}</div>`).join('');
}

function interfaceDefinition(item) {
  if (!item.interface_type) return `<p>${code(item.interface ?? 'unknown type')}: the source does not establish this ${escape(item.role)} type.</p>`;
  const found = (graph.interfaces ?? []).find(entry => entry.name === item.interface_type);
  const owner = item.interface_type.split('/')[0];
  const mark = externals.has(owner) ? externalLink(owner) : '';
  if (!found?.definitions.length) return `<p>${code(item.interface_type)}: external. Its definition is not in the selected source. ${mark}</p>`;
  return found.definitions.map(entry => `<p>${code(found.name)} ${mark}</p><pre>${escape(entry.content)}</pre>${source(entry.evidence)}`).join('');
}

function connectionInterface({from, to}) {
  const same = from.interface_type && from.interface_type === to.interface_type;
  return '<h3>Interface</h3>' + (same ? [from] : [from, to]).map(interfaceDefinition).join('');
}

const provenance = {explicit: 'written in source', profile: 'from a named Humble profile', default: 'ROS 2 Humble default',
  unknown: 'not established', 'not used': 'not used with keep_all', observed: 'observed at runtime'};

function qosSettings(item) {
  const rows = Object.entries(item.qos.settings).map(([name, setting]) => {
    const value = setting.value === null ? (setting.provenance === 'not used' ? '–' : 'unknown')
      : typeof setting.value === 'number' && name !== 'depth' ? `${setting.value} s` : setting.value;
    const {source: written, evidence, provenance: origin} = setting;
    if (origin === 'observed') return `<tr><th scope="row">${escape(name.replaceAll('_', ' '))}</th><td>${code(value)}<div class="meta">
      ${setting.value === null ? 'ROS does not give this value' : provenance.observed}</div></td></tr>`;
    // The endpoint already links its own line and shows its own expression.
    const text = origin === 'default' || written === item.qos.expression ? '' : `: ${code(written || 'no QoS argument')}`;
    const place = origin === 'default' || evidence.path === item.evidence.path && evidence.line === item.evidence.line
      ? '' : `<br>${source(evidence)}`;
    return `<tr><th scope="row">${escape(name.replaceAll('_', ' '))}</th><td>${code(value)}<div class="meta">
      ${escape(provenance[origin] ?? origin)}${text}${place}</div></td></tr>`;
  });
  return `<h3>${escape(title(item.role))} QoS</h3><p>${item.observed ? snapshotLabel() : item.qos.expression ? code(item.qos.expression) : 'No QoS written'}</p>
    <table class="settings">${rows.join('')}</table>`;
}

function connectionQos({from, to}) {
  return [from, to].filter(item => item.qos).map(qosSettings).join('');
}

// Selection and highlight

let selection = {kind: 'overview', key: ''}, matches = null;

function related(kind, key) {
  const entity = views[kind].find(key);
  const found = {node: new Set(), channel: new Set(), package: new Set(), connections: new Set()};
  const addLinks = items => items.forEach(link => {
    found.connections.add(link.index);
    found.channel.add(channelKey(link));
    found.node.add(link.from.node).add(link.to.node);
  });
  const addBoxes = id => boxesOf(id).forEach(box => found.node.add(box));
  if (['node', 'launched', 'observed'].includes(kind)) {
    const own = kind === 'node' ? boxesOf(entity.id) : [entity.id].filter(id => scene.nodes.has(id));
    if (!own.length) return null;
    own.forEach(id => found.node.add(id));
    addLinks(scene.links.filter(link => own.includes(link.from.node) || own.includes(link.to.node)));
  } else if (kind === 'channel') {
    found.channel.add(key);
    entity.endpoints.forEach(item => item.node && found.node.add(item.node));
    addLinks(entity.links);
  } else if (kind === 'connection') {
    addLinks([entity]);
  } else if (kind === 'package') {
    found.package.add(entity);
    scene.nodes.forEach(node => node.package === entity && found.node.add(node.id));
    if (!found.node.size && (scene !== sourceScene || externals.has(entity))) return null;
  } else if (kind === 'change') {
    // The changes are changes of the source.
    if (scene.layer === 'runtime') return null;
    addChange(found, entity, addBoxes);
    if (!found.node.size && !found.channel.size) return null;
  } else {
    let owner = kind === 'symbol' ? entity : null;
    while (owner && !owner.node) owner = symbols.get(owner.parent);
    if (owner) addBoxes(owner.node);
    const started = kind === 'instance' ? [entity] : kind === 'launch-file' ? [...instances.values()].filter(item => item.launch_file === key) : [];
    addInstances(found, started);
    // A selection without a box must not dim the whole canvas.
    if (!found.node.size) return null;
  }
  return found;
}

/** Add the boxes of node instances: themselves in a launch view, and their implementations in the source view. */
function addInstances(found, items) {
  if (scene !== sourceScene) {
    const ids = new Set(items.map(item => item.id));
    scene.nodes.forEach(node => ids.has(node.instance) && found.node.add(node.id));
  } else items.forEach(item => item.implementations.forEach(id => found.node.add(id)));
}

function paint() {
  const active = matches ?? (hasSelection() ? related(selection.kind, selection.key) : null);
  canvas.classList.toggle('dimmed', active !== null);
  for (const element of canvas.querySelectorAll('[role=button]')) {
    const {select: kind, key} = element.dataset;
    const selected = kind === selection.kind && key === selection.key;
    element.classList.toggle('on', Boolean(active?.[['launched', 'observed'].includes(kind) ? 'node' : kind].has(key)));
    element.classList.toggle('selected', selected);
    element.setAttribute('aria-pressed', selected);
  }
  for (const element of canvas.querySelectorAll('[data-connections]')) {
    const own = element.dataset.connections.split(' ').map(Number);
    element.parentNode.classList.toggle('on', Boolean(active && own.some(index => active.connections.has(index))));
  }
  byId('focus').disabled = !hasSelection();
}

const hasSelection = () => !['overview', 'changes', 'unattributed', 'launch', 'code', 'external'].includes(selection.kind);

function choose(kind, key, {move = false} = {}) {
  const view = views[kind], entity = view.find(key);
  if (entity === undefined) return;
  selection = {kind, key: String(key)};
  matches = null;
  closeResults();
  const [type, name] = view.title(entity);
  details.innerHTML = `<p class="kicker">${escape(type)}${entity.external ? ' <span class="external">external</span>' : ''}</p><h2>${escape(name)}</h2>`
    + view.sections.map(part => part(entity)).join('');
  details.scrollTop = 0;
  for (const button of document.querySelectorAll('nav [data-select]')) {
    button.setAttribute('aria-pressed', button.dataset.select === kind);
  }
  byId('status').textContent = `${type}: ${name}`;
  paint();
  if (move) {
    details.focus({preventScroll: true});
    focusSelection();
  }
}

// The drawing of each view. Only the drawing on the canvas is part of the page.
const drawings = new Map([['', canvas], ...[...byId('drawings').content.children].map(item => [item.dataset.view, item])]
  .map(([id, item]) => [id, {size: item.getAttribute('viewBox').split(' ').slice(2).map(Number), parts: [...item.childNodes]}]));

/** Show a layer of the source view or of a launch view. A selection that the new view also has stays. */
function switchView(id, wanted = layer) {
  const {kind, key} = selection;
  layer = wanted === 'both' && !hasOverlay(id) ? 'static' : wanted;
  scene = layer === 'runtime' ? runtimeScene() : layer === 'both' ? overlayScene(launchViews.get(id))
    : id ? launchScene(launchViews.get(id)) : sourceScene;
  const drawing = drawings.get({static: id, runtime: 'runtime:', both: `both:${id}`}[layer]);
  [drawingWidth, drawingHeight] = drawing.size;
  canvas.replaceChildren(...drawing.parts);
  updateLayers(id);
  if (layer !== 'runtime') markChanges(id);
  if (byId('view')) byId('view').value = id;
  search.value = '';
  matches = null;
  if (['launched', 'observed', 'connection'].includes(kind) || views[kind].find(key) === undefined) choose('overview', '');
  else choose(kind, key);
  start();
}

byId('view')?.addEventListener('change', event => switchView(event.target.value));
for (const input of document.querySelectorAll('[name=layer]')) {
  input.addEventListener('change', () => switchView(byId('view')?.value ?? '', input.value));
}

document.addEventListener('click', event => {
  const switched = event.target.closest('[data-view]');
  if (switched) {
    switchView(switched.dataset.view, switched.dataset.layer || (layer === 'runtime' ? 'static' : layer));
    byId('view').focus();
    return;
  }
  const target = event.target.closest('[data-select]');
  if (target) choose(target.dataset.select, target.dataset.key, {move: !canvas.contains(target)});
});

// Search

// A long result list makes each key press slow.
const MAX_SYMBOLS = 100;

function runSearch() {
  const text = search.value.trim().toLowerCase();
  if (!text) {
    matches = null;
    closeResults();
    paint();
    return;
  }
  const has = value => value.toLowerCase().includes(text);
  const foundNodes = graph.nodes.filter(node => has(node.id));
  const foundLaunched = scene !== sourceScene ? [...scene.nodes.values()].filter(node => has(launchedName(node))) : [];
  const unresolved = scene.endpoints.filter(item => item.name === null && has(item.expression ?? item.name_expression));
  const foundPackages = [...graph.packages.filter(has), ...[...externals.values()]
    .filter(item => has(item.name) || item.uses.some(use => has(use.name))).map(item => item.name)];
  const foundChannels = [...scene.channels].filter(([, channel]) => has(channel.name)).sort(([a], [b]) => a < b ? -1 : 1);
  const foundFiles = [...launchFiles.values()].filter(file => has(file.id));
  const foundInstances = [...instances.values()].filter(instance =>
    ['name', 'package', 'executable', 'plugin'].some(key => instance[key] && has(String(instance[key].value ?? instance[key].expression))));
  const foundSymbols = [...symbols.values()].filter(symbol => has(symbol.name) || has(symbol.description?.text ?? ''));
  matches = {
    node: new Set([...foundLaunched.map(node => node.id), ...foundNodes.flatMap(node => boxesOf(node.id)),
      ...[...scene.nodes.values()].filter(node => foundPackages.includes(node.package)).map(node => node.id)]),
    channel: new Set(foundChannels.map(([key]) => key)),
    package: new Set(foundPackages),
    connections: new Set(foundChannels.flatMap(([, channel]) => channel.links.map(link => link.index))),
  };
  addInstances(matches, foundInstances);
  // A topic without connections has no box, so its nodes show where it is.
  for (const [, channel] of foundChannels) channel.endpoints.forEach(item => item.node && matches.node.add(item.node));
  unresolved.forEach(item => item.node && matches.node.add(item.node));
  const count = counted(unresolved.length + foundLaunched.length + foundNodes.length + foundPackages.length + foundChannels.length
    + foundFiles.length + foundInstances.length + foundSymbols.length, 'match', 'matches');
  results.innerHTML = `<p>${count}</p>`
    + section('Topics, services and actions', foundChannels.map(([key, channel]) =>
      `${select('channel', key, channel.name)} <small>${escape(channel.kind)}</small>`))
    + section('Launched nodes', foundLaunched.filter(node => !node.observed).map(launchedLink))
    + section('Observed nodes', foundLaunched.filter(node => node.observed).map(launchedLink))
    + section(scene !== sourceScene ? 'Node implementations' : 'Nodes', foundNodes.map(node => `${select('node', node.id, nodeName(node))} <small>${escape(node.package)}</small>${node.external ? ` ${externalState(node.package)}` : ''}`))
    + section('Unresolved names', unresolved.map(item =>
      `${select(!item.node ? 'unattributed' : item.written ? 'launched' : 'node', item.node ?? '', item.expression ?? item.name_expression)}
      <small>${escape(item.node ? boxName(item.node) : 'no known node')}</small>`))
    + section('Packages', foundPackages.map(name =>
      externals.has(name) ? externalLink(name) : select('package', name, name)))
    + section('Launch files', foundFiles.map(file => select('launch-file', file.id, file.id)))
    + section('Node instances', foundInstances.map(instanceLink))
    + section('Functions and classes', foundSymbols.slice(0, MAX_SYMBOLS).map(symbol =>
      `${select('symbol', symbol.id, symbol.name)} <small>${breakable(fileOf(symbol))}</small>`))
    + (foundSymbols.length > MAX_SYMBOLS ? `<p>${foundSymbols.length - MAX_SYMBOLS} more functions and classes. Type more to see them.</p>` : '');
  results.hidden = false;
  byId('status').textContent = count;
  paint();
}

function closeResults() {
  results.hidden = true;
}

search.addEventListener('input', runSearch);
search.addEventListener('focus', () => { results.hidden = matches === null; });
search.parentNode.addEventListener('keydown', event => {
  const buttons = [...results.querySelectorAll('button')];
  const index = buttons.indexOf(document.activeElement);
  if (event.key === 'Enter' && event.target === search) buttons[0]?.click();
  else if (event.key === 'ArrowDown') (buttons[index + 1] ?? buttons[index])?.focus();
  else if (event.key === 'ArrowUp') (buttons[index - 1] ?? search).focus();
  else return;
  event.preventDefault();
});
search.parentNode.addEventListener('focusout', event => {
  if (event.relatedTarget && !search.parentNode.contains(event.relatedTarget)) closeResults();
});

document.addEventListener('keydown', event => {
  if (event.key !== 'Escape') return;
  search.value = '';
  choose('overview', '');
});

// Camera: pan, zoom and fit. The view box of the canvas is the only state on the page.

let drawingWidth = 0, drawingHeight = 0;
const camera = {x: 0, y: 0, scale: 1};
const READABLE_SCALE = 0.7, MAX_SCALE = 3;
let fitted = true, animation = 0;

const fitScale = () => Math.min(stage.clientWidth / drawingWidth, stage.clientHeight / drawingHeight, 1);

function show(x, y, scale) {
  Object.assign(camera, {x, y, scale});
  canvas.setAttribute('viewBox', `${x} ${y} ${stage.clientWidth / scale} ${stage.clientHeight / scale}`);
}

function moveTo(x, y, scale) {
  cancelAnimationFrame(animation);
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) return show(x, y, scale);
  const from = {...camera}, start = performance.now();
  const step = now => {
    const part = Math.min(1, Math.max(0, now - start) / 220), eased = 1 - (1 - part) ** 3;
    const mix = (a, b) => a + (b - a) * eased;
    show(mix(from.x, x), mix(from.y, y), mix(from.scale, scale));
    if (part < 1) animation = requestAnimationFrame(step);
  };
  animation = requestAnimationFrame(step);
}

function center(x, y, scale, go = moveTo) {
  go(x - stage.clientWidth / scale / 2, y - stage.clientHeight / scale / 2, scale);
}

function fit(go = moveTo) {
  fitted = true;
  center(drawingWidth / 2, drawingHeight / 2, fitScale(), go);
}

function zoom(factor, x = stage.clientWidth / 2, y = stage.clientHeight / 2) {
  cancelAnimationFrame(animation);
  fitted = false;
  const scale = Math.min(MAX_SCALE, Math.max(fitScale() / 2, camera.scale * factor));
  show(camera.x + x / camera.scale - x / scale, camera.y + y / camera.scale - y / scale, scale);
}

function pan(x, y) {
  cancelAnimationFrame(animation);
  fitted = false;
  show(camera.x - x / camera.scale, camera.y - y / camera.scale, camera.scale);
}

function focusSelection() {
  if (!hasSelection()) return;
  matches = null;
  paint();
  const boxes = [...canvas.querySelectorAll('[role=button].on')].map(element => element.getBBox());
  if (!boxes.length) return;
  const left = Math.min(...boxes.map(box => box.x)), right = Math.max(...boxes.map(box => box.x + box.width));
  const top = Math.min(...boxes.map(box => box.y)), bottom = Math.max(...boxes.map(box => box.y + box.height));
  const scale = Math.min(1.2, stage.clientWidth / (right - left + 80), stage.clientHeight / (bottom - top + 80));
  fitted = false;
  const main = canvas.querySelector('[role=button].selected')?.getBBox();
  // When the neighbours do not fit at a readable size, the selected box itself is more important.
  if (scale < READABLE_SCALE && main) center(main.x + main.width / 2, main.y + main.height / 2, READABLE_SCALE);
  else center((left + right) / 2, (top + bottom) / 2, scale);
}

byId('zoom-in').addEventListener('click', () => zoom(1.3));
byId('zoom-out').addEventListener('click', () => zoom(1 / 1.3));
byId('fit').addEventListener('click', () => fit());
byId('focus').addEventListener('click', focusSelection);

canvas.addEventListener('wheel', event => {
  event.preventDefault();
  const box = stage.getBoundingClientRect();
  const pixels = event.deltaY * (event.deltaMode === 1 ? 20 : 1);
  zoom(Math.exp(-pixels * (event.ctrlKey ? 0.01 : 0.0015)), event.clientX - box.left, event.clientY - box.top);
}, {passive: false});

const pointers = new Map();
let dragged = false;

canvas.addEventListener('pointerdown', event => {
  if (event.button) return;
  if (!pointers.size) dragged = false;
  pointers.set(event.pointerId, {x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY});
  closeResults();
});
canvas.addEventListener('pointermove', event => {
  const last = pointers.get(event.pointerId);
  if (!last) return;
  if (!dragged && Math.hypot(event.clientX - last.startX, event.clientY - last.startY) < 5) return;
  dragged = true;
  // Capture starts with the drag, because an earlier capture takes the click away from the box.
  canvas.setPointerCapture(event.pointerId);
  const other = [...pointers].find(([id]) => id !== event.pointerId)?.[1];
  if (other) {
    const box = stage.getBoundingClientRect();
    const distance = point => Math.max(1, Math.hypot(point.x - other.x, point.y - other.y));
    const next = {x: event.clientX, y: event.clientY};
    zoom(distance(next) / distance(last), other.x - box.left, other.y - box.top);
  } else {
    pan(event.clientX - last.x, event.clientY - last.y);
  }
  Object.assign(last, {x: event.clientX, y: event.clientY});
});
for (const type of ['pointerup', 'pointercancel']) window.addEventListener(type, event => pointers.delete(event.pointerId));
canvas.addEventListener('click', event => {
  if (dragged) event.stopPropagation();
  dragged = false;
});

const keys = {
  ArrowLeft: () => pan(80, 0), ArrowRight: () => pan(-80, 0), ArrowUp: () => pan(0, 80), ArrowDown: () => pan(0, -80),
  '+': () => zoom(1.3), '=': () => zoom(1.3), '-': () => zoom(1 / 1.3), 0: () => fit(),
  f: focusSelection, d: () => details.focus(),
};
stage.addEventListener('keydown', event => {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  const target = event.target.closest('g[data-select]');
  if (target && (event.key === 'Enter' || event.key === ' ')) choose(target.dataset.select, target.dataset.key);
  else {
    const action = keys[event.key] ?? keys[event.key.toLowerCase()];
    if (!action) return;
    action();
  }
  event.preventDefault();
});

// A box that gets keyboard focus outside the view moves into it.
canvas.addEventListener('focusin', event => {
  if (!event.target.matches(':focus-visible')) return;
  const box = event.target.getBoundingClientRect(), area = stage.getBoundingClientRect();
  if (box.left >= area.left && box.right <= area.right && box.top >= area.top && box.bottom <= area.bottom) return;
  const own = event.target.getBBox();
  fitted = false;
  center(own.x + own.width / 2, own.y + own.height / 2, Math.max(camera.scale, READABLE_SCALE));
});

new ResizeObserver(() => fitted ? fit(show) : show(camera.x, camera.y, camera.scale)).observe(stage);

function start() {
  cancelAnimationFrame(animation);
  const firstBox = canvas.querySelector('[role=button]')?.getBBox();
  if (!firstBox || fitScale() >= READABLE_SCALE) return fit(show);
  // A large graph starts at its connected nodes, with text that can be read.
  fitted = false;
  show(0, Math.max(0, firstBox.y + firstBox.height / 2 - stage.clientHeight / READABLE_SCALE / 2), READABLE_SCALE);
}

const first = [...launchViews.values()].filter(view => !view.is_included);
switchView(first.length === 1 ? first[0].id : '');
