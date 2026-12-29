"""The parts of the page that show launch configuration and code. The page script calls `nodeExtras(node)`."""

from __future__ import annotations


def exploration_section(graph: dict[str, object]) -> str:
    """Return the section below the graph; its script fills each group when the user opens it."""
    symbols = graph["symbols"]
    missing = sum(symbol["description"] is None for symbol in symbols)
    return (f'<section class="details" id="workspace"><h2>Workspace</h2><details data-list="launch"><summary>'
            f'{len(graph["launch_files"])} launch files, {len(graph["instances"])} node instances</summary></details>'
            f'<details data-list="code"><summary>{len(symbols)} functions and classes, {missing} without a description'
            '</summary></details></section>')


EXPLORATION_SCRIPT = r"""
const nodeExtras=(()=>{
const byId=new Map(graph.symbols.map(s=>[s.id,s])), callers=new Map(), members=new Map();
const push=(map,key,value)=>map.set(key,[...(map.get(key)??[]),value]);
for(const s of graph.symbols){s.calls.forEach(id=>push(callers,id,s.id));if(s.parent)push(members,s.parent,s)}
const list=(title,items)=>items.length?`<p>${title}</p><ul>${items.map(x=>`<li>${x}</li>`).join('')}</ul>`:'';
const more=(kind,key,title)=>`<details data-list="${kind}" data-key="${esc(key)}"><summary>${title}</summary></details>`;
function setting(v){
  if(!v)return 'not set';
  if(v.value!==null)return `<code>${esc(typeof v.value==='string'?v.value:JSON.stringify(v.value))}</code>`;
  return `unresolved: <code>${esc(v.expression)}</code>${v.default===null?'':` (default <code>${esc(v.default)}</code>)`}`;
}
const when=x=>[...(x.conditions??[]),...(x.loops??[])].map(c=>` <code>[${esc(c)}]</code>`).join('');
const remap=r=>(r.from&&r.to?`${setting(r.from)} to ${setting(r.to)}`:`unresolved: <code>${esc(r.expression)}</code>`)+when(r)+' '+source(r.evidence);
function parameter(p){
  if(p.kind==='file')return `file ${setting(p.path)}${p.file?`, in source: ${source(p.file)}`:', not found in source'}${p.rewritten?', rewritten at launch':''}${when(p)} ${source(p.evidence)}`;
  if(p.kind==='value')return `<code>${esc(p.name??'?')}</code> = ${setting(p.value)}${when(p)} ${source(p.evidence)}`;
  return `unresolved: <code>${esc(p.expression)}</code>${when(p)} ${source(p.evidence)}`;
}
const nodeLink=id=>`<button type="button" data-node-link="${esc(id)}">${esc(id)}</button>`;
const configuration=x=>list('Namespaces from the launch file:',x.pushed_namespaces.map(n=>setting(n)+when(n)+' '+source(n.evidence)))
  +list('Remappings:',x.remappings.map(remap))+list('Parameters:',x.parameters.map(parameter));
function instance(i){
  const links=i.implementations.length?i.implementations.map(nodeLink).join(' '):`not known: ${esc(i.implementation_note)}`;
  return `<p>Kind: ${esc(i.kind)}. Launch: ${source(i.evidence)}${i.traced?'':' (not traced to a launch description)'}</p>
<p>Package: ${setting(i.package)}<br>${i.plugin?`Plugin: ${setting(i.plugin)}`:`Executable: ${setting(i.executable)}`}<br>Name: ${setting(i.name)}<br>Namespace: ${setting(i.namespace)}${i.container?`<br>Container: ${setting(i.container)}`:''}</p>`
  +(i.arguments?`<p>Arguments: <code>${esc(i.arguments)}</code></p>`:'')+(i.unpacked_arguments?`<p>More settings, unresolved: <code>${esc(i.unpacked_arguments)}</code></p>`:'')
  +list('Only when, or for each:',[...i.conditions,...i.loops].map(c=>`<code>${esc(c)}</code>`))+configuration(i)
  +`<p>Implementation: ${links}</p>`+list('Evidence for the implementation:',i.implementation_evidence.map(source))
  +list('This launch file is included by:',includers(i.launch_file));
}
function includers(id){
  const own=graph.launch_files.find(f=>f.id===id);
  return graph.launch_files.flatMap(f=>f.includes.filter(x=>x.file&&x.file.path===own.evidence.path).map(x=>include(x)));
}
const include=x=>`${source(x.evidence)}${when(x)}`+list('Arguments:',x.arguments.map(a=>`<code>${esc(a.name??'?')}</code> = ${setting(a.value)}`))+configuration(x);
const label=i=>{const n=i.name??i.plugin??i.executable;return `${esc(n?n.value??n.expression:'?')} <small>${esc(i.launch_file)}</small>`};
const symbolText=s=>s.description?`${esc(s.description.text)} <small>(${esc(s.description.provenance)})</small>`:'<em>No description.</em>';
const short=id=>{const s=byId.get(id);return `<code>${esc(s.name)}</code> ${source(s.evidence)}`};
const symbol=s=>`<p>${symbolText(s)}</p><p>${esc(s.kind)}, ${source(s.evidence)}</p>`+(s.node?`<p>Node: ${nodeLink(s.node)}</p>`:'')
  +list('Inherits from:',s.bases.map(b=>b.symbol?short(b.symbol):`<code>${esc(b.name)}</code>`))
  +list('Uses:',s.calls.map(short))+list('Used by:',(callers.get(s.id)??[]).map(short))
  +list('Calls that the map cannot link:',s.unresolved_calls.map(n=>`<code>${esc(n)}</code>`))
  +(members.get(s.id)??[]).map(entry).join('');
const entry=s=>more('symbol',s.id,`<code>${esc(s.name)}</code>${s.description?'':' (no description)'}`);
const lists={
  launch:()=>graph.launch_files.map(f=>more('file',f.id,esc(f.id))).join(''),
  file:id=>{const f=graph.launch_files.find(x=>x.id===id);return `<p>${source(f.evidence)}</p>`
    +graph.instances.filter(i=>i.launch_file===id).map(i=>more('instance',i.id,label(i))).join('')
    +list('Includes:',f.includes.map(x=>`${setting(x.path)}${x.file?` in source: ${source(x.file)}`:', not found in source'}. At `+include(x)))
    +list('Launch arguments:',f.arguments.map(a=>`<code>${esc(a.name??a.name_expression)}</code>, default ${setting(a.default)} ${source(a.evidence)}`))
    +list('Not interpreted:',f.unresolved.map(u=>`<code>${esc(u.expression)}</code>: ${esc(u.reason)} ${source(u.evidence)}`))
    +list('Included by:',includers(id))},
  instance:id=>instance(graph.instances.find(i=>i.id===id)),
  code:()=>[...new Set(graph.symbols.map(s=>s.id.split('::')[0]))].map(f=>more('source',f,esc(f))).join(''),
  source:f=>graph.symbols.filter(s=>s.id.split('::')[0]===f&&!s.parent).concat(graph.symbols.filter(s=>s.id.split('::')[0]===f&&s.parent&&s.parent.split('::')[0]!==f)).map(entry).join(''),
  symbol:id=>symbol(byId.get(id)),
};
// The toggle event does not bubble, so it is caught on its way down.
document.addEventListener('toggle',event=>{const el=event.target;
  if(el.open&&el.dataset.list&&!el.dataset.filled){el.dataset.filled='1';el.insertAdjacentHTML('beforeend',lists[el.dataset.list](el.dataset.key))}},true);
document.addEventListener('click',event=>{const link=event.target.closest('[data-node-link]');if(!link)return;
  const node=[...document.querySelectorAll('.node')].find(x=>x.dataset.node===link.dataset.nodeLink);
  node.dispatchEvent(new MouseEvent('click'));details.scrollIntoView();details.focus()});
return n=>{
  const instances=graph.instances.filter(i=>i.implementations.includes(n.id)), classes=graph.symbols.filter(s=>s.node===n.id);
  const code=classes.length?classes:graph.symbols.filter(s=>!s.parent&&s.evidence.path===n.evidence.path&&s.evidence.line<=n.evidence.line&&s.end_line>=n.evidence.line);
  return `<h3>Launch instances</h3>${instances.map(i=>more('instance',i.id,label(i))).join('')||'<p>No launch instance is known.</p>'}
<h3>Code</h3>${code.map(entry).join('')||'<p>No function or class is known.</p>'}`;
}})();
"""
