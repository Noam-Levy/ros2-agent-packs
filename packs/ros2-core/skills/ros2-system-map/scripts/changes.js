'use strict';
// The comparison with an earlier map. This script runs before viewer.js, so its top level uses nothing from there.

const changeSigns = {added: '+', removed: '−', changed: '±'};
const impact = {steps: 1};

const comparison = () => graph.comparison;
const signed = change => `<span class="sign">${changeSigns[change]} ${change}</span>`;

/** A list that stays short: the items after the first ones are folded. */
function shortList(items, limit = 50) {
  if (!items.length) return '';
  const rest = items.length - limit;
  return list(items.slice(0, limit))
    + (rest > 0 ? `<details><summary>${rest} more</summary>${list(items.slice(limit))}</details>` : '');
}

// Revisions

function revisionText(revision) {
  const {repositories, environment, time, time_origin: origin} = revision;
  const state = item => item.uncommitted ? ', with uncommitted changes' : item.uncommitted === null ? ', state not known' : '';
  const commits = repositories.map(item => `${item.folder === '.' ? '' : `${code(item.folder)} `}${item.commit
    ? `<code title="${escape(item.commit)}">${escape(item.commit.slice(0, 12))}</code>` : 'no known commit'}${state(item)}`);
  return `<dl><dt>Source revision</dt><dd>${commits.length > 3
    ? `<details><summary>${commits.length} repositories</summary>${list(commits)}</details>` : commits.join('<br>') || 'not in a git repository'}</dd>
    <dt>Target environment</dt><dd>${escape(environment.name ?? 'unknown')}</dd>
    <dt>Analyzed</dt><dd>${escape(time.replace('T', ' ').replace('Z', ' UTC'))}${origin === 'clock' ? '' : ` (set with ${escape(origin)})`}</dd></dl>`;
}

function overviewRevision() {
  if (scene !== sourceScene || !graph.revision) return '';
  return `<h3>This map</h3>${revisionText(graph.revision)}`;
}

function overviewChanges() {
  if (!comparison()) return '';
  const {changes} = comparison();
  return `<h3>Changes since the earlier map</h3><p>${select('changes', '', changes.length ? `Show ${counted(changes.length, 'change')}` : 'No changes found')}</p>`
    + notesOf(comparison());
}

const notesOf = ({notes}) => notes.map(note => `<div class="finding warn">${escape(note)}</div>`).join('');

// The list of changes

function changeItem(change) {
  const more = change.views.length ? ` <small>in ${counted(change.views.length, 'launch view')}</small>` : '';
  const place = changePlace(change);
  return `${signed(change.change)} ${select('change', comparison().changes.indexOf(change), change.name)}${more}
    <div class="meta">${escape(change.entity)}${place && change.entity !== 'symbol' ? `, ${place}` : ''}${change.note ? `<br>${escape(change.note)}` : ''}</div>`;
}

function changesIntroduction() {
  const {earlier, changes} = comparison();
  const removed = changes.some(change => change.change === 'removed');
  return `${notesOf(comparison())}<details><summary>The earlier map</summary>${revisionText(earlier)}</details>
    <p>${changes.length ? 'A renamed or moved item is one removed and one added item. Moved lines are not a change.' : 'The map found no changes.'}
    An edit in code outside functions and classes, or in package metadata, shows only if it changes something in the map.
    ${changes.length ? 'On the canvas, + marks an added and ± a changed item.' : ''}${removed ? ' Removed items are only in this list.' : ''}</p>`;
}

function changesByGroup() {
  const groups = new Map();
  comparison().changes.forEach(change => addTo(groups, change.group, change));
  return [...groups].map(([name, items]) => {
    const heading = `${escape(name)} <small>${items.length}</small>`;
    if (name !== 'Code' || items.length <= 20) return `<h3>${heading}</h3>${shortList(items.map(changeItem))}`;
    const files = new Map();
    items.forEach(change => addTo(files, change.name.split('::')[0], change));
    return `<h3>${heading}</h3>` + shortList([...files].map(([path, own]) =>
      `<details><summary>${breakable(path)} <small>${own.length}</small></summary>${shortList(own.map(changeItem))}</details>`));
  }).join('');
}

// One change

/** A location in the source of the earlier map. The file can have other code there now, so it is no link. */
const earlierPlace = place => place ? `${breakable(place)} in the earlier source` : '';

/** What a relation or a change refers to: a part of this graph, or a removed part with only its name and place. */
function thing(number) {
  const [kind, index, ...rest] = comparison().things[number];
  if (index === null) return {kind, removed: true, name: rest[0], place: rest[1]};
  const lists = {node: 'nodes', endpoint: 'endpoints', unattributed: 'unattributed', interface: 'interfaces', symbol: 'symbols',
    'launch-file': 'launch_files', instance: 'instances'};
  if (kind !== 'connection') return {kind, item: graph[lists[kind]][index]};
  return {kind, view: rest[0], item: (rest[0] ? launchViews.get(rest[0]) : graph).connections[index]};
}

const kindNames = {'launch-file': 'launch file', instance: 'node instance', unattributed: 'endpoint'};
const thingKind = ({kind, item}) => kind === 'symbol' && item ? item.kind : kindNames[kind] ?? kind;

function thingName({kind, item, name}) {
  if (!item) return name;
  if (kind === 'endpoint' || kind === 'unattributed') return `${item.kind} ${item.role} ${item.name ?? item.name_expression} of ${item.node ?? 'no known node'}`;
  if (kind === 'connection') return `${item.kind} ${item.name}`;
  return kind === 'instance' ? instanceName(item) : kind === 'symbol' || kind === 'interface' ? item.name : item.id;
}

/** A button for each part that has its own details; the others are text. */
function thingLink(part) {
  const {kind, item} = part, text = thingName(part);
  if (!item) return `${code(text)} ${signed('removed')}`;
  if (kind === 'endpoint') return select('node', item.node, text);
  if (kind === 'unattributed') return select('unattributed', '', text);
  if (kind === 'connection' && !part.view && scene.channels.has(channelKey(item))) return select('channel', channelKey(item), text);
  return ['node', 'symbol', 'launch-file', 'instance'].includes(kind) ? select(kind, item.id, text) : code(text);
}

function thingPlace({kind, item, place}) {
  if (!item) return earlierPlace(place);
  const evidence = kind === 'interface' ? item.definitions[0]?.evidence : item.evidence;
  return evidence ? source(evidence) : '';
}

const changePlace = change => change.place ? earlierPlace(change.place)
  : change.part === null ? '' : thingPlace(thing(change.part));

function changeState(change) {
  const part = change.part === null ? null : thing(change.part), place = changePlace(change);
  const link = part?.item && change.change !== 'removed' ? thingLink(part) : '';
  const current = link.startsWith('<button') ? `<p>Details: ${link}</p>`
    : change.entity.includes('package') && (graph.packages.includes(change.name) || externals.has(change.name)) ? `<p>Details: ${select('package', change.name, change.name)}</p>` : '';
  return `<p>${signed(change.change)}${place ? `<br>${place}` : ''}</p>${change.note ? `<p>${escape(change.note)}</p>` : ''}${current}`
    + section('In the launch views', change.views.map(id => launchViews.has(id) && scene.launch?.id !== id ? showView(id, id) : code(id)));
}

function changeParts(change) {
  const line = (sign, name, text) => `<div class="${name}"><span aria-hidden="true">${sign}</span><span class="sr">${name}: </span>${breakable(text)}</div>`;
  return change.parts.map(({name, before, after}) => `<h3>${escape(title(name))}</h3><div class="difference">${
    before.map(text => line('−', 'before', text)).join('')}${after.map(text => line('+', 'now', text)).join('')}</div>`).join('');
}

// Potential impact

/** The parts that depend on a change, by the number of steps. Each has one shortest path back to the change. */
function impactLevels(origin, count) {
  const {relations, relation_names: names, flows} = comparison();
  if (!impact.on) {
    impact.on = new Map();
    for (const [dependent, name, on, evidence, view] of relations) addTo(impact.on, on, {dependent, name: names[name], on, evidence, view});
  }
  const shown = new Set([origin]), walked = new Set(), levels = [];
  let last = [{dependent: origin, path: [], flow: ''}];
  // One level more than shown tells whether there are further steps.
  while (levels.length <= count && last.length) {
    const next = [], fresh = [];
    for (const {dependent: on, path, flow} of last) for (const relation of impact.on.get(on) ?? []) {
      // A path does not go both up and down through launch files; the parts at its ends would not depend on each other.
      const own = flows[relation.name] ?? '';
      if (flow && own && own !== flow) continue;
      const item = {...relation, also: [], path: [relation, ...path], flow: own || flow}, key = `${relation.dependent} ${item.flow}`;
      if (!walked.has(key)) {
        walked.add(key);
        next.push(item);
      }
      if (!shown.has(relation.dependent)) {
        shown.add(relation.dependent);
        fresh.push(item);
      } else {
        // Two parts can have more than one relation with each other.
        fresh.find(other => other.dependent === relation.dependent && other.on === on && other.name !== relation.name)?.also.push(relation);
      }
    }
    if (fresh.length) levels.push(fresh);
    last = next;
  }
  return levels;
}

function impactItem({dependent, evidence, path, also}) {
  const part = thing(dependent);
  const step = ({name, on, view}) => `${escape(name)} ${code(thingName(thing(on)))}${view ? ` <small>in the launch view ${breakable(view)}</small>` : ''}`;
  const proof = !evidence ? thingPlace(part) : typeof evidence === 'string' ? earlierPlace(evidence) : source(evidence);
  return `${thingLink(part)} <small>${escape(thingKind(part))}</small><div class="meta">${path.map(step).join(', which ')}${
    also.map(item => `<br>also ${step(item)}`).join('')}${proof && `<br>${proof}`}</div>`;
}

function impactSteps(change) {
  const levels = impactLevels(change.part, impact.steps), shown = levels.slice(0, impact.steps);
  const headings = shown.map((items, index) => `<h4 tabindex="-1">${index ? `${index + 1} steps away` : 'Direct effects'} <small>${items.length}</small></h4>`
    + shortList(items.map(impactItem)));
  return (headings.join('') || '<p>The map knows no part that depends on this.</p>')
    + (levels.length > impact.steps ? '<p><button type="button" class="more" data-steps>Show one more step</button></p>'
      : shown.length > 1 ? '<p>There are no further steps in the map.</p>' : '');
}

function unresolvedCounts() {
  const counts = Object.entries(comparison().unresolved).filter(([, count]) => count);
  return counts.length ? `<p class="meta">Source does not resolve these in the whole map, and each can hide a further effect: ${
    counts.map(([name, count]) => `${escape(name)} ${count}`).join(', ')}.</p>` : '';
}

function changeImpact(change) {
  impact.steps = 1;
  if (change.part === null) {
    return change.entity.startsWith('launched') ? '<p>This is an effect of a change in the code or in a launch file. Connections that changed with it are in the list of changes.</p>'
      : change.entity === 'external package' ? '<p>The uses of this package are in its details.</p>' : '';
  }
  return `<h3>Potential impact</h3><p>These parts depend on this item, so the change can affect them. It is not proof that something breaks.</p>
    ${change.hidden ? `<p class="meta">More is possible, from ${escape(change.hidden)}</p>` : ''}<div id="impact">${impactSteps(change)}</div>${unresolvedCounts()}`;
}

document.addEventListener('click', event => {
  if (!event.target.closest('[data-steps]')) return;
  impact.steps++;
  byId('impact').innerHTML = impactSteps(comparison().changes[selection.key]);
  [...byId('impact').querySelectorAll('h4')].pop().focus();
});

/** Add the boxes of a change and of its direct effects. */
function addChange(found, change, addBoxes) {
  if (change.part === null) return;
  const effects = impactLevels(change.part, 1)[0] ?? [];
  for (const {kind, item, view} of [change.part, ...effects.map(effect => effect.dependent)].map(thing)) {
    let owner = item;
    if (kind === 'symbol') while (owner && !owner.node) owner = symbols.get(owner.parent);
    const id = !owner ? null : kind === 'node' ? owner.id : kind === 'endpoint' || kind === 'symbol' ? owner.node : null;
    if (id) addBoxes(id);
    if (kind === 'connection' && item && view === scene.launch?.id) found.channel.add(channelKey(item));
  }
}

/** Mark the added and changed boxes on the canvas. */
function markChanges(id) {
  const marks = comparison()?.marks[id];
  if (!marks) return;
  for (const element of canvas.querySelectorAll('[role=button]')) {
    const {select: kind, key} = element.dataset, sign = marks[kind]?.[key], box = element.querySelector('rect');
    if (!sign || element.querySelector('.mark')) continue;
    const label = `${element.getAttribute('aria-label')}, ${sign === '+' ? 'added' : 'changed'} since the earlier map`;
    element.setAttribute('aria-label', label);
    element.querySelector('title').textContent = label;
    const x = Number(box.getAttribute('x')) + Number(box.getAttribute('width')) - 6, y = Number(box.getAttribute('y')) + 2;
    element.insertAdjacentHTML('beforeend', `<g class="mark"><circle cx="${x}" cy="${y}" r="9"/><text x="${x}" y="${y + 5}">${sign}</text></g>`);
  }
}
