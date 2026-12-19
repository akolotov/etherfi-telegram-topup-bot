const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');
const { resolve } = require('node:path');

const source = readFileSync(resolve(__dirname, '../src/etherfi_bot/static/mini_app/app.js'), 'utf8');
const settle = () => new Promise(resolve => setImmediate(resolve));
const context = {
  maximum_amount: '1000', target_balance: '10', safe_balance: '1000',
  preset_amounts: ['250', '500'],
};
const pending = { error: 'A Safe transaction is already pending', code: 'safe_tx_pending' };

function app() {
  const elements = new Map();
  const calls = [];
  const responses = [];
  function element(id) {
    if (!elements.has(id)) elements.set(id, {
      hidden: ['check-status', 'form'].includes(id), disabled: false,
      value: '', textContent: '', children: [], listeners: {},
      classList: { toggle() {}, remove() {} },
      addEventListener(name, callback) { this.listeners[name] = callback; },
      appendChild(child) { this.children.push(child); },
      replaceChildren() { this.children = []; },
    });
    return elements.get(id);
  }
  responses.push({ status: 400, body: pending });
  runInNewContext(source, {
    window: { Telegram: { WebApp: { initData: 'signed-data', ready() {}, expand() {} } } },
    location: { pathname: '/apps/bot/topup/' },
    document: {
      getElementById: element,
      querySelectorAll: () => [],
      createElement: () => element(Symbol()),
    },
    Intl,
    fetch: async (url, options) => {
      calls.push({ url, options });
      let response = responses.shift();
      assert.ok(response, 'unexpected request');
      if (typeof response === 'function') response = await response();
      return { ok: response.status === 200, json: async () => response.body };
    },
  });
  return { element, calls, responses };
}

test('pending refresh blocks duplicate clicks, then opens form with fresh balances', async () => {
  const ui = app();
  await settle();
  const button = ui.element('check-status');
  assert.equal(button.hidden, false);
  assert.equal(ui.element('form').hidden, true);
  let release;
  ui.responses.push(() => new Promise(resolve => { release = resolve; }));
  const click = button.listeners.click();
  assert.equal(button.disabled, true);
  assert.equal(button.textContent, 'Checking…');
  await button.listeners.click();
  assert.equal(ui.calls.length, 2);
  release({ status: 200, body: { pending: true } });
  await click;
  assert.equal(button.disabled, false);
  assert.equal(ui.element('loading').textContent, 'The Safe transaction is still pending.');
  ui.responses.push({ status: 200, body: { pending: false } }, { status: 200, body: context });
  await button.listeners.click();
  assert.equal(button.hidden, true);
  assert.equal(ui.element('form').hidden, false);
  assert.equal(ui.element('presets').children.length, 2);
  assert.equal(ui.element('safe-balance').textContent, '1,000');
  assert.equal(ui.calls[1].options.method, 'POST');
  assert.equal(ui.calls[1].options.headers.Authorization, 'tma signed-data');
});

test('Safe errors and balance reload failures allow retry without duplicate presets', async () => {
  const ui = app();
  await settle();
  const button = ui.element('check-status');
  ui.responses.push({ status: 400, body: { code: 'safe_status_unavailable', error: 'unavailable' } });
  await button.listeners.click();
  assert.equal(ui.element('loading').textContent, 'Could not check the transaction status. Try again.');
  assert.equal(button.disabled, false);
  ui.responses.push({ status: 200, body: { pending: false } }, { status: 400, body: { error: 'Could not refresh the card balance' } });
  await button.listeners.click();
  assert.equal(button.hidden, false);
  assert.equal(button.disabled, false);
  for (let i = 0; i < 2; i++) {
    ui.responses.push({ status: 200, body: { pending: false } }, { status: 200, body: context });
    await button.listeners.click();
    assert.equal(ui.element('presets').children.length, 2);
  }
});

for (const path of ['refresh-status', 'context']) {
  test(`expired Telegram authorization during ${path} asks the user to reopen the app`, async () => {
    const ui = app();
    await settle();
    const button = ui.element('check-status');
    assert.equal(button.hidden, false);
    if (path === 'context') {
      ui.responses.push({ status: 200, body: { pending: false } });
    }
    const message = 'Telegram authorization has expired. Reopen the Mini App in Telegram.';
    ui.responses.push({ status: 401, body: { code: 'telegram_auth_expired', error: message } });
    await button.listeners.click();
    assert.equal(button.hidden, true);
    assert.equal(ui.element('form').hidden, true);
    assert.equal(ui.element('loading').hidden, false);
    assert.equal(ui.element('loading').textContent, message);
  });
}
