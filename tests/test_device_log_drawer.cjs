const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../frontend/app.js'), 'utf8');
const boot = "document.addEventListener('DOMContentLoaded', boot);";

function fixture() {
  const body = {
    innerHTML: '',
    replaceChildren(node) { this.child = node; },
    get text() { return this.child?.textContent ?? this.innerHTML; },
  };
  const requests = [];
  const context = {
    document: {
      querySelectorAll: () => [],
      querySelector: (selector) => selector === '#drawer-body' ? body : null,
      createElement: () => ({ textContent: '', className: '' }),
    },
    localStorage: { getItem: () => null },
    window: { addEventListener() {} },
  };
  assert.ok(source.includes(boot));
  vm.runInNewContext(source.replace(boot, 'globalThis.drawer = { state, renderDrawerBody };'), context);
  function show(host, reply) {
    context.drawer.state.drawer = { open: true, kind: 'device', tab: 'logs', data: host };
    context.fetch = async (url) => {
      requests.push(new URL(url, 'https://fixture.invalid'));
      return { ok: true, json: async () => reply };
    };
    return context.drawer.renderDrawerBody();
  }
  return { body, requests, show };
}

test('device drawer displays log lines in order as text, preserving blanks and markup', async () => {
  const ui = fixture();
  for (const host of ['book', 'mini']) {
    await ui.show(host, { ok: true, lines: ['first <fixture>', '', 'third & last'], content: 'legacy' });
    assert.equal(ui.body.text, 'first <fixture>\n\nthird & last');
    assert.equal(ui.body.child.className, 'log-box');
    assert.equal(ui.requests.at(-1).searchParams.get('host'), host);
  }
});

test('empty logs, failed reads, and older text responses have distinct results', async () => {
  const ui = fixture();
  const cases = [
    [{ ok: true, lines: [], content: 'old' }, '暂无日志'],
    [{ ok: false, lines: [] }, '日志读取失败'],
    [{ ok: true }, '日志读取失败'],
    [{ ok: true, text: '' }, '暂无日志'],
    [{ content: 'older content' }, 'older content'],
    [{ text: 'older text' }, 'older text'],
  ];
  for (const [reply, expected] of cases) {
    await ui.show('mini', reply);
    assert.equal(ui.body.text, expected);
  }
  await ui.show('mini', Promise.reject(new Error('fixture offline')));
  assert.equal(ui.body.text, '日志读取失败');
});

test('a late Mini response cannot overwrite the newly opened Book drawer', async () => {
  const ui = fixture();
  let finish;
  const pending = new Promise((resolve) => { finish = resolve; });
  const first = ui.show('mini', pending);
  await ui.show('book', { ok: true, lines: ['book fixture'] });
  finish({ ok: true, lines: ['mini fixture'] });
  await first;
  assert.equal(ui.body.text, 'book fixture');
});
