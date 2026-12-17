// Exercise the LuCI module's pure logic and required fields without a browser.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../htdocs/luci-static/resources/view/hkzd.js'), 'utf8');
const moduleBody = source.replace('return view.extend({', 'return view.extend({ summarize, validateMac,');
const values = {};
const fields = {};
class Form {
	section() {
		return {
			tab() {},
			taboption(tab, type, name) {
				return fields[name] = { tab, depends() {}, value() {} };
			},
			formvalue() { return values; }
		};
	}
	render() { return this; }
	parse() { return Promise.resolve(true); }
}
const view = new Function('view', 'rpc', 'E', 'form', 'widgets', 'poll', moduleBody)(
	{ extend: x => x }, { declare() {} }, () => ({}), { Map: Form }, {}, { add() {} }
);

test('requires broker settings only when enabled, and credentials only with login', async () => {
	const map = view.render(null);
	assert.equal(fields.mqtt_password.password, true);
	assert.equal(fields.device_mac.tab, 'device');
	assert.equal(fields.mqtt_host.tab, 'broker');
	assert.equal(fields.expire_after.tab, 'ha');
	values.enabled = '0';
	assert.equal(await map.parse(), true);
	values.enabled = '1';
	await assert.rejects(map.parse(), /MAC/);
	values.device_mac = '020000000001';
	await assert.rejects(map.parse(), /地址/);
	values.mqtt_host = 'broker.invalid';
	values.auth = '1';
	await assert.rejects(map.parse(), /用户名/);
	values.auth = '0';
	assert.equal(await map.parse(), true);
});

test('validates unicast MAC and non-wildcard discovery topics', () => {
	view.render(null);
	for (const v of ['02:00:00:aa:bb:cc', '02-00-00-AA-BB-CC', '020000aabbcc'])
		assert.equal(view.validateMac(null, v), true);
	for (const v of ['00:00', 'ffffffffffff', '000000000000', '02:00-AA:BB:CC:DD'])
		assert.notEqual(view.validateMac(null, v), true);
	assert.equal(fields.discovery_prefix.validate(null, 'custom/ha-1'), true);
	for (const v of ['ha/+', 'ha/#', '/ha', 'ha//foo', 'a'.repeat(129)])
		assert.notEqual(fields.discovery_prefix.validate(null, v), true);
});

test('rejects a stale PID, and separates capture, broker, and expiry', () => {
	const daemon = { pid: 42, running: true };
	const state = { pid: 42, expiry: 180, capturing: true, last_read: 10, reading: { co2: 706 } };
	assert.equal(view.summarize(null, state, 12)[0], '停用');
	assert.equal(view.summarize(daemon, { ...state, pid: 40 }, 12)[1], '读取中');
	assert.equal(view.summarize(daemon, state, 12)[2], '等待发布');
	state.mqtt_error = 'login';
	assert.match(view.summarize(daemon, state, 12)[3], /登录/);
	state.mqtt_error = null;
	state.last_sent = 11;
	assert.match(view.summarize(daemon, state, 12)[2], /确认/);
	assert.equal(view.summarize(daemon, state, 190)[5], true);
	state.capturing = false;
	assert.equal(view.summarize(daemon, state, 191)[1], '接口异常');
});
