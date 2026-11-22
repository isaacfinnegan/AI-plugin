const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// A minimal DOM keeps the tests dependency-free while executing the actual panel.
class Element {
  constructor(tag = '') { this.tag = tag; this.children = []; this.isConnected = true; }
  appendChild(child) { this.children.push(child); return child; }
  replaceChildren() { this.children = []; }
  setAttribute() {}
  attachShadow() { this.shadowRoot = new Element('shadow'); }
}
let Panel;
const source = fs.readFileSync(path.join(__dirname, '../../custom_components/ai_plugin/frontend/history-panel.js'), 'utf8');
vm.runInNewContext(source, {
  HTMLElement: Element,
  customElements: { define(_name, klass) { Panel = klass; } },
  document: { createElement: tag => new Element(tag) },
  window: { confirm: () => true },
});

const plain = value => JSON.parse(JSON.stringify(value));
const flush = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
function setup() {
  const pending = [];
  const panel = new Panel();
  panel._hass = { user: { is_admin: true }, callWS(message) {
    const d = deferred(); pending.push({ message, ...d }); return d.promise;
  } };
  panel.entry = 'one';
  return { panel, pending };
}
const entries = [{ entry_id: 'one', title: 'One' }, { entry_id: 'two', title: 'Two' }];
const summary = id => ({ group_id: id, last_activity: 'now', turn_count: 1, last_state: 'active' });
const group = (id, prompt) => ({ group_id: id, turns: [{ started: 'now', state: 'active', elapsed_ms: 1, prompt, partial: '', final: null, events: [], events_dropped: 0 }] });
const list = groups => ({ entries, groups });

function button(panel, text) {
  const visit = el => el.tag === 'button' && el.textContent === text ? el : el.children.map(visit).find(Boolean);
  return visit(panel.shadowRoot);
}
function select(panel) {
  const visit = el => el.tag === 'select' ? el : el.children.map(visit).find(Boolean);
  return visit(panel.shadowRoot);
}

test('clear invalidates an independent pending refresh, and reloads after clear', async () => {
  const { panel, pending } = setup();
  panel.groups = [summary('old')];
  panel.group = group('old', 'private');
  const refresh = panel.loadEntries();
  const clear = panel.clearHistory();
  assert.equal(pending[0].message.type, 'ai_plugin/history/list');
  assert.equal(pending[1].message.type, 'ai_plugin/history/clear');
  assert.equal(panel.group, null);
  pending[0].resolve(list([summary('old')]));
  await refresh;
  assert.deepEqual(plain(panel.groups), []);
  pending[1].resolve({ cleared: true });
  await flush();
  assert.equal(pending[2].message.type, 'ai_plugin/history/list');
  pending[2].resolve(list([]));
  await clear;
  assert.equal(panel.group, null);
  assert.equal(panel.groups.length, 0);
});

test('refresh after clear starts cannot resurrect data when clear completes', async () => {
  const { panel, pending } = setup();
  const clear = panel.clearHistory();
  const refresh = panel.loadEntries();
  pending[0].resolve({ cleared: true });
  await flush();
  pending[1].resolve(list([summary('old')]));
  await refresh;
  assert.equal(panel.groups.length, 0);
  pending[2].resolve(list([]));
  await clear;
  assert.equal(panel.groups.length, 0);
});

test('switching entries discards a pending conversation response', async () => {
  const { panel, pending } = setup();
  panel.entries = entries;
  panel.render();
  const old = panel.selectGroup('old');
  const selector = select(panel);
  selector.value = 'two';
  selector.onchange();
  assert.equal(pending[1].message.entry_id, 'two');
  pending[0].resolve({ group: group('old', 'private') });
  await old;
  assert.equal(panel.group, null);
  pending[1].resolve(list([summary('new')]));
  await flush();
  assert.equal(panel.entry, 'two');
  assert.equal(panel.groups[0].group_id, 'new');
});

test('unmount discards pending detail and refresh responses', async () => {
  const { panel, pending } = setup();
  const detail = panel.selectGroup('old');
  const refresh = panel.loadEntries();
  panel.isConnected = false;
  panel.disconnectedCallback();
  pending[0].resolve({ group: group('old', 'private') });
  pending[1].resolve(list([summary('old')]));
  await Promise.all([detail, refresh]);
  assert.equal(panel.group, null);
  assert.equal(panel.groups.length, 0);
});

test('refresh reloads selected detail with current data', async () => {
  const { panel, pending } = setup();
  panel.groups = [summary('g')];
  panel.group = group('g', 'before');
  panel.render();
  const refresh = button(panel, 'Refresh').onclick();
  pending[0].resolve(list([summary('g')]));
  await flush();
  assert.equal(pending[1].message.type, 'ai_plugin/history/get');
  assert.equal(pending[1].message.group_id, 'g');
  pending[1].resolve({ group: group('g', 'after') });
  await refresh;
  assert.equal(panel.group.turns[0].prompt, 'after');
});

const gone = () => Object.assign(new Error('Not found'), { code: 'not_found' });
const texts = panel => {
  const out = [];
  const visit = el => { if (el.textContent) out.push(el.textContent); el.children.forEach(visit); };
  visit(panel.shadowRoot);
  return out.join('\n');
};

test('unloaded selected entry discards transcript and falls back to unscoped list', async () => {
  const { panel, pending } = setup();
  panel.entries = entries;
  panel.groups = [summary('a')];
  panel.group = group('a', 'secret from A');
  panel.render();
  const refresh = panel.loadEntries();
  assert.equal(pending[0].message.entry_id, 'one');
  pending[0].reject(gone());
  await flush();
  assert.equal(panel.group, null);
  assert.deepEqual(plain(panel.groups), []);
  assert.ok(!texts(panel).includes('secret from A'));
  assert.equal(pending[1].message.type, 'ai_plugin/history/list');
  assert.equal('entry_id' in pending[1].message, false);
  pending[1].resolve({ entries: [entries[1]] });
  await flush();
  assert.equal(panel.entry, 'two');
  assert.equal(pending[2].message.entry_id, 'two');
  pending[2].resolve(list([summary('b')]));
  await refresh;
  await flush();
  assert.equal(panel.groups[0].group_id, 'b');
  assert.equal(panel.group, null);
});

test('unloaded last entry leaves empty state and no loop', async () => {
  const { panel, pending } = setup();
  panel.groups = [summary('a')];
  panel.group = group('a', 'secret');
  const refresh = panel.loadEntries();
  pending[0].reject(gone());
  await flush();
  pending[1].resolve({ entries: [] });
  await refresh;
  await flush();
  assert.equal(pending.length, 2);
  assert.equal(panel.entry, '');
  assert.equal(panel.group, null);
  assert.deepEqual(plain(panel.groups), []);
});

test('persistent not_found cannot loop forever', async () => {
  const { panel, pending } = setup();
  const refresh = panel.loadEntries();
  pending[0].reject(gone());
  await flush();
  pending[1].resolve({ entries });
  await flush();
  pending[2].reject(gone());
  await refresh;
  await flush();
  assert.equal(pending.length, 3);
  assert.deepEqual(plain(panel.groups), []);
});

test('other list failure also discards displayed transcript', async () => {
  const { panel, pending } = setup();
  panel.groups = [summary('a')];
  panel.group = group('a', 'secret');
  const refresh = panel.loadEntries();
  pending[0].reject(new Error('offline'));
  await refresh;
  assert.equal(panel.group, null);
  assert.deepEqual(plain(panel.groups), []);
});

test('detail not_found re-checks which entries are still loaded', async () => {
  const { panel, pending } = setup();
  const detail = panel.selectGroup('a');
  pending[0].reject(gone());
  await flush();
  assert.equal(panel.group, null);
  assert.equal(pending[1].message.type, 'ai_plugin/history/list');
  pending[1].resolve({ entries: [] });
  await detail;
});

function hassFor(user, pending) {
  return { user, callWS(message) { const d = deferred(); pending.push({ message, ...d }); return d.promise; } };
}

test('losing admin synchronously invalidates reads and renders denied before anything else', async () => {
  const pending = [];
  const panel = new Panel();
  panel.hass = hassFor({ id: 'u1', is_admin: true }, pending);
  pending[0].resolve({ entries });
  await flush();
  pending[1].resolve(list([summary('a')]));
  await flush();
  panel.group = group('a', 'secret');
  panel.render();
  assert.ok(texts(panel).includes('secret'));
  const inflight = panel.loadEntries();
  const detail = panel.selectGroup('a');
  const before = pending.length;
  panel.hass = hassFor({ id: 'u1', is_admin: false }, pending);
  // Synchronous: no await between the assignment and these assertions.
  assert.equal(panel.group, null);
  assert.deepEqual(plain(panel.groups), []);
  assert.deepEqual(plain(panel.entries), []);
  assert.equal(panel.entry, '');
  assert.ok(!texts(panel).includes('secret'));
  assert.ok(texts(panel).includes('Administrator access required.'));
  pending[before - 2].resolve(list([summary('late')]));
  pending[before - 1].resolve({ group: group('a', 'late secret') });
  await Promise.all([inflight, detail]);
  assert.equal(panel.group, null);
  assert.deepEqual(plain(panel.groups), []);
  assert.equal(pending.length, before);
  assert.ok(!texts(panel).includes('late'));
});

test('user identity change clears state first, then loads the new identity', async () => {
  const pending = [];
  const panel = new Panel();
  panel.hass = hassFor({ id: 'u1', is_admin: true }, pending);
  pending[0].resolve({ entries });
  await flush();
  pending[1].resolve(list([summary('a')]));
  await flush();
  panel.group = group('a', 'secret of u1');
  panel.render();
  const inflight = panel.selectGroup('a');
  const before = pending.length;
  panel.hass = hassFor({ id: 'u2', is_admin: true }, pending);
  assert.equal(panel.group, null);
  assert.deepEqual(plain(panel.groups), []);
  assert.equal(panel.entry, '');
  assert.ok(!texts(panel).includes('secret of u1'));
  assert.equal(pending[before].message.type, 'ai_plugin/history/list');
  assert.equal('entry_id' in pending[before].message, false);
  pending[before - 1].resolve({ group: group('a', 'stale u1 data') });
  await inflight;
  assert.equal(panel.group, null);
  pending[before].resolve({ entries: [entries[1]] });
  await flush();
  assert.equal(panel.entry, 'two');
});

test('routine hass refreshes for the same admin do not reset or reload', async () => {
  const pending = [];
  const panel = new Panel();
  panel.hass = hassFor({ id: 'u1', is_admin: true }, pending);
  pending[0].resolve({ entries });
  await flush();
  pending[1].resolve(list([summary('a')]));
  await flush();
  const count = pending.length;
  panel.hass = hassFor({ id: 'u1', is_admin: true }, pending);
  assert.equal(pending.length, count);
  assert.equal(panel.groups.length, 1);
  assert.equal(panel.entry, 'one');
});

test('a clear started by a previous identity cannot reload for the new one', async () => {
  const pending = [];
  const panel = new Panel();
  panel.hass = hassFor({ id: 'u1', is_admin: true }, pending);
  pending[0].resolve({ entries });
  await flush();
  pending[1].resolve(list([]));
  await flush();
  const clear = panel.clearHistory();
  const clearCall = pending[pending.length - 1];
  assert.equal(clearCall.message.type, 'ai_plugin/history/clear');
  panel.hass = hassFor({ id: 'u2', is_admin: true }, pending);
  const count = pending.length;
  clearCall.resolve({ cleared: true });
  await clear;
  assert.equal(pending.length, count);
});
