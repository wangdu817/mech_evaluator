const ipc = window.__TAURI_INTERNALS__;
const invoke = (name, input) => ipc.invoke(name, { input });
const $ = id => document.getElementById(id);
const bindingOf = page => Object.fromEntries(
  ['edit_seq','draft_ref','scope_version','project_revision'].map(key => [key, page[key]])
);
const rowKey = r => JSON.stringify([r.input_id,r.sha256,r.group_id,r.point_index]);
let session, streamEpoch, last, running = false, dirty = false, auditKey;
const queue = [];
function on(name, fn) {
  const handler = ipc.transformCallback(event => fn(event.payload));
  return ipc.invoke('plugin:event|listen', { event: name, target: {kind:'Any'}, handler });
}
async function refresh() {
  const shot = await invoke('workspace_snapshot', {session});
  const sim = shot.state.simulations[0];
  if (!sim) throw {code:'EmptyWorkspace'};
  const identity = {session, project_id: sim.project_id, simulation_id:sim.simulation_id};
  const expected = {
    edit_seq:sim.edit_seq, draft_ref:sim.draft_ref, scope_version:sim.scope_version, project_revision:sim.logical_revision
  };
  if (JSON.stringify(expected) === auditKey) return shot;
  let cursor = null, mechanism_cursor = null, rows = [], mechanisms = [], binding = expected, first = true, known = false;
  do {
    const page = await invoke('draft_selection_page', {...identity,binding,cursor,mechanism_cursor,limit:256});
    known = page.selection_known;
    binding = bindingOf(page);
    if (first || cursor) rows.push(...page.rows);
    if (first || mechanism_cursor) mechanisms.push(...page.mechanisms);
    cursor = first || cursor ? page.next_cursor : null;
    mechanism_cursor = first || mechanism_cursor ? page.mechanism_next_cursor : null;
    first = false;
  } while (cursor || mechanism_cursor);
  const scope = { ...identity, scope_version: binding.scope_version, limit:256 };
  const tree = new Map();
  async function collect(parent_id) {
    let cursor = null, items = [];
    do {
      const page = await invoke('scope_page', {...scope,parent_id,cursor});
      items.push(...page.items);
      cursor = page.next_cursor;
    } while (cursor);
    tree.set(parent_id, items);
    for (const node of items) if (node.child_count) await collect(node.id);
  }
  await collect('root');
  const selected = new Set(rows.map(rowKey));
  const shown = [];
  function renderBranch(parent, list) {
    for (const node of tree.get(parent) ?? []) {
      const element = document.createElement('li');
      element.setAttribute('role','treeitem');
      if (node.row) {
        const row = node.row.point_index;
        const on = selected.has(rowKey(node.row));
        element.textContent = '树行 ' + row + (known ? (on ? ' 已选' : ' 未选') : ' 选择未知');
        element.setAttribute('aria-checked', on);
        shown.push([row, on]);
      } else {
        element.textContent = node.label;
        const branch = document.createElement('ul');
        branch.setAttribute('role','group');
        renderBranch(node.id, branch);
        element.append(branch);
      }
      list.append(element);
    }
  }
  const fragment = document.createDocumentFragment();
  renderBranch('root', fragment);
  $('tree').replaceChildren(fragment);
  $('table').replaceChildren(...shown.map(([index,on]) => {
    const row = document.createElement('tr');
    row.insertCell().textContent = '表行 ' + index;
    row.insertCell().textContent = known ? (on ? '已选' : '未选') : '未知';
    return row;
  }));
  $('selection').textContent = known
    ? 'B 代 ' + binding.edit_seq + ' · 已选原始行 ' + rows.map(r=>r.point_index).join(',') + ' · 机理 ' + mechanisms.join(',')
    : 'B 选集未知';
  auditKey = JSON.stringify(expected);
  return shot;
}
async function drain() {
  dirty = true;
  if (running) return;
  running = true;
  try {
    while (dirty) {
      dirty = false;
      const batch = queue.splice(0).filter(frame=>frame.epoch===streamEpoch);
      await refresh();
      for (const frame of batch) {
        if (BigInt(frame.item.seq) === BigInt(last)+1n) last = frame.item.seq;
        else if (BigInt(frame.item.seq)>BigInt(last)) throw {code:'SnapshotRequired'};
      }
      if (batch.length) {
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        await invoke('ack_events', {session,epoch:streamEpoch,seq:last});
      }
      $('connection').textContent = 'L2 已连接';
    }
  } catch (e) {
    $('connection').textContent = 'L2 · ' + (e.code ?? String(e));
  } finally { running = false; }
}
try {
  await Promise.all([
    on('l2-workspace', frame=>{ queue.push(frame); if (streamEpoch) void drain() }),
    on('l2-link', frame=>{ if (frame.state === 'lost') $('connection').textContent = 'L2 连接中断' }),
    on('l2-reset', ()=>{ $('connection').textContent = 'L2 需要重新同步' }),
  ]);
  const connected = await invoke('connect_workspace', {});
  session = connected.session;
  last = connected.snapshot.last_event_seq;
  await refresh();
  streamEpoch = await invoke('watch_events',{session,cursor:last});
  void drain();
} catch (e) {
  $('connection').textContent = 'L2 · ' + (e.code ?? String(e)) + (e.reason ? ' · '+e.reason : '');
} finally {
  await document.fonts.ready;
  await invoke('frame_ready',{ready:true,epoch:'1'});
}
