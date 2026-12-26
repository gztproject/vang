// SPDX-License-Identifier: GPL-3.0-or-later
'use strict';
/* Belt tuner page.  Plain JavaScript, no dependencies, no external requests.
   The service pushes two kinds of events: "state" (everything that changes
   rarely) and "frame" (the live analysis, about five times a second). */

const $ = (id) => document.getElementById(id);
const QUERY = new URLSearchParams(location.search);
const SNAPSHOT = QUERY.has('snapshot');   // render once, for screenshots
const S = { state: null, frame: null, yLo: null, yHi: null, hover: null,
            beltKey: '', kind: '', parkKey: '', gaugeKey: '', diagTimer: null,
            detKey: '' };

const VERDICT = { ok: 'On target', low: 'Low, tighten', high: 'High, loosen' };
const STEP = { homing: 'Homing', settling: 'Sweeping to settle the belts',
               parking: 'Parking', motors_off: 'Turning the motors off' };
const RESULT = { valid: 'Counted', rejected: 'Not counted', quiet: 'Quiet',
                 calibrating: 'Learning', trailing: 'Ringing on',
                 sustained: 'Steady tone' };
const REASON = { snr: 'too close to the background',
                 prominence: 'does not stand out',
                 concentration: 'energy too spread out',
                 band_edge: 'peak lies outside the search range',
                 no_onset: 'no pluck transient seen',
                 bandwidth: 'peak too wide',
                 sustained: 'does not decay, so not a pluck',
                 band: 'search range not usable' };
const DET_FIELDS = [
  ['min_concentration', 'Minimum concentration (0 to 1)', 0.01],
  ['min_snr_db', 'Minimum above background, dB', 0.5],
  ['min_prominence_db', 'Minimum prominence, dB', 0.5],
  ['max_bandwidth_hz', 'Maximum peak width, Hz (0 = off)', 0.5],
  ['window_s', 'Analysis window, s', 0.1],
];

function fmt(v, n = 1) { return v == null ? '–' : Number(v).toFixed(n); }
function signed(v, n = 1) {
  if (v == null) return '–';
  const s = Math.abs(v).toFixed(n);
  return (v < 0 ? '\u2212' : '+') + s;
}
function icon(status) {
  return '<svg aria-hidden="true"><use href="#i-' + (status || 'none') + '"/></svg>';
}
function esc(s) {
  return String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}
function setClass(el, status) {
  el.classList.remove('st-none', 'st-low', 'st-high', 'st-ok');
  el.classList.add('st-' + (status || 'none'));
}

let toastTimer = null;
function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 5000);
}

async function post(path, body, btn) {
  if (btn) btn.classList.add('busy');
  try {
    const r = await fetch('api/' + path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}) });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) { toast(data.error || 'Request failed (' + r.status + ')'); return null; }
    return data;
  } catch (e) {
    toast('Cannot reach the belt tuner service');
    return null;
  } finally {
    if (btn) btn.classList.remove('busy');
  }
}

/* ------------------------------------------------------------------ */
/* helpers over the state                                              */
/* ------------------------------------------------------------------ */
function belt(id) { return S.state.belts.find((b) => b.id === (id || S.state.selected)); }
function statusOf(dev) {
  if (Math.abs(dev) <= S.state.tolerance) return 'ok';
  return dev < 0 ? 'low' : 'high';
}
function currentReading() {
  const st = S.state;
  const f = S.frame;
  if (st.action.name || st.session.state === 'paused') return null;
  if (st.session.active && f && f.provisional) return Object.assign({ pending: true }, f.provisional);
  if (st.last && st.last.belt === st.selected) return st.last;
  const b = belt();
  return b.plucks.length ? b.plucks[b.plucks.length - 1] : null;
}
function motionBlocked() {
  const st = S.state;
  const k = st.klipper;
  if (!st.allow_motion) return 'Printer control is switched off in belt_tuner.conf';
  if (!k.connected || k.state !== 'ready') return 'Klipper is not ready';
  if (k.print_state === 'printing' || k.print_state === 'paused') return 'A print is running';
  if (st.action.name) return 'The printer is already moving';
  return '';
}

/* ------------------------------------------------------------------ */
/* rendering: state                                                    */
/* ------------------------------------------------------------------ */
function renderHeader() {
  const st = S.state;
  const k = st.klipper;
  let text;
  if (!k.connected) {
    text = k.state === 'connecting' ? 'Connecting to Klipper…' : 'Klipper is not reachable.';
  } else if (k.state !== 'ready') {
    text = 'Klipper is ' + k.state + '. ' + (k.message || '').split('\n')[0];
  } else if (k.print_state === 'printing' || k.print_state === 'paused') {
    text = 'A print is running, so tuning is unavailable.';
  } else {
    const homed = ['x', 'y', 'z'].every((a) => k.homed_axes.includes(a)) ? 'Homed'
      : (k.homed_axes ? 'Partly homed' : 'Not homed');
    text = 'Printer idle. ' + homed + ', motors ' + (k.motors ? 'on' : 'off') + '. ' +
      (k.chip ? 'Accelerometer: ' + k.chip + '.' : (k.chip_error || ''));
  }
  $('printer').textContent = text;
  const btn = $('session-btn');
  btn.textContent = st.session.active ? 'Stop listening' : 'Start listening';
  btn.classList.toggle('primary', !st.session.active);

  let banner = '';
  const ses = st.session;
  if (st.action.name) {
    banner = 'The printer is moving: ' + (STEP[st.action.step] || st.action.step) + '…';
  } else if (ses.state === 'calibrating') {
    banner = 'Learning the background noise. Keep your hands off the printer.';
  } else if (ses.state === 'reconnecting') {
    banner = 'Lost the accelerometer stream (' + ses.reason + '). Retrying…';
  } else if (ses.state === 'paused') {
    banner = 'Paused until the printer has stopped moving.';
  } else if (ses.error) {
    banner = 'Listening stopped: ' + ses.error;
  } else if (!ses.active && ses.reason) {
    banner = ses.reason;
  } else if (st.action.error) {
    banner = 'The printer did not finish the last step: ' + st.action.error;
  } else if (k.connected && k.state === 'ready' && k.chip_error) {
    banner = k.chip_error;
  }
  if (S.offline) banner = 'Lost contact with the belt tuner service. Retrying…';
  $('banner').hidden = !banner;
  $('banner').textContent = banner;
}

function renderPickers() {
  const st = S.state;
  const key = st.belts.map((b) => b.id).join();
  const belts = $('belts');
  if (belts.dataset.key !== key) {
    belts.dataset.key = key;
    let html = '';
    let kind = null;
    for (const b of st.belts) {
      if (kind !== null && kind !== b.kind) html += '<span class="gap"></span>';
      kind = b.kind;
      html += '<button type="button" data-belt="' + b.id + '">' + esc(b.label) + '</button>';
    }
    belts.innerHTML = html;
  }
  for (const b of belts.querySelectorAll('button')) {
    b.setAttribute('aria-pressed', String(b.dataset.belt === st.selected));
  }
  const modes = $('modes');
  modes.innerHTML = ['coarse', 'medium', 'fine'].map((m) => {
    const band = st.mode_bands[m];
    return '<button type="button" data-mode="' + m + '" aria-pressed="' + (m === st.mode) + '">' +
      m[0].toUpperCase() + m.slice(1) + '<small>' + fmt(band[0], 0) + ' to ' + fmt(band[1], 0) + ' Hz</small></button>';
  }).join('');
  const b = belt();
  let html = '<span class="lead">Target for this pass</span>';
  b.stages.forEach((t, i) => {
    if (i) html += '<span class="arrow" aria-hidden="true">then</span>';
    html += '<button type="button" data-stage="' + i + '" aria-pressed="' + (i === st.stage) + '">' +
      fmt(t, t % 1 ? 1 : 0) + ' Hz</button>';
  });
  $('stages').innerHTML = html;
}

function renderReadout() {
  const st = S.state;
  const r = currentReading();
  const box = $('readout');
  const ses = st.session.state;
  if (r) {
    $('freq').textContent = fmt(r.freq, 1);
    setClass(box, r.status);
    box.classList.toggle('pending', !!r.pending);
    $('verdict-icon').setAttribute('href', '#i-' + r.status);
    $('verdict').textContent = VERDICT[r.status];
    let d = signed(r.dev, 1) + ' Hz from the ' + fmt(st.target, 1) + ' Hz target.';
    if (Math.abs(r.dev) > st.gauge_span) d += ' Off the scale.';
    d += r.pending ? ' Measuring…' : ' Held until the next pluck.';
    $('detail').textContent = d;
  } else {
    $('freq').textContent = '– –';
    setClass(box, null);
    box.classList.remove('pending');
    $('verdict-icon').setAttribute('href', '#i-none');
    const f = S.frame;
    const msg = {
      listening: ['Listening', 'Pluck the ' + belt().label + ' belt. Target ' + fmt(st.target, 1) + ' Hz.'],
      calibrating: ['Hands off', 'Learning the background noise' +
        (f && f.calib != null ? ' (' + Math.round(100 * f.calib) + ' %).' : '.')],
      starting: ['Starting', 'Waking the accelerometer.'],
      paused: ['Paused', 'Waiting for the printer to finish moving.'],
      reconnecting: ['Reconnecting', 'Waiting for Klipper to come back.'],
    }[ses] || ['No reading yet', 'Start listening, then pluck the belt.'];
    $('verdict').textContent = msg[0];
    $('detail').textContent = msg[1];
  }
  // A pluck-like sound outside the search range: say so rather than
  // leave the user wondering why nothing was counted.
  const o = st.outside;
  $('hint').hidden = !o;
  if (o) {
    $('hint').textContent = 'Just heard ' + fmt(o.freq, 1) + ' Hz, outside the ' +
      fmt(o.band[0], 0) + ' to ' + fmt(o.band[1], 0) + ' Hz search range, so it was not counted. ' +
      'If that was this belt, pick a wider range. It can also be a different span of the belt.';
  }
  renderGauge(r);
  const bars = $('q-bars').children;
  const on = r && r.quality != null ? Math.max(1, Math.ceil(r.quality * 5)) : 0;
  for (let i = 0; i < bars.length; i++) bars[i].classList.toggle('on', i < on);
  if (r && r.concentration != null) {
    $('q-text').textContent = Math.round(100 * r.concentration) + ' % in one peak, ' +
      fmt(r.snr_db, 0) + ' dB over noise';
  } else {
    $('q-text').textContent = r ? ['weak', 'weak', 'fair', 'good', 'strong', 'strong'][on] : '–';
  }
}

function renderGauge(r) {
  const st = S.state;
  const svg = $('gauge');
  const span = st.gauge_span;
  const x0 = 40, x1 = 960, top = 62, bottom = 132;
  const px = (x1 - x0) / (2 * span);
  const key = [st.target, span, st.tolerance].join();
  if (S.gaugeKey !== key) {
    S.gaugeKey = key;
    // Drawn as a timing belt seen side-on: flat back, teeth as the scale.
    let h = '<rect class="back" x="' + x0 + '" y="' + top + '" width="' + (x1 - x0) +
      '" height="' + (bottom - top) + '" rx="4"/>';
    h += '<line class="cord" x1="' + x0 + '" x2="' + x1 + '" y1="' + (top + 18) + '" y2="' + (top + 18) + '"/>';
    const first = Math.ceil(st.target - span), last = Math.floor(st.target + span);
    for (let f = first; f <= last; f++) {
      const x = x0 + (f - (st.target - span)) * px;
      const major = f % 5 === 0;
      const w = major ? 18 : 13, hgt = major ? 28 : 17;
      h += '<rect class="tooth" x="' + (x - w / 2).toFixed(1) + '" y="' + (bottom - 1) +
        '" width="' + w + '" height="' + hgt + '" rx="3"/>';
      if (major) {
        h += '<text x="' + x.toFixed(1) + '" y="' + (bottom + 64) + '">' + f + '</text>';
      }
    }
    const zw = 2 * st.tolerance * px, cx = (x0 + x1) / 2;
    h += '<rect class="zone" x="' + (cx - zw / 2) + '" y="' + top + '" width="' + zw + '" height="' + (bottom - top) + '"/>';
    h += '<line class="zone-edge" x1="' + (cx - zw / 2) + '" x2="' + (cx - zw / 2) + '" y1="' + (top - 8) + '" y2="' + (bottom + 2) + '"/>';
    h += '<line class="zone-edge" x1="' + (cx + zw / 2) + '" x2="' + (cx + zw / 2) + '" y1="' + (top - 8) + '" y2="' + (bottom + 2) + '"/>';
    h += '<line class="centre" x1="' + cx + '" x2="' + cx + '" y1="' + (top - 14) + '" y2="' + (bottom + 2) + '"/>';
    h += '<g class="needle" id="needle"><path d="M-19 6 L19 6 L0 48 Z"/><line x1="0" x2="0" y1="46" y2="' + (bottom + 6) + '"/></g>';
    svg.innerHTML = h;
  }
  $('gauge-note').textContent = 'Scale in Hz. The green zone is within ' + fmt(st.tolerance, 1) +
    ' Hz of the ' + fmt(st.target, 1) + ' Hz target.';
  setClass(svg, r ? r.status : null);
  const needle = $('needle');
  if (r && needle) {
    const dev = Math.max(-span, Math.min(span, r.dev));
    needle.style.transform = 'translate(' + ((x0 + x1) / 2 + dev * px) + 'px, 0px)';
    svg.setAttribute('aria-label', fmt(r.freq, 1) + ' hertz, ' + signed(r.dev, 1) + ' from target');
  }
}

function renderRecent() {
  const st = S.state;
  const b = belt();
  const ol = $('plucks');
  if (!b.plucks.length) {
    ol.innerHTML = '<li class="empty">None yet for ' + esc(b.label) + '</li>';
  } else {
    ol.innerHTML = b.plucks.map((p) =>
      '<li class="st-' + p.status + '"><b>' + fmt(p.freq, 1) + '</b><span>' + icon(p.status) +
      signed(p.dev, 1) + ' Hz</span></li>').join('');
  }
  $('median').textContent = b.median == null ? '–' : fmt(b.median, 1) + ' Hz';
  $('save-btn').textContent = 'Save reading for ' + b.label;
  $('save-btn').disabled = !b.plucks.length;
  $('clear-btn').disabled = !b.plucks.length;
  const key = b.id + '|' + b.base_target + '|' + b.span;
  if (S.beltKey !== key) {
    S.beltKey = key;
    if (document.activeElement !== $('f-target')) $('f-target').value = b.base_target;
    if (document.activeElement !== $('f-span')) $('f-span').value = b.span;
  }
}

function cycleSteps() {
  const st = S.state;
  const k = st.klipper;
  const kind = belt().kind;
  const park = st.kinds[st.park_kind].park;
  const steps = [];
  if (!['x', 'y', 'z'].every((a) => k.homed_axes.includes(a))) steps.push('Home all axes');
  if (st.settle_passes > 0) {
    steps.push(kind === 'z' ? 'Move the gantry down and back up to settle the Z belts'
      : 'Sweep the head across the bed along both diagonals');
  }
  if (park) {
    steps.push('Park at X ' + park.x + ', Y ' + park.y + (park.z != null ? ', Z ' + park.z : ''));
  }
  if ($('motors-off').checked) steps.push('Turn the motors off');
  return steps;
}

function renderRoutine() {
  const st = S.state;
  const b = belt();
  const kindInfo = st.kinds[b.kind];
  if (S.kind !== b.kind) {
    S.kind = b.kind;
    $('motors-off').checked = kindInfo.motors_off;
  }
  const park = st.kinds[st.park_kind].park;
  const pkey = st.park_kind + JSON.stringify(park);
  if (S.parkKey !== pkey) {
    S.parkKey = pkey;
    for (const [id, v] of [['p-x', park && park.x], ['p-y', park && park.y], ['p-z', park && park.z]]) {
      if (document.activeElement !== $(id)) $(id).value = v == null ? '' : v;
    }
  }
  $('park-line').textContent = park
    ? 'Parking position for ' + st.kinds[st.park_kind].label + ': X ' + park.x + ', Y ' + park.y +
      (park.z != null ? ', Z ' + park.z : '') + '.'
    : 'No parking position saved yet for ' + st.kinds[st.park_kind].label +
      '. Open the section below to set one.';
  const blocked = motionBlocked();
  const cyc = $('cycle-btn');
  cyc.disabled = !!blocked || !park;
  cyc.title = blocked || (park ? '' : 'Save a parking position first');
  cyc.textContent = st.action.name ? (STEP[st.action.step] || 'Working') + '…' : 'Run this step';
  for (const id of ['home-btn', 'park-btn', 'settle-btn', 'moff-btn']) {
    $(id).disabled = !!blocked || (id === 'park-btn' && !park);
  }
  $('park-current').disabled = !['x', 'y'].every((a) => st.klipper.homed_axes.includes(a));

  $('pass-h').textContent = 'Pluck and adjust to ' + fmt(st.target, 1) + ' Hz';
  $('pair').innerHTML = st.belts.filter((x) => x.kind === b.kind).map((x) => {
    const target = x.stages[Math.min(st.stage, x.stages.length - 1)];
    if (x.median == null) {
      return '<li class="st-none">' + icon(null) + '<b>' + esc(x.label) + '</b> not measured yet</li>';
    }
    const s = statusOf(x.median - target);
    return '<li class="st-' + s + '">' + icon(s) + '<b>' + esc(x.label) + '</b> ' + fmt(x.median, 1) +
      ' Hz, ' + VERDICT[s].toLowerCase() + '</li>';
  }).join('');
  const lastStage = st.stage >= b.stages.length - 1;
  $('next-h').textContent = lastStage ? 'Check and save' : 'Next pass';
  $('next-text').textContent = lastStage
    ? 'This is the final target. Run step 2 once more and pluck again: the reading should hold. ' +
      'Then save a reading for each belt.'
    : 'When both belts hold ' + fmt(st.target, 1) + ' Hz, move on to ' + fmt(b.stages[st.stage + 1], 1) +
      ' Hz and repeat from step 2.';
  $('next-btn').hidden = lastStage;
  if (!lastStage) $('next-btn').textContent = 'Go to ' + fmt(b.stages[st.stage + 1], 1) + ' Hz';
}

function renderCompare() {
  const st = S.state;
  // One scale for all bars: wide enough for the largest deviation, and
  // never so tight that a reading inside the tolerance looks far off.
  const scale = Math.max(3 * st.tolerance, ...st.belts.map((b) => (b.saved ? Math.abs(b.saved.dev) : 0)));
  $('compare').innerHTML = st.belts.map((b) => {
    const s = b.saved;
    if (!s) {
      return '<tr class="unsaved"><td>' + esc(b.label) + '</td><td colspan="5">Nothing saved</td></tr>';
    }
    const half = 60;
    const len = Math.max(2, Math.min(half, Math.abs(s.dev) / scale * half));
    const x = s.dev < 0 ? half + 4 - len : half + 4;
    return '<tr class="st-' + s.status + '"><td>' + esc(b.label) + '</td>' +
      '<td>' + fmt(s.freq, 1) + ' Hz</td>' +
      '<td class="dev">' + icon(s.status) + signed(s.dev, 1) + ' Hz</td>' +
      '<td class="bar-col"><svg class="bar" viewBox="0 0 128 16" aria-hidden="true">' +
      '<rect x="' + x + '" y="3" width="' + len + '" height="10" rx="3"/>' +
      '<line class="mid" x1="64" x2="64" y1="0" y2="16"/></svg></td>' +
      '<td>' + fmt(s.tension_n, 1) + ' N</td>' +
      '<td>' + (s.vs_group == null ? '–' : signed(s.vs_group, 1) + ' %') + '</td></tr>';
  }).join('');
}

function renderState() {
  if (!S.state) return;
  renderHeader();
  renderPickers();
  renderReadout();
  renderRecent();
  renderRoutine();
  renderCompare();
  $('capture-btn').disabled = !S.state.session.active || !!S.state.capture;
  $('capture-btn').textContent = S.state.capture ? 'Recording…' : 'Record 10 s of raw data';
  $('recal-btn').disabled = !S.state.session.active;
  drawSpectrum();
}

/* ------------------------------------------------------------------ */
/* rendering: live frame                                               */
/* ------------------------------------------------------------------ */
function renderFrame() {
  if (!S.state) return;
  const f = S.frame;
  renderReadout();
  const lvl = f && f.level_db != null ? f.level_db : null;
  $('level').style.width = lvl == null ? '0' : Math.max(0, Math.min(100, lvl / 30 * 100)) + '%';
  $('level-text').textContent = lvl == null ? '–' : (lvl < 2 ? 'quiet' : fmt(lvl, 0) + ' dB above quiet');
  const peaks = f && f.analysis ? f.analysis.peaks : null;
  $('peaks').innerHTML = peaks && peaks.length
    ? peaks.map((p) => '<tr><td>' + fmt(p[0], 1) + ' Hz</td><td>' + fmt(p[1], 0) + ' dB</td></tr>').join('')
    : '<tr><td colspan="2">' + (f && f.spectrum ? 'Nothing above the background' : 'Not listening') + '</td></tr>';
  drawSpectrum();
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function drawSpectrum() {
  const c = $('spectrum');
  const dpr = window.devicePixelRatio || 1;
  const w = c.clientWidth, h = c.clientHeight;
  if (!w || !h) return;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
    c.width = Math.round(w * dpr);
    c.height = Math.round(h * dpr);
  }
  const g = c.getContext('2d');
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, h);
  const st = S.state;
  const sp = S.frame && S.frame.spectrum && S.frame.spectrum.db.length ? S.frame.spectrum : null;
  // The last pluck's spectrum stays on screen after the belt has gone quiet.
  const held = st && st.held && st.held.db.length && st.last &&
    st.last.belt === st.selected ? st.held : null;
  const base = sp || held;
  const ink = cssVar('--ink'), muted = cssVar('--muted'), rule = cssVar('--rule');
  const m = { l: 40, r: 12, t: 22, b: 26 };
  const fa = base ? base.f0 : 20, fb = base ? base.f0 + base.df * (base.db.length - 1) : 300;
  const X = (f) => m.l + (f - fa) / (fb - fa) * (w - m.l - m.r);
  let lo = 0, hi = 50;
  if (base) {
    const ref = (sp ? (sp.noise_db.length ? sp.noise_db : sp.db) : held.db)
      .slice().sort((a, b) => a - b);
    lo = Math.floor((ref[ref.length >> 1] - 8) / 10) * 10;
    let top = sp ? Math.max.apply(null, sp.db) : -1e9;
    if (held) top = Math.max(top, Math.max.apply(null, held.db));
    hi = Math.ceil((top + 4) / 10) * 10;
    hi = Math.max(hi, lo + 40);
    // The top of the scale may jump up at once but only creeps back down.
    if (S.yHi != null && hi < S.yHi) hi = Math.max(hi, Math.ceil((S.yHi - 0.5) / 10) * 10);
    S.yLo = lo;
    S.yHi = S.yHi == null || hi > S.yHi ? hi : S.yHi - 0.5;
    hi = Math.ceil(S.yHi / 10) * 10;
  }
  const Y = (db) => m.t + (hi - db) / (hi - lo) * (h - m.t - m.b);
  g.font = '13px ' + cssVar('--font');
  g.textBaseline = 'middle';
  // search range
  if (st) {
    const bx0 = Math.max(X(st.band[0]), m.l), bx1 = Math.min(X(st.band[1]), w - m.r);
    g.globalAlpha = 0.09;
    g.fillStyle = ink;
    g.fillRect(bx0, m.t, bx1 - bx0, h - m.t - m.b);
    g.globalAlpha = 1;
  }
  // grid and axes (recessive)
  g.strokeStyle = rule;
  g.fillStyle = muted;
  g.lineWidth = 1;
  g.textAlign = 'center';
  for (let f = Math.ceil(fa / 50) * 50; f <= fb; f += 50) {
    g.beginPath(); g.moveTo(X(f), m.t); g.lineTo(X(f), h - m.b); g.stroke();
    g.fillText(f + (f + 50 > fb ? ' Hz' : ''), X(f), h - m.b + 13);
  }
  g.textAlign = 'right';
  for (let d = lo; d <= hi; d += 20) {
    g.beginPath(); g.moveTo(m.l, Y(d)); g.lineTo(w - m.r, Y(d)); g.stroke();
    g.fillText(d + (d + 20 > hi ? ' dB' : ''), m.l - 6, Y(d));
  }
  if (!base) {
    g.textAlign = 'center';
    g.fillText('Not listening', (m.l + w - m.r) / 2, (m.t + h - m.b) / 2);
    $('tip').hidden = true;
    return;
  }
  const path = (src, arr) => {
    g.beginPath();
    arr.forEach((d, i) => {
      const x = X(src.f0 + i * src.df), y = Y(Math.max(lo, Math.min(hi, d)));
      if (i) g.lineTo(x, y); else g.moveTo(x, y);
    });
  };
  // learned background: context, so grey and thin
  if (sp && sp.noise_db.length) {
    path(sp, sp.noise_db);
    g.strokeStyle = cssVar('--ctx');
    g.lineWidth = 1.5;
    g.stroke();
  }
  // the last pluck, held: same hue as the live trace, told apart by its dashes
  if (held) {
    path(held, held.db);
    g.setLineDash([2, 3]);
    g.strokeStyle = cssVar('--series');
    g.lineWidth = 1.5;
    g.stroke();
    g.setLineDash([]);
  }
  // the live spectrum: the one data series
  if (sp) {
    path(sp, sp.db);
    g.lineTo(X(fb), Y(lo)); g.lineTo(X(fa), Y(lo)); g.closePath();
    g.globalAlpha = 0.12;
    g.fillStyle = cssVar('--series');
    g.fill();
    g.globalAlpha = 1;
    path(sp, sp.db);
    g.strokeStyle = cssVar('--series');
    g.lineWidth = 2;
    g.lineJoin = 'round';
    g.stroke();
  }
  // target: dashed reference line in the secondary ink, labelled
  if (st && st.target > fa && st.target < fb) {
    g.setLineDash([6, 4]);
    g.strokeStyle = muted;
    g.lineWidth = 1.5;
    g.beginPath(); g.moveTo(X(st.target), m.t); g.lineTo(X(st.target), h - m.b); g.stroke();
    g.setLineDash([]);
    g.fillStyle = muted;
    g.textAlign = 'center';
    g.fillText('target ' + fmt(st.target, 0), X(st.target), 9);
  }
  // the peak that was counted
  const r = st ? currentReading() : null;
  const a = S.frame && S.frame.analysis;
  let mark = null;
  if (sp && r && a && (a.valid || S.frame.provisional) && a.freq != null) {
    mark = { f: a.freq, src: sp };
  } else if (held && r && !r.pending) {
    mark = { f: held.freq, src: held };
  }
  if (mark) {
    const src = mark.src;
    const i = Math.round((mark.f - src.f0) / src.df);
    const x = X(mark.f), y = Y(Math.min(hi, src.db[Math.max(0, Math.min(src.db.length - 1, i))]));
    g.beginPath(); g.arc(x, y, 6, 0, 2 * Math.PI);
    g.fillStyle = cssVar('--' + (r.status === 'ok' ? 'ok' : r.status));
    g.fill();
    g.lineWidth = 2;
    g.strokeStyle = cssVar('--bg');
    g.stroke();
    g.fillStyle = ink;
    g.textAlign = x > w - 90 ? 'right' : 'left';
    g.fillText(fmt(mark.f, 1) + ' Hz', x + (x > w - 90 ? -11 : 11), y - 2);
  }
  // hover crosshair
  const tip = $('tip');
  if (S.hover != null && S.hover >= m.l && S.hover <= w - m.r) {
    const f = fa + (S.hover - m.l) / (w - m.l - m.r) * (fb - fa);
    const at = (src) => Math.max(0, Math.min(src.db.length - 1, Math.round((f - src.f0) / src.df)));
    g.strokeStyle = muted;
    g.lineWidth = 1;
    g.beginPath(); g.moveTo(S.hover, m.t); g.lineTo(S.hover, h - m.b); g.stroke();
    tip.hidden = false;
    const parts = [];
    if (sp) {
      parts.push(fmt(sp.db[at(sp)], 0) + ' dB now');
      if (sp.noise_db.length) parts.push('background ' + fmt(sp.noise_db[at(sp)], 0) + ' dB');
    }
    if (held) parts.push('last pluck ' + fmt(held.db[at(held)], 0) + ' dB');
    tip.textContent = fmt(f, 0) + ' Hz: ' + parts.join(', ');
    const tw = tip.offsetWidth;
    tip.style.left = Math.max(0, Math.min(w - tw, S.hover + 10)) + 'px';
  } else {
    tip.hidden = true;
  }
}

/* ------------------------------------------------------------------ */
/* diagnostics                                                         */
/* ------------------------------------------------------------------ */
async function loadDiag() {
  let d;
  try {
    d = await (await fetch('api/diagnostics')).json();
  } catch (e) { return; }
  const s = d.stats;
  $('stats').innerHTML = [
    ['Sample rate', s.fs ? fmt(s.fs, 1) + ' Hz' : '–'],
    ['Search range', fmt(d.band[0], 0) + ' to ' + fmt(d.band[1], 0) + ' Hz'],
    ['Samples received', s.samples],
    ['Lost-sample gaps', s.gaps],
    ['Sensor read errors', s.errors],
    ['Buffer overflows', s.overflows],
    ['Background relearned', s.recalibrations + ' times'],
  ].map((x) => '<div><dt>' + x[0] + '</dt><dd>' + x[1] + '</dd></div>').join('');
  $('captures').innerHTML = d.captures.map((c) =>
    '<li><a href="api/captures/' + encodeURIComponent(c.name) + '" download>' + esc(c.name) +
    '</a> (' + Math.round(c.size / 1024) + ' kB)</li>').join('');
  const key = JSON.stringify(d.detector);
  if (S.detKey !== key && !$('det-fields').contains(document.activeElement)) {
    S.detKey = key;
    $('det-fields').innerHTML = DET_FIELDS.map((f) =>
      '<label>' + f[1] + '<input type="number" step="' + f[2] + '" data-det="' + f[0] +
      '" value="' + d.detector[f[0]] + '"></label>').join('') +
      '<label>Axes used (x, y, z)<input type="text" data-det="axes" value="' + esc(d.detector.axes) +
      '" style="width:6.5rem;min-height:40px;padding:0 .5rem;border-radius:6px;background:var(--bg);border:1.5px solid var(--rule)"></label>' +
      '<label class="check"><input type="checkbox" data-det="require_onset"' +
      (d.detector.require_onset ? ' checked' : '') + '> Only count plucks with a clear transient</label>';
  }
  const all = $('diag-quiet').checked;
  const rows = d.windows.filter((a) => all || (a.state !== 'quiet' && a.state !== 'calibrating'));
  const why = (a) => {
    const parts = a.reasons.map((r) => REASON[r] || r);
    const top = a.peaks.length ? a.peaks[0][0] : null;
    if (!a.valid && a.onset && top != null && (top < d.band[0] || top > d.band[1]) &&
        a.top_concentration >= d.detector.min_concentration) {
      parts.unshift('strongest peak is at ' + fmt(top, 1) + ' Hz, outside the search range');
    }
    return parts.join('; ');
  };
  $('windows').innerHTML = rows.reverse().slice(0, 120).map((a) =>
    '<tr class="' + a.state + '"><td>' + fmt(a.t, 1) + ' s</td><td>' + (RESULT[a.state] || a.state) + '</td>' +
    '<td>' + why(a) + '</td>' +
    '<td>' + (a.freq == null ? '–' : fmt(a.freq, 1) + ' Hz') + '</td><td>' + fmt(a.snr_db, 0) + ' dB</td>' +
    '<td>' + fmt(a.prominence_db, 0) + ' dB</td><td>' + Math.round(100 * a.concentration) + ' %</td>' +
    '<td>' + fmt(a.bandwidth_hz, 1) + ' Hz</td>' +
    '<td>' + a.axis_share.map((v) => Math.round(100 * v)).join(' / ') + '</td></tr>').join('') ||
    '<tr><td colspan="9">' + (d.windows.length
      ? 'Nothing but quiet in the last minute. Pluck the belt, then press Refresh.'
      : 'No analysis windows yet. Start listening.') + '</td></tr>';
}

/* ------------------------------------------------------------------ */
/* actions                                                             */
/* ------------------------------------------------------------------ */
function confirmMove(title, lead, steps, okLabel) {
  return new Promise((resolve) => {
    const dlg = $('confirm');
    $('confirm-title').textContent = title;
    $('confirm-text').textContent = lead;
    $('confirm-steps').innerHTML = steps.map((s) => '<li>' + esc(s) + '</li>').join('');
    $('confirm-ok').textContent = okLabel || 'Move the printer';
    dlg.returnValue = 'cancel';
    dlg.addEventListener('close', () => resolve(dlg.returnValue === 'ok'), { once: true });
    dlg.showModal();
  });
}

async function printerAction(action, title, steps, extra, okLabel) {
  const ok = await confirmMove(title, 'The tuner will do this, in order:', steps, okLabel);
  if (!ok) return;
  await post('printer', Object.assign({ action: action, confirm: true }, extra || {}));
}

function wire() {
  $('session-btn').onclick = (e) =>
    post('session', { action: S.state && S.state.session.active ? 'stop' : 'start' }, e.currentTarget);
  $('belts').onclick = (e) => {
    const b = e.target.closest('button[data-belt]');
    if (b) post('select', { belt: b.dataset.belt });
  };
  $('modes').onclick = (e) => {
    const b = e.target.closest('button[data-mode]');
    if (b) post('select', { mode: b.dataset.mode });
  };
  $('stages').onclick = (e) => {
    const b = e.target.closest('button[data-stage]');
    if (b) post('select', { stage: Number(b.dataset.stage) });
  };
  $('next-btn').onclick = () => post('select', { stage: S.state.stage + 1 });
  $('save-btn').onclick = async (e) => {
    if (await post('belt', { belt: S.state.selected, save: true }, e.currentTarget)) {
      toast('Saved the reading for ' + belt().label);
    }
  };
  $('clear-btn').onclick = () => post('belt', { belt: S.state.selected, clear_plucks: true });
  $('clear-saved').onclick = () => post('belt', { clear_saved: true, all: true });
  $('belt-apply').onclick = (e) => post('belt', {
    belt: S.state.selected, target: Number($('f-target').value), span: Number($('f-span').value) },
    e.currentTarget);
  $('belt-reset').onclick = () => { S.beltKey = ''; post('belt', { belt: S.state.selected, reset: true }); };
  $('park-save').onclick = async (e) => {
    const z = $('p-z').value.trim();
    if (await post('park', { kind: S.state.park_kind, x: Number($('p-x').value),
      y: Number($('p-y').value), z: z === '' ? null : Number(z) }, e.currentTarget)) {
      toast('Parking position saved');
    }
  };
  $('park-current').onclick = (e) => { S.parkKey = ''; post('park', { kind: S.state.park_kind, use_current: true }, e.currentTarget); };
  $('cycle-btn').onclick = () => printerAction('cycle', 'Move the printer?', cycleSteps(),
    { motors_off: $('motors-off').checked });
  $('home-btn').onclick = () => printerAction('home', 'Home the printer?', ['Home all axes']);
  $('park-btn').onclick = () => {
    const p = S.state.kinds[S.state.park_kind].park;
    printerAction('park', 'Move to the parking position?',
      ['Move to X ' + p.x + ', Y ' + p.y + (p.z != null ? ', Z ' + p.z : '')]);
  };
  $('settle-btn').onclick = () => printerAction('settle', 'Run the settling move?',
    [belt().kind === 'z' ? 'Move the gantry down and back up' : 'Sweep the head across the bed along both diagonals']);
  $('moff-btn').onclick = () => printerAction('motors_off', 'Turn the motors off?',
    ['Turn the motors off. The printer must be homed again before it can move.'], null, 'Turn motors off');
  $('recal-btn').onclick = (e) => post('session', { action: 'recalibrate' }, e.currentTarget);
  $('capture-btn').onclick = (e) => post('capture', { seconds: 10 }, e.currentTarget);
  $('diag-refresh').onclick = loadDiag;
  $('diag-quiet').onchange = loadDiag;
  $('det-apply').onclick = async (e) => {
    const values = {};
    for (const el of $('det-fields').querySelectorAll('[data-det]')) {
      values[el.dataset.det] = el.type === 'checkbox' ? el.checked : el.value;
    }
    S.detKey = '';
    if (await post('detector', { values: values }, e.currentTarget)) { toast('Thresholds applied'); loadDiag(); }
  };
  $('det-reset').onclick = async () => { S.detKey = ''; if (await post('detector', { reset: true })) loadDiag(); };
  $('diag').addEventListener('toggle', () => {
    clearInterval(S.diagTimer);
    if ($('diag').open) {
      loadDiag();
      if (!SNAPSHOT) S.diagTimer = setInterval(loadDiag, 2000);
    }
  });
  const chart = $('chart');
  const move = (x) => { S.hover = x - chart.getBoundingClientRect().left; drawSpectrum(); };
  chart.addEventListener('pointermove', (e) => move(e.clientX));
  chart.addEventListener('pointerleave', () => { S.hover = null; drawSpectrum(); });
  window.addEventListener('resize', drawSpectrum);
  if (window.matchMedia) {
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      S.gaugeKey = '';
      renderState();
    });
  }
}

async function start() {
  wire();
  if (SNAPSHOT) {
    S.state = await (await fetch('api/state')).json();
    const f = await (await fetch('api/frame')).json();
    S.frame = f && f.seq != null ? f : null;
    if (QUERY.has('diag')) $('diag').open = true;
    if (QUERY.has('park')) $('park-setup').open = true;
    renderState();
    renderFrame();
    if (QUERY.has('diag')) {
      document.body.classList.add('snap-diag');
      await loadDiag();
    }
    return;
  }
  const es = new EventSource('api/events');
  es.addEventListener('state', (e) => {
    S.offline = false;
    S.state = JSON.parse(e.data);
    if (!S.state.session.active) S.frame = null;
    renderState();
    if (!S.state.session.active) renderFrame();
  });
  es.addEventListener('frame', (e) => {
    S.frame = JSON.parse(e.data);
    renderFrame();
  });
  es.onerror = () => { S.offline = true; if (S.state) renderHeader(); else $('printer').textContent = 'Cannot reach the belt tuner service.'; };
}

start();
