// ZWO ASI camera page (device-web-ui kit). Endpoints: hub/devserver.py (status.json = AsiApp.status, POST control).
K.init({ storePrefix: 'zwoasi-' });
const $ = K.$, esc = K.esc;
let last = null, busy = false, setShown = '', setDirty = false;
const post = (url, data) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-Hub-Page': '1' },
  body: new URLSearchParams(Object.assign({ override: 1 }, data || {})).toString() });   // the driver checks who may
const row = (k, v) => `<tr><td class="mut">${k}</td><td>${v}</td></tr>`;
const yn = (v) => (v ? 'yes' : 'no');
const deg = (v) => (v == null ? '—' : `${(+v).toFixed(1)} °C`);
const secs = (v) => (v == null ? '—' : v >= 1 ? `${+v.toFixed(3)} s` : `${+(v * 1000).toFixed(3)} ms`);

async function tick() {
  let s;
  try { s = await K.getJSON('status.json'); }
  catch (e) { $('sub').textContent = 'connection lost'; K.pill('link', 'hub not running', 'bad'); K.pill('client', '…'); return; }
  last = s;
  K.versionWatch(s.build);
  const z = s.sensor || {};
  $('name').textContent = s.name + (s.simulated ? ' (simulated)' : '');
  $('sub').textContent = `${z.width ? z.width + '×' + z.height : ''}${z.pixel_um ? ' · ' + z.pixel_um + ' µm' : ''}${z.color == null ? '' : z.color ? ' · colour (' + z.bayer + ')' : ' · mono'} · driver ${s.build}`;
  K.pill('link', s.up ? 'connected' : s.lost ? 'not found' : 'not answering', s.up ? 'ok' : 'bad');
  K.pill('client', s.client ? 'Alpaca client connected' : 'no Alpaca client', s.client ? 'ok' : '');
  const st = s.state_class == 'ok' ? '' : s.state_class;
  const e = s.exposure;
  $('tiles').innerHTML = [
    K.tile('Camera', esc(s.camera_state || '—'), e ? `${secs(e.secs)} ${e.light ? 'light' : 'dark'} · ${s.percent} %` : s.exp_error ? esc(s.exp_error) : '', s.exp_error ? 'bad' : ''),
    K.tile('Sensor', deg(s.temperature), s.cooled ? (s.cooler_on ? `cooler ${s.cooler_power} % · target ${deg(s.target)}` : 'cooler off') : 'no cooler', ''),
    K.tile('State', esc(s.state), s.warmup ? `warming for ${Math.round(s.warmup.since / 60)} min` : s.warmup_note ? 'warm-up ' + esc(s.warmup_note) : '', st),
    K.tile('Gain · offset', `${s.gain == null ? '—' : s.gain} · ${s.offset == null ? '—' : s.offset}`, `bin ${s.area.bin} · ${s.area.w}×${s.area.h}`),
  ].join('');
  $('pinbar').innerHTML = `<span>${esc(s.name)} <b>${deg(s.temperature)}</b></span><span class="${st}">${esc(s.state)}</span>`;
  $('dt').innerHTML = row('Model', esc(s.model || '—')) +
    (s.alias ? row('Custom ID', esc(s.alias) + ' <span class="mut">(set with ZWO\'s own tools)</span>') : '') +
    row('Serial', esc(s.serial) + (s.has_serial ? '' : ' <span class="mut">(no serial: made from the SDK ID)</span>')) +
    row('ZWO SDK', esc(s.sdk || '—') + (s.sdk_id != null ? ` <span class="mut">· ID ${s.sdk_id}</span>` : '')) +
    row('Sensor', `${z.width}×${z.height} · ${z.pixel_um} µm · ${z.bit_depth}-bit · ${z.e_per_adu} e⁻/ADU`) +
    row('Binning', (z.bins || []).join(', ')) + row('Guide port (ST-4)', yn(z.st4)) + row('Cooler', yn(z.cooler)) +
    row('USB', z.usb3 ? 'USB 3' : 'USB 2') + row('Alpaca', `Camera · <span class="mut">${esc(s.uid)}</span>`) +    (s.error ? row('Last problem', `<span class="warn">${esc(s.error)}</span>`) : '');
  const f = s.frame;
  $('ft').innerHTML = !f ? row('Frame', '<span class="mut">none yet</span>') :
    row('Taken', `${esc(f.time || '')} · ${secs(f.secs)} ${f.light ? 'light' : 'dark'}`) +
    row('Size', `${f.width}×${f.height} at ${f.x},${f.y} · bin ${f.bin}`) +
    row('Values', f.min == null ? '—' : `${f.min} to ${f.max}, mean ${f.mean} <span class="mut">(sampled)</span>`) +
    row('Download', `${f.download_s} s`) + (f.edge ? row('Edge', `<span class="warn">${esc(f.edge)}</span>`) : '');
  cooler(s);
  settings(s);
  if (!chart) makeChart();
}

function cooler(s) {
  $('cool').style.display = s.cooled ? '' : 'none';
  if (!s.cooled) return;
  const off = !s.up || busy;
  $('coolTxt').textContent = s.warmup ? `Warming up from ${deg(s.warmup.from)}…` : s.cooler_on ? `On: ${s.cooler_power} %, target ${deg(s.target)}` : 'Off';
  $('cOn').disabled = off || s.client || s.cooler_on;
  $('cOff').disabled = off || !s.cooler_on;
  $('cWarm').disabled = off || !s.cooler_on || !!s.warmup;
  const t = $('tgt');
  if (s.target_range) { t.min = s.target_range[0]; t.max = s.target_range[1]; }
  if (document.activeElement != t && s.target != null) t.value = s.target;
  t.disabled = off || s.client;
  $('tf').querySelector('button').disabled = off || s.client;
  $('dewRow').style.display = s.has.anti_dew ? '' : 'none';
  if (s.has.anti_dew) {
    $('dewTxt').textContent = s.heater == null ? '' : s.heater ? 'On' : 'Off';
    $('hOn').disabled = off || s.heater === true;
    $('hOff').disabled = off || s.heater === false;
  }
  const m = $('cMsg');
  if (!s.up) { m.textContent = `The camera is ${s.lost || 'not answering'}.`; m.dataset.auto = '1'; }
  else if (m.dataset.auto) { m.textContent = ''; delete m.dataset.auto; }
}

async function act(data, label) {
  busy = true; if (last) cooler(last);
  $('cMsg').textContent = label + '…';
  const r = await post('control', data).catch(() => null);
  $('cMsg').textContent = r ? (r.ok ? `${await r.text()}.` : `${label}: not done. ${await r.text()}`) : `${label}: no answer from the hub.`;
  delete $('cMsg').dataset.auto;
  busy = false;
  tick();
}
$('cOn').onclick = () => act({ op: 'cooler', value: 'on' }, 'Cooler on');
$('cOff').onclick = () => {
  if (last && last.cooler_power > 10 && !confirm('The sensor is cold. Switching the cooler off at once can mist it up: Warm up is gentler. Switch off anyway?')) return;
  act({ op: 'cooler', value: 'off' }, 'Cooler off');
};
$('cWarm').onclick = () => act({ op: 'warmup' }, 'Warm up');
$('hOn').onclick = () => act({ op: 'heater', value: 'on' }, 'Dew heater on');
$('hOff').onclick = () => act({ op: 'heater', value: 'off' }, 'Dew heater off');
$('tf').onsubmit = (e) => { e.preventDefault(); act({ op: 'target', value: $('tgt').value }, 'Target'); };

// ---------------------------------------------------------------- this driver's settings
function settings(s, force) {
  const key = JSON.stringify([s.settings, s.has, s.bandwidth_range, s.offset_range, s.cooled]);
  if (!force && (setDirty || key == setShown)) return;
  setShown = key; setDirty = false;
  const g = $('sf').elements, v = s.settings || {};
  $('rOff').style.display = s.offset_range ? '' : 'none';
  $('rFan').style.display = s.has.fan ? '' : 'none';
  $('rBw').style.display = s.has.bandwidth ? '' : 'none';
  $('rRec').style.display = s.cooled ? '' : 'none';
  g.recool.value = v.recool ? 'on' : 'off';
  if (s.offset_range) { g.offset.min = s.offset_range[0]; g.offset.max = s.offset_range[1]; }
  g.offset.value = v.offset;
  g.fan.value = v.fan == null ? '' : v.fan ? 'on' : 'off';
  if (s.bandwidth_range) { g.bandwidth.min = s.bandwidth_range[0]; g.bandwidth.max = s.bandwidth_range[1]; }
  g.bandwidth.value = v.bandwidth == null ? '' : v.bandwidth;
  g.bandwidth.placeholder = "camera's own";
  g.warmup_rate.value = v.warmup_rate;
}
$('sf').oninput = () => { setDirty = true; $('sMsg').textContent = 'Not saved yet.'; };
$('sf').onsubmit = async (e) => {
  e.preventDefault();
  if (!last) return;
  const g = $('sf').elements, v = last.settings || {}, todo = [];
  if (last.offset_range && g.offset.value !== '' && +g.offset.value !== v.offset) todo.push({ op: 'offset', value: g.offset.value });
  if (last.has.fan && g.fan.value && (g.fan.value == 'on') !== v.fan) todo.push({ op: 'fan', value: g.fan.value });
  if (last.has.bandwidth && g.bandwidth.value !== '' && +g.bandwidth.value !== v.bandwidth) todo.push({ op: 'bandwidth', value: g.bandwidth.value });
  if (last.cooled && (g.recool.value == 'on') !== !!v.recool) todo.push({ op: 'recool', value: g.recool.value });
  if (+g.warmup_rate.value !== v.warmup_rate) todo.push({ op: 'warmup_rate', value: g.warmup_rate.value });
  $('sMsg').textContent = todo.length ? 'Saving…' : 'Nothing changed.';
  for (const d of todo) {
    const r = await post('control', d).catch(() => null);
    if (!r || !r.ok) { $('sMsg').textContent = r ? `Not saved: ${await r.text()}` : 'No answer from the hub.'; tick(); return; }
  }
  if (todo.length) $('sMsg').textContent = 'Saved.';
  setDirty = false;
  tick();
};

// ---------------------------------------------------------------- chart
let chart = null;
function makeChart() {
  chart = K.chart({
    series: { temp: ['Sensor', '--c4', 'T'], target: ['Target', '--c2', 'T'], power: ['Cooler power', '--c1', 'P'] },
    lanes: { T: { u: '°C', dec: 1, minSpan: 2 }, P: { u: '%', dec: 0, min: 0, minSpan: 10 } },
    panels: { cool: { n: 'Sensor, target and cooler power', k: ['temp', 'target', 'power'] }, custom: { n: 'Custom…' } },
    ranges: [[1 / 6, '10 min'], [1, '1 h'], [6, '6 h'], [24, '24 h']],
    range: 1,
    gapS: 150,
    store: 'chart-zwoasi',
    hold: ['target'],
    empty: () => 'No samples yet: the hub logs once a second while the camera answers.',
    png: { name: 'zwoasi' },
    csv: { name: 'zwoasi', cols: [['temp', 'sensor_C'], ['target', 'target_C'], ['power', 'cooler_pct']] },
  });
  combine();
}
let fine = [], coarse = [], changes = [];
const recs = (h) => h.rows.map((r) => { const o = { t: r[0] }; h.keys.forEach((k, i) => { o[k] = r[i + 1]; }); return o; });
function combine() { if (!chart) return; chart.set(K.histJoin(coarse, fine, changes)); }
async function loadFine() {
  try {
    const since = fine.length ? fine[fine.length - 1].t : 0;
    const add = recs(await K.getJSON('history.json?res=s' + (since ? '&since=' + since : '')));
    const cut = Date.now() / 1000 - 600;
    fine = fine.concat(add).filter((r) => r.t >= cut);
    combine();
  } catch (e) {}
}
async function loadCoarse() {
  try {
    const since = coarse.length ? coarse[coarse.length - 1].t : 0;
    coarse = coarse.concat(recs(await K.getJSON('history.json?res=m' + (since ? '&since=' + since : ''))));
    const cs = changes.length ? changes[changes.length - 1][0] : 0;
    changes = changes.concat((await K.getJSON('history.json?res=c' + (cs ? '&since=' + cs : ''))).rows || []);
    combine();
  } catch (e) {}
}

tick(); loadCoarse(); loadFine();
setInterval(tick, 1000);
setInterval(loadFine, 3000);
setInterval(loadCoarse, 60000);
