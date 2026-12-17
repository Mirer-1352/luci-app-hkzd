'use strict';
'require view';
'require form';
'require rpc';
'require fs';
'require poll';
'require network';
'require tools.widgets as widgets';

const listService = rpc.declare({
	object: 'service', method: 'list', params: [ 'name' ], expect: { '': {} }
});

const systemInfo = rpc.declare({
	object: 'system', method: 'info', expect: { '': {} }
});

const metrics = [
	[ 'pm25', 'PM2.5', 'µg/m³' ], [ 'co2', 'CO₂', 'ppm' ],
	[ 'formaldehyde', '甲醛', 'mg/m³' ], [ 'tvoc', 'TVOC', 'mg/m³' ],
	[ 'temperature', '温度', '°C' ], [ 'humidity', '湿度', '%' ]
];

const failures = {
	login: '登录被拒绝，请核对 MQTT 账号、密码和权限。',
	certificate: '证书校验失败，请核对主机名、系统时间和受信任的 CA。',
	tls: 'TLS 握手失败，请检查加密设置和端口。',
	network: '无法连接或等待超时，请核对地址、端口和网络。',
	dns: '无法解析 MQTT 主机名，请检查 DNS。',
	closed: '服务器关闭了连接，请检查登录、主题权限及是否重复运行。',
	refused: 'MQTT 连接被拒绝，请确认服务器支持 MQTT 3.1.1。',
	ack: '未收到匹配的发布确认，请检查 MQTT 服务。'
};

function age(seconds) {
	const n = Math.max(0, Math.floor(seconds));
	if (n < 60) return n + ' 秒前';
	if (n < 3600) return Math.floor(n / 60) + ' 分钟前';
	if (n < 86400) return Math.floor(n / 3600) + ' 小时前';
	return Math.floor(n / 86400) + ' 天前';
}

function summarize(instance, state, now) {
	if (!instance || !instance.running)
		return [ '停用', '未采集', '未发布', '填写下方设置，勾选启用并保存应用。如果已经启用，请检查系统日志。' ];
	if (!state || state.pid !== instance.pid || !Number.isFinite(now))
		return [ '运行中', '读取中', '读取中', '正在等待本次进程的状态。若持续无数据，请检查 rpcd 权限及日志。' ];
	if (state.config_error)
		return [ '配置异常', '未采集', '未发布', '请检查设备与 MQTT 设置，确认 rpcd 正常运行。' ];

	const seen = Number.isFinite(state.last_read);
	const sent = Number.isFinite(state.last_sent);
	const old = seen && now - state.last_read >= state.expiry;
	const capture = state.capturing === false ? '接口异常' : !seen ? '等待上报' :
		(old ? '已过期 · ' : '') + age(now - state.last_read);
	const publish = state.mqtt_error ? '重试中' : !sent ? '等待发布' :
		(now - state.last_sent >= state.expiry ? '已过期 · ' : '已确认 · ') + age(now - state.last_sent);

	let tip = '';
	if (state.capturing === false)
		tip = '打开采集接口失败，服务会自动重试。请确认接口存在并支持以太网报文。';
	else if (state.mqtt_error)
		tip = (failures[state.mqtt_error] || '发布失败。') + ' 将在新的上报到达时重试。';
	else if (!seen || old)
		tip = '请确认仪器正在联网采样，接口能看到其上报，且 MAC 和可选的 IPv4 与设备一致。';
	else if (!sent)
		tip = '已识别有效读数，正在等待 MQTT 服务器确认。';

	return [ '运行中', capture, publish, tip, seen ? state.reading : null, old ];
}

function draw(panel, summary, legacy) {
	const [service, capture, publish, tip, reading, old] = summary;
	const row = E('div', { 'class': 'hkzd-row hkzd-health' });
	[ [ '服务', service ], [ '最近上报', capture ], [ 'MQTT 发布', publish ] ].forEach(function(item) {
		const level = /异常|过期|重试/.test(item[1]) ? 'issue' :
			/停用|等待|未采集|未发布|读取中/.test(item[1]) ? 'idle' : 'ok';
		row.appendChild(E('div', { 'data-level': level }, [
			E('small', {}, [item[0]]), E('strong', {}, [item[1]])
		]));
	});
	panel.replaceChildren(row);
	if (legacy)
		panel.appendChild(E('p', { 'class': 'alert-message warning' },
			[ '检测到旧版 hkzd-b6a 正在运行。同一台仪器只应启用一个转发服务。' ]));
	if (tip)
		panel.appendChild(E('p', { 'class': 'hkzd-tip' }, [tip]));
	if (!reading)
		return;
	const values = E('div', { 'class': 'hkzd-row hkzd-values' });
	metrics.forEach(function(item) {
		const value = reading[item[0]];
		values.appendChild(E('div', {}, [
			E('small', {}, [item[1]]),
			E('strong', {}, [Number.isFinite(value) ? String(value) : '—']),
			' ' + item[2]
		]));
	});
	if (old)
		panel.appendChild(E('small', {}, ['下方为上次读数，已过期']));
	panel.appendChild(values);
}

async function refresh(panel) {
	try {
		const [services, info, state, legacy] = await Promise.all([
			listService('hkzd'), systemInfo(),
			L.resolveDefault(fs.read('/tmp/run/hkzd/status.json').then(JSON.parse), null),
			L.resolveDefault(listService('hkzd-b6a'), {})
		]);
		const instance = services.hkzd && services.hkzd.instances && services.hkzd.instances.bridge;
		const previous = legacy['hkzd-b6a'] && legacy['hkzd-b6a'].instances;
		draw(panel, summarize(instance, state, info.uptime),
			previous && Object.keys(previous).some(function(k) { return previous[k].running; }));
	}
	catch (e) {
		panel.textContent = '暂时无法读取状态，请检查 rpcd 服务和访问权限。';
	}
}

function validateMac(section, value) {
	const compact = value.replace(/[:-]/g, '');
	return !value || (/^(?:[0-9a-f]{12}|(?:[0-9a-f]{2}:){5}[0-9a-f]{2}|(?:[0-9a-f]{2}-){5}[0-9a-f]{2})$/i.test(value)
		&& compact !== '000000000000' && !(parseInt(compact.slice(0, 2), 16) & 1))
		|| '请填写有效的单播 MAC，可用冒号、短横线或连续的 12 位十六进制。';
}

return view.extend({
	load: function() {
		return L.resolveDefault(network.getHostHints(), null);
	},

	render: function(hosts) {
		const m = new form.Map('hkzd', '海克智动 · HK-B6A',
			'从局域网接口读取仪器上报，通过 MQTT 自动发现接入 Home Assistant。状态每 5 秒刷新，设置在保存并应用后生效。');
		const panel = E('div', { 'id': 'hkzd-status', 'class': 'cbi-section' }, ['正在读取服务状态…']);
		const overview = m.section(form.TypedSection, '_status');
		overview.render = function() {
			return E('div', {}, [
				E('style', {}, [
					'#hkzd-status .hkzd-row{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:.75rem;padding:.6rem 0}' +
					'#hkzd-status .hkzd-row>div{padding:.3rem .7rem;border-inline-start:2px solid #369d94;overflow-wrap:anywhere}' +
					'#hkzd-status [data-level=idle]{border-color:#93999f}' +
					'#hkzd-status [data-level=issue]{border-color:#d88b18}' +
					'#hkzd-status small{display:block;opacity:.8;margin-bottom:.35rem;font-size:.94em}' +
					'#hkzd-status .hkzd-tip{margin:.5rem 0;line-height:1.65}' +
					'#hkzd-status .hkzd-values{grid-template-columns:repeat(auto-fit,minmax(8rem,1fr))}' +
					'#hkzd-status .hkzd-values strong{font-size:1.45em;font-variant-numeric:tabular-nums}' +
					'@media(max-width:490px){#hkzd-status .hkzd-health{grid-template-columns:1fr 1fr 1.5fr;gap:.2rem}' +
					'#hkzd-status .hkzd-health>div{padding:.3rem .4rem}}'
				]),
				panel
			]);
		};

		const s = m.section(form.NamedSection, 'main', 'bridge');
		s.addremove = false;
		s.tab('device', '监测仪');
		s.tab('broker', 'MQTT 服务器');
		s.tab('ha', 'Home Assistant');

		let o = s.taboption('device', form.Flag, 'enabled', '启用转发',
			'初次启用前请同时填写 MQTT 服务器页。停用后保留设置和 HA 实体。');
		o.rmempty = false;

		o = s.taboption('device', widgets.DeviceSelect, 'interface', '采集接口',
			'选择仪器上报经过的局域网设备，通常是 LAN 网桥。');
		o.default = 'br-lan';
		o.noaliases = true;
		o.nocreate = true;
		o.rmempty = false;

		o = s.taboption('device', form.Value, 'device_mac', '仪器 MAC',
			'按仪器标签核对，可从本机已知主机选择或手动输入。');
		o.validate = validateMac;
		if (hosts)
			hosts.getMACHints().forEach(function(pair) {
				const ip = hosts.getIPAddrByMACAddr(pair[0]);
				if (validateMac(null, pair[0]) === true)
					o.value(pair[0], pair[0] + (ip ? '  (' + ip + ')' : ''));
			});

		o = s.taboption('device', form.Value, 'device_ip', '限定仪器 IPv4',
			'可留空，适合 DHCP 动态分配地址。填写后仅处理指定 IP 且 MAC 匹配的上报。');
		o.datatype = 'ip4addr("nomask")';

		o = s.taboption('broker', form.Value, 'mqtt_host', '服务器地址',
			'填写 MQTT 服务器的 IP 或域名，不含协议、端口或路径。');
		o.datatype = 'host';

		o = s.taboption('broker', form.Value, 'mqtt_port', '端口');
		o.datatype = 'and(uinteger,range(1,65535))';
		o.default = '1883';
		o.rmempty = false;

		o = s.taboption('broker', form.Flag, 'tls', '使用 TLS',
			'启用时校验证书和主机名，常用端口为 8883，请自行调整。明文连接仅建议在可信局域网或加密隧道内使用。');
		o.rmempty = false;

		o = s.taboption('broker', form.Flag, 'auth', '账号认证',
			'建议使用专用 MQTT 登录。仅在服务器允许匿名发布时关闭，保存后清除已填账号和密码。');
		o.default = '1';
		o.rmempty = false;

		o = s.taboption('broker', form.Value, 'mqtt_user', '用户名');
		o.depends('auth', '1');
		o.datatype = 'maxlength(128)';

		o = s.taboption('broker', form.Value, 'mqtt_password', '密码',
			'凭据以明文保存在路由器本地 UCI 中。请仅向可信管理员授权，并保护配置备份。');
		o.password = true;
		o.depends('auth', '1');
		o.datatype = 'maxlength(512)';

		o = s.taboption('ha', form.Value, 'name', '设备名称', '用于 MQTT 自动发现，不影响基于 MAC 生成的实体唯一 ID。');
		o.placeholder = '海克智动 HK-B6A';
		o.datatype = 'maxlength(128)';

		o = s.taboption('ha', form.Value, 'discovery_prefix', '发现主题前缀',
			'与 HA 的 MQTT 集成保持一致。更改前缀不会自动删除旧的保留主题。');
		o.default = 'homeassistant';
		o.rmempty = false;
		o.validate = function(section, value) {
			return (value.length <= 128 && /^[\w.-]+(?:\/[\w.-]+)*$/.test(value))
				|| '请使用字母、数字、下划线、点或短横线，多级主题用单个斜线分隔。';
		};

		o = s.taboption('ha', form.Value, 'expire_after', '失效时间（秒）',
			'超过此时间没有新读数时，HA 将对应传感器标记为不可用。可填 10 至 86400。');
		o.default = '180';
		o.datatype = 'and(uinteger,range(10,86400))';
		o.rmempty = false;

		const parse = m.parse;
		m.parse = function() {
			const v = s.formvalue('main');
			if (v.enabled === '1') {
				if (!v.device_mac) return Promise.reject(new Error('请在“监测仪”中填写仪器 MAC。'));
				if (!v.mqtt_host) return Promise.reject(new Error('请在“MQTT 服务器”中填写服务器地址。'));
				if (v.auth === '1' && (!v.mqtt_user || !v.mqtt_password))
					return Promise.reject(new Error('请在“MQTT 服务器”中填写用户名和密码，或关闭账号认证。'));
			}
			return parse.call(this);
		};

		poll.add(function() { return refresh(panel); }, 5);
		return m.render();
	}
});
