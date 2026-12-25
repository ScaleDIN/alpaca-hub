// Pegasus power box page: built from what the box's model has. Endpoints: hub/devserver.py (status.json, history.json, POST control).
K.init({ storePrefix: 'pegasus-' });
const $ = K.$, f = K.f, esc = K.esc;
let last = null, unlocked = false, busy = false, built = false;
const row = (k, v) => `<tr><td class="mut">${k}</td><td>${v}</td></tr>`;
const askOff = K.askOff($('ask'));
const forms = {};

// ---------------------------------------------------------------- controls: built once, then only refreshed
const onOff = (k) => `<span class="seg"><button type="button" data-key="${k}" data-v="1">On</button><button type="button" data-key="${k}" data-v="0">Off</button></span>`;
const line = (it) => `<div class="crow" title="${esc(it.desc)}"><span data-name="${it.key}"></span>${onOff(it.key)}</div>`;
const form = (k, op, name, field) => `<form data-form="${k}" data-op="${op}" autocomplete="off"><label><span${op == 'set' ? ` data-name="${k}"` : ''}>${name}</span>${field}</label><div class="bar"><span class="sp"></span><button>Set</button></div></form>`;
const pct = '<span class="nu"><input name="v" type="number" min="0" max="100" step="1" inputmode="numeric"><i class="u">%</i></span>';
const volts = (a) => `<select name="v">${a.choices.map((v) => `<option value="${v}">${v} V</option>`).join('')}</select>`;
function build(s) {
  const of = (g) => s.items.filter((i) => i.group == g), autos = of('auto');
  $('g-power').innerHTML = of('power').map(line).join('');
  $('g-usb').innerHTML = of('usb').map(line).join('');
  const own = autos.length > 1;      // an automatic control per heater, or one for all
  $('g-dew').innerHTML = of('dew').map((d, n) => form(d.key, 'set', '', pct) + (own ? line(autos[n]) : '')).join('') + (own ? '' : autos.map(line).join('')) +
    (s.has_dew_max ? form('dew_max', 'dewmax', 'Automatic maximum', pct.replace('min="0"', 'min="1"')) : '');
  $('maxNote').style.display = s.has_dew_max ? '' : 'none';
  $('g-adj').innerHTML = s.adjustables.map((a) => (a.switch ? line(s.items.find((i) => i.key == a.switch)) : '') + form(a.key, 'volts', a.switch ? 'Voltage' : esc(a.label), volts(a))).join('') + of('relay').map(line).join('');
  $('adjh').textContent = of('relay').length ? 'Adjustable outputs and relay' : 'Adjustable output';
  $('adjNote').textContent = s.adjustables.every((a) => a.switch) ? 'The voltage can be changed only while the output is off.' : 'This output can\'t be switched off: a new voltage applies at once.';
  for (const g of ['power', 'usb', 'dew', 'adj']) $('c-' + g).style.display = $('g-' + g).innerHTML ? '' : 'none';
  document.querySelectorAll('#ctl [data-key]').forEach((b) => { b.onclick = () => press(b.dataset.key, +b.dataset.v); });
  document.querySelectorAll('#ctl form').forEach((fm) => {
    const k = fm.dataset.form, a = s.adjustables.find((x) => x.key == k);
    forms[k] = K.edits(fm);
    fm.onsubmit = async (e) => {
      e.preventDefault();
      if (a && !a.switch && !confirm(`Set this output to ${fm.v.value} V now? It is on.\n\nCheck that the connected device takes it.`)) return;
      if (await act({ op: fm.dataset.op, key: k, value: fm.v.value })) { forms[k].clear(); tick(); }
    };
  });
  makeChart(s);
  built = true;
}
const item = (k) => last.items.find((i) => i.key == k);
function press(k, v) {
  const it = item(k);
  if (!v && it.value && it.group != 'auto' && !askOff(it.name, 'Whatever is connected to it loses power.')) return;
  const a = last.adjustables.find((x) => x.switch == k);
  if (v && !it.value && a) {
    const u = item(a.key).value;
    if (!confirm(`Switch this output on at ${u == null ? 'an unknown voltage' : f(u, 0, ' V')}?\n\nCheck that the connected device takes it.`)) return;
  }
  act({ op: 'set', key: k, value: v });
}
function ctl(s) {
  if (!built) build(s);
  if (!s.client) unlocked = false;
  const locked = s.client && !unlocked, off = locked || !s.up || busy;
  $('cLock').classList.toggle('on', locked);
  $('cLockTxt').textContent = !s.client ? 'No Alpaca client connected: the controls are free.'
    : unlocked ? 'Unlocked while an Alpaca program is connected.' : 'An Alpaca program is connected. Use the box there, or unlock.';
  $('cUnlock').textContent = unlocked ? 'Lock' : 'Unlock';
  $('cUnlock').style.visibility = s.client ? '' : 'hidden';
  for (const it of s.items) {
    const n = document.querySelector(`[data-name="${it.key}"]`);
    if (n) n.textContent = it.name;
    if (forms[it.key]) forms[it.key].fill({ v: it.value == null ? '' : Math.round(it.value) });
    document.querySelectorAll(`[data-key="${it.key}"]`).forEach((b) => {
      const cur = it.value != null && (it.value > 0) == (b.dataset.v == '1');
      b.classList.toggle('on', cur);
      b.setAttribute('aria-pressed', cur);
      b.disabled = off || it.value == null;
    });
  }
  if (forms.dew_max) forms.dew_max.fill({ v: s.now.dew_max == null ? '' : s.now.dew_max });
  document.querySelectorAll('#ctl form').forEach((fm) => {
    const a = s.adjustables.find((x) => x.key == fm.dataset.form);
    fm.querySelectorAll('input,select,button').forEach((x) => { x.disabled = off || (fm.dataset.op == 'dewmax' && s.now.dew_max == null) || !!(a && a.switch && item(a.switch).value !== 0); });
  });
}
async function act(data) {
  busy = true; ctl(last);
  $('cMsg').textContent = 'Sending…';
  const r = await fetch('control', { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-Hub-Page': '1' },
    body: new URLSearchParams({ override: unlocked ? 1 : 0, ...data }).toString() }).catch(() => null);
  $('cMsg').textContent = r ? (r.ok ? '' : 'Not done. ') + await r.text() : 'No answer from the hub.';
  busy = false;
  await tick();
  return !!(r && r.ok);
}
$('cUnlock').onclick = () => {
  if (!unlocked && !confirm('An Alpaca program is connected. Switching outputs from here can interrupt a running sequence. Unlock anyway?')) return;
  unlocked = !unlocked;
  ctl(last);
};

// ---------------------------------------------------------------- live status
async function tick() {
  let s;
  try { s = await K.getJSON('status.json'); }
  catch (e) { $('sub').textContent = 'connection lost'; K.pill('link', 'hub not running', 'bad'); K.pill('client', '…'); return; }
  last = s;
  K.versionWatch(s.build);
  $('name').textContent = s.title + (s.simulated ? ' (simulated)' : '');
  $('sub').textContent = `firmware ${s.firmware || '?'} · driver ${s.build} · ${s.port}`;
  K.pill('link', s.up ? 'link up' : 'not answering', s.up ? 'ok' : 'bad');
  K.pill('client', s.client ? 'Alpaca client connected' : 'no Alpaca client', s.client ? 'ok' : '');
  const r = s.now, watts = r.watts != null ? r.watts : r.volts == null || r.amps == null ? null : r.volts * r.amps;
  const partial = !s.items.some((i) => i.key == 'amps' && i.name == 'Total current') || (s.up && r.amps === r.amps_pa);
  const blind = s.blind_dew, noT = blind.length ? '<span class="warn">auto dew, no sensor</span>' : 'no sensor reading';
  const warnT = !blind.length ? '' : `No temperature reading, but automatic dew control is on: ${blind.map(([n, v]) => `${n} is at ${f(v, 0, ' %')}`).join(', ')}. Without its sensor the box can't tell how much heat is needed. Plug the sensor in, or switch automatic control off.`;
  if ($('dewWarn').textContent != warnT) $('dewWarn').textContent = warnT;
  $('tiles').innerHTML = [
    K.tile('Input', f(r.volts, 1, ' V'), s.up ? 'supply voltage' : esc(s.error || 'no answer from the box'), s.up ? '' : 'bad'),
    K.tile('Current', f(r.amps, 2, ' A'), r.fault ? 'power warning ' + esc(r.fault_at || '') : partial ? '12 V outputs only' : f(watts, 0, ' W') + ' in total', r.fault ? 'bad' : ''),
    K.tile('Temperature', f(r.temp, 1, ' °C'), r.temp == null ? noT : 'dew point ' + f(r.dewpoint, 1, ' °C'), blind.length ? 'warn' : ''),
    K.tile('Humidity', f(r.hum, 0, ' %'), r.temp == null ? 'no sensor reading' : f(r.temp - r.dewpoint, 1, ' °C') + ' above dew point'),
  ].join('');
  $('pinbar').innerHTML = s.up ? `<span><b>${f(r.volts, 1, ' V')}</b></span><span><b>${f(r.amps, 2, ' A')}</b></span><span><b>${f(r.temp, 1, ' °C')}</b></span>` : '<span class="bad">Power box not answering</span>';
  $('bt').innerHTML = row('Model', esc(s.title)) + row('Serial number', esc(s.serial || '?') + (s.revision ? ` · board ${esc(s.revision)}` : '')) +
    row('Serial port', `${esc(s.port)} · ${s.baud} baud`) +
    (r.ah != null ? row('Used', `${f(r.ah, 1, ' Ah')} · ${f(r.wh, 0, ' Wh')}, ${f(r.avg, 2, ' A')} on average`) : '') +
    s.items.filter((i) => i.key.startsWith('amps_') && i.value != null).map((i) => row(esc(i.name), f(i.value, 2, ' A'))).join('') +
    s.names.map((n, i) => row('Alpaca', `${esc(n)}<br><span class="mut">${esc(s.uids[i])}</span>`)).join('') +
    (s.stats.unread ? row('Answers not understood', s.stats.unread + ' (see the log)') : '') +
    (s.error ? row('Last problem', `<span class="warn">${esc(s.error)}</span>`) : '');
  ctl(s);
}

// ---------------------------------------------------------------- chart
let chart = null;
function makeChart(s) {      // needs the first status: how many dew heaters this model has, and their names
  const dew = s.items.filter((i) => i.group == 'dew').map((i) => i.key), series = {
    volts: ['Input', '--c1', 'V'], amps: ['Current', '--c2', 'A'], temp: ['Temperature', '--c3', 'T'], dewpoint: ['Dew point', '--c4', 'T'], hum: ['Humidity', '--c5', 'P'] };
  dew.forEach((k, n) => { series[k] = [item(k).name, '--c' + (n + 1), 'P']; });
  chart = K.chart({
    series,
    lanes: { V: { u: 'V', dec: 1, minSpan: 1 }, A: { u: 'A', dec: 2, minSpan: 0.5 }, T: { u: '°C', dec: 1, minSpan: 2 }, P: { u: '%', dec: 0, min: 0, max: 100 } },
    panels: { power: { n: 'Power', k: ['volts', 'amps'] }, climate: { n: 'Climate', k: ['temp', 'dewpoint', 'hum'] }, dew: { n: 'Dew heaters', k: dew }, custom: { n: 'Custom…' } },
    ranges: [[1 / 6, '10 min'], [1, '1 h'], [6, '6 h'], [24, '24 h']],
    range: 1, gapS: 150, store: 'chart', bands: true, hold: dew,
    empty: () => 'No samples yet: the hub logs once a second while the box answers.',
    png: { name: 'pegasus-power-box' },
    csv: { name: 'pegasus-power-box', cols: [['volts', 'input_v'], ['amps', 'current_a'], ['temp', 'temperature_c'], ['hum', 'humidity_pct'], ['dewpoint', 'dewpoint_c'], ...dew.map((k) => [k, k + '_pct'])] },
  });
  combine();
}
let fine = [], coarse = [], changes = [];
const recs = (h) => h.rows.map((r) => { const o = { t: r[0] }; h.keys.forEach((k, i) => { o[k] = r[i + 1]; }); return o; });
const newest = (a, t) => (a.length ? '&since=' + t(a[a.length - 1]) : '');
const combine = () => chart && chart.set(K.histJoin(coarse, fine, changes));
async function loadFine() {
  try {
    const add = recs(await K.getJSON('history.json?res=s' + newest(fine, (r) => r.t))), cut = Date.now() / 1000 - 600;
    fine = fine.concat(add).filter((r) => r.t >= cut);
    combine();
  } catch (e) {}
}
async function loadCoarse() {
  try {
    coarse = coarse.concat(recs(await K.getJSON('history.json?res=m' + newest(coarse, (r) => r.t))));
    changes = changes.concat((await K.getJSON('history.json?res=c' + newest(changes, (r) => r[0]))).rows || []);
    combine();
  } catch (e) {}
}

tick(); loadCoarse(); loadFine();
setInterval(() => { if (!busy) tick(); }, 1000);
setInterval(loadFine, 3000);
setInterval(loadCoarse, 60000);
