// WandererCover V3 flat panel page (device-web-ui kit v10). Endpoints: hub/devserver.py.
K.init({ storePrefix: 'wcv3-' });
const $ = K.$, esc = K.esc;
let last = null, unlocked = false, busy = false;
const post = (url, data) => fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-Hub-Page': '1' },
  body: new URLSearchParams(data || {}).toString() });
const row = (k, v) => `<tr><td class="mut">${k}</td><td>${v}</td></tr>`;
const COVER_CLS = { closed: '', open: '', moving: 'warn', error: 'bad', unknown: 'warn', 'not present': 'bad' };

// ---------------------------------------------------------------- live status
async function tick() {
  let s;
  try { s = await K.getJSON('status.json'); }
  catch (e) { $('sub').textContent = 'connection lost'; K.pill('link', 'hub not running', 'bad'); K.pill('client', '…'); return; }
  last = s;
  K.versionWatch(s.build);
  $('name').textContent = 'Flat panel V3' + (s.simulated ? ' (simulated)' : '');
  $('sub').textContent = `${s.model || 'WandererCover V3'}${s.firmware ? ' · firmware ' + s.firmware : ''} · driver ${s.build} · ${s.port}`;
  const moving = s.cover == 'moving';
  K.pill('link', moving ? 'moving (quiet)' : s.up ? 'link up' : 'not responding', moving ? 'warn' : s.up ? 'ok' : 'bad');
  K.pill('client', s.client ? 'Alpaca client connected' : 'no Alpaca client', s.client ? 'ok' : '');
  ctl(s);
  phone(s);
  $('pt').innerHTML = row('Alpaca', `CoverCalibrator · ${esc(s.name)}`) + row('UniqueID', `<span class="mut">${esc(s.uid)}</span>`) +
    row('Serial port', esc(s.port) + ' · 19200 baud') + (s.error ? row('Last problem', `<span class="warn">${esc(s.error)}</span>`) : '');
  if (!s.up && !moving) {
    $('tiles').innerHTML = K.tile('Flat panel', '<span class="bad">no link</span>', esc(s.error || 'no answer to the status query'));
    pinFill([['st', '<span class="bad">Flat panel not responding</span>']]);
    return;
  }
  const light = s.brightness > 0 ? `${s.brightness}` : 'off';
  $('tiles').innerHTML = [
    K.tile('Cover', esc(s.cover), moving ? 'the panel is quiet while it moves' : 'as the panel reports it', COVER_CLS[s.cover] || ''),
    K.tile('Light', s.brightness > 0 ? `${s.brightness} <span class="mut" style="font-size:60%">/ ${s.max_brightness}</span>` : 'off',
      'calibrator ' + esc(s.calibrator), s.calibrator == 'error' ? 'bad' : ''),
  ].join('');
  pinFill([['c', `cover <b>${esc(s.cover)}</b>`, COVER_CLS[s.cover] || ''], ['l', `light <b>${esc(light)}</b>`]]);
}

// Pinned bar fields at fixed widths (their worst case, measured once off screen in the bar's own font).
const PIN_WORST = { st: 'Flat panel not responding', c: 'cover <b>not present</b>', l: 'light <b>255</b>' };
let pinW = null;
function pinWidths() {
  const m = document.createElement('div');
  m.className = 'pinbar';
  m.style.cssText = 'position:absolute;left:-9999px;top:0;visibility:hidden;max-width:none;display:block';
  m.innerHTML = Object.entries(PIN_WORST).map(([k, h]) => `<span data-k="${k}">${h}</span>`).join('');
  document.body.append(m);
  const w = {};
  for (const el of m.children) w[el.dataset.k] = Math.ceil(el.getBoundingClientRect().width) + 1;
  m.remove();
  return w;
}
function pinFill(fields) {
  pinW = pinW || pinWidths();
  $('pinbar').innerHTML = fields.map(([k, h, c]) => `<span class="${c || ''}" style="width:${pinW[k]}px">${h}</span>`).join('');
}

// ---------------------------------------------------------------- controls
// Locked while an Alpaca client is connected; Unlock (with a confirmation) lasts until it disconnects or the page reloads.
const LF = K.edits($('fLight'));
function ctl(s) {
  if (!s.client) unlocked = false;
  const locked = s.client && !unlocked, moving = s.cover == 'moving';
  const off = locked || !s.up || busy || moving;
  $('cLock').classList.toggle('on', locked);
  $('cLockTxt').textContent = !s.client ? 'No Alpaca client connected: the controls are free.'
    : unlocked ? 'Unlocked while an Alpaca program is connected.' : 'An Alpaca program is connected. Use the panel there, or unlock.';
  $('cUnlock').textContent = unlocked ? 'Lock' : 'Unlock';
  $('cUnlock').style.visibility = s.client ? '' : 'hidden';
  LF.fill({ b: s.brightness > 0 ? s.brightness : 50 });
  document.querySelectorAll('#ctl form input, #ctl form button').forEach((x) => { x.disabled = off; });
  const m = $('cMsg');
  if (moving) { m.textContent = 'The cover is moving: the panel takes no commands until it reports "done".'; m.dataset.auto = '1'; }
  else if (!s.up) { m.textContent = 'No answer from the panel: the controls come back when it answers again.'; m.dataset.auto = '1'; }
  else if (m.dataset.auto) { m.textContent = ''; delete m.dataset.auto; }
}
async function act(data, label) {
  busy = true; if (last) ctl(last);
  $('cMsg').textContent = label + '…';
  const r = await post('control', Object.assign({ override: unlocked ? 1 : 0 }, data)).catch(() => null);
  $('cMsg').textContent = r ? (r.ok ? `${await r.text()}.` : `${label}: not done. ${await r.text()}`) : `${label}: no answer from the hub.`;
  delete $('cMsg').dataset.auto;
  busy = false;
  tick();
}
document.querySelectorAll('#fCover [data-op]').forEach((b) => { b.onclick = () => act({ op: b.dataset.op }, b.textContent); });
$('lOn').onclick = () => { const b = $('fLight').b.value; act({ op: 'light', value: b }, 'Light on at ' + b); LF.clear(); };
$('lOff').onclick = () => act({ op: 'light', value: 0 }, 'Light off');
$('fLight').onsubmit = (e) => { e.preventDefault(); $('lOn').click(); };
$('cUnlock').onclick = () => {
  if (!unlocked && !confirm('An Alpaca program is connected. Moving the cover or changing the light from here can spoil a running flat sequence. Unlock anyway?')) return;
  unlocked = !unlocked;
  if (last) ctl(last);
};

// ---------------------------------------------------------------- phone
let qrFor = null;
function phone(s) {
  const u = (s.urls || [])[0];
  $('pUrl').textContent = u ? u + ' (the hub; the panel is the "Flat panel V3" tab)' : 'Only reachable on this PC.';
  if (u && qrFor !== u) { qrFor = u; $('pQr').innerHTML = '<img class="qr" src="qr.svg?i=0" alt="QR code for ' + esc(u) + '" width="185" height="185">'; }
}

// ---------------------------------------------------------------- chart
const chart = K.chart({
  series: { brightness: ['Light', '--c2', 'B'] },
  lanes: { B: { u: '/255', dec: 0, min: 0, max: 255 } },
  panels: { cov: { n: 'Light', k: ['brightness'] } },
  ranges: [[1 / 6, '10 min'], [1, '1 h'], [6, '6 h'], [24, '24 h']],
  range: 1,
  gapS: 150,
  store: 'chart',
  bands: true,
  hold: ['brightness'],
  empty: () => 'No samples yet: the hub logs once a second while the panel answers.',
  png: { name: 'flat-panel-v3' },
  csv: { name: 'flat-panel-v3', cols: [['brightness', 'light_of_255']] },
});
let fine = [], coarse = [], changes = [];
const recs = (h) => h.rows.map((r) => { const o = { t: r[0] }; h.keys.forEach((k, i) => { o[k] = r[i + 1]; }); return o; });
function combine() { chart.set(K.histJoin(coarse, fine, changes)); }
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
