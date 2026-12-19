// The pairwatch dashboard. No framework and no build step: it reads the JSON
// API and draws three views. Token names and symbols come from strangers, so
// everything is written with textContent and never as HTML.

'use strict';

const view = document.getElementById('view');
const SVG = 'http://www.w3.org/2000/svg';
const REFRESH_MS = 60000;

const PART_MAX = { liquidity: 30, age: 20, activity: 20, turnover: 15, balance: 15 };
const PART_TEXT = {
  liquidity: ['Liquidity', 'How much money sits in the pool. A bigger pool is harder to push around.'],
  age: ['Age', 'Most points for a pair between one hour and one day old.'],
  activity: ['Activity', 'How many trades happened in the last 24 hours.'],
  turnover: ['Turnover', 'Daily volume compared with the pool. Some is healthy; many times over is not.'],
  balance: ['Balance', 'Whether people are both buying and selling.'],
};
const FLAG_TEXT = {
  liquidity_dropped: 'The pool is half or less of what it was at the last look. Score capped at 10.',
  no_sells: 'Plenty of buys and not one sell, which is how a token you cannot sell looks. Score capped at 15.',
  no_liquidity: 'The exchange reports no pool for this pair. Score capped at 35.',
  thin_liquidity: 'The pool is under $5,000, so a small trade moves the price a lot.',
  wash_like_turnover: 'Daily volume is over 25 times the pool, which often means trades that only exist to look busy.',
  valuation_far_above_liquidity: 'The valuation is over 200 times the pool. 10 points off.',
};
const FLAG_SHORT = {
  liquidity_dropped: 'pool dropped',
  no_sells: 'no sells',
  no_liquidity: 'no pool reported',
  thin_liquidity: 'thin pool',
  wash_like_turnover: 'volume looks inflated',
  valuation_far_above_liquidity: 'valuation far above pool',
};

const state = { filters: { chain: '', minScore: 0, hideFlagged: false }, timer: null, token: 0 };

// ---------- small helpers ----------

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === false || value == null) continue;
    if (key === 'class') el.className = value;
    else if (key.startsWith('on')) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    el.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return el;
}

function s(tag, attrs) {
  const el = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(attrs || {})) el.setAttribute(key, value);
  return el;
}

function warnIcon() {
  const svg = s('svg', { viewBox: '0 0 16 16', width: 16, height: 16, 'aria-hidden': 'true' });
  svg.append(
    s('path', { d: 'M8 1.5 15 14H1L8 1.5Z', fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linejoin': 'round' }),
    s('path', { d: 'M8 6.2v3.6M8 11.8v.2', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round' }),
  );
  return svg;
}

async function api(path) {
  const response = await fetch(path, { headers: { Accept: 'application/json' } });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error('HTTP ' + response.status);
  return response.json();
}

const number = (value) => (value == null || value === '' ? null : Number(value));

function money(value) {
  const n = number(value);
  if (n == null || !Number.isFinite(n)) return 'none';
  if (n >= 1e9) return '$' + (n / 1e9).toFixed(1) + 'B';
  if (n >= 1e6) return '$' + (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return '$' + (n / 1e3).toFixed(1) + 'k';
  return '$' + n.toFixed(0);
}

function price(value) {
  const n = number(value);
  if (n == null || !Number.isFinite(n)) return 'none';
  if (n >= 1) return '$' + n.toFixed(2);
  return '$' + n.toPrecision(3);
}

function ago(iso, now = Date.now()) {
  if (!iso) return 'unknown';
  const minutes = Math.max(0, (now - new Date(iso).getTime()) / 60000);
  if (minutes < 1) return 'under a minute';
  if (minutes < 60) return plural(Math.round(minutes), 'minute');
  if (minutes < 48 * 60) return plural(Math.round(minutes / 60), 'hour');
  return plural(Math.round(minutes / 1440), 'day');
}

function plural(count, word) {
  return count.toLocaleString('en') + ' ' + word + (count === 1 ? '' : 's');
}

const clock = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
const when = (iso) => clock.format(new Date(iso));

function safeLink(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' && parsed.hostname === 'dexscreener.com' ? parsed.href : null;
  } catch {
    return null;
  }
}

function meter(value, max) {
  const fill = h('span', { class: 'meter__fill' });
  fill.style.setProperty('width', Math.max(0, Math.min(100, (value / max) * 100)) + '%');
  return h('div', { class: 'meter', 'aria-hidden': 'true' }, fill);
}

function flagsCell(flags) {
  if (!flags || flags.length === 0) return h('span', { class: 'muted' }, 'none');
  return h('div', { class: 'flags' }, warnIcon(), h('span', {}, flags.map((f) => FLAG_SHORT[f] || f).join(', ')));
}

function page(...children) {
  return h('div', { class: 'page' }, ...children);
}

function show(node, { focus = false, title = 'pairwatch' } = {}) {
  view.replaceChildren(node);
  document.title = title;
  if (focus) {
    view.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
}

function failure(what, retry) {
  return page(
    h('h1', {}, 'Could not load ' + what),
    h('p', { class: 'lede' }, 'The server did not answer. Check it is running, then try again.'),
    h('p', { class: 'note' }, h('button', { class: 'button', type: 'button', onclick: retry }, 'Try again')),
  );
}

// ---------- pairs ----------

async function pairsView(first) {
  const token = ++state.token;
  if (first) show(page(h('h1', {}, 'Loading pairs…')), { focus: true });
  const f = state.filters;
  const query = new URLSearchParams({ limit: '100', min_score: String(f.minScore) });
  if (f.chain) query.set('chain', f.chain);
  if (f.hideFlagged) query.set('hide_flagged', 'true');

  let stats, data;
  try {
    [stats, data] = await Promise.all([api('/api/stats'), api('/api/pairs?' + query)]);
  } catch {
    if (token === state.token && first) show(failure('pairs', () => pairsView(true)));
    return;
  }
  if (token !== state.token) return;

  const pairs = data.pairs;
  const filtered = Boolean(f.chain || f.minScore > 0 || f.hideFlagged);
  const keepFocus = document.activeElement && document.activeElement.id;

  const node = page(
    h('h1', {}, 'New token pairs, scored by how they ', h('span', { class: 'span' }, 'behave over time')),
    statusLine(stats),
    stats.pairs > 0 && filtersRow(stats),
    pairs.length > 0 ? pairsTable(pairs) : emptyPairs(stats, filtered),
    pairs.length > 0 &&
      h('p', { class: 'note' },
        'Showing ' + plural(pairs.length, 'token') + ', each by its best pair. ',
        '“Looks” is how many times the pipeline has recorded the pair.'),
  );
  show(node, { focus: first, title: 'Pairs | pairwatch' });
  if (keepFocus && document.getElementById(keepFocus)) document.getElementById(keepFocus).focus();
}

function statusLine(stats) {
  const run = stats.last_run;
  if (!run) {
    return h('p', { class: 'status' }, 'The pipeline has not run yet.');
  }
  const stale = Date.now() - new Date(run.started_at).getTime() > 30 * 60000;
  const line = h('p', { class: 'status' },
    'Last run ', h('strong', {}, ago(run.started_at) + ' ago'), ': ',
    plural(run.tokens_checked, 'token') + ' checked, ',
    plural(run.snapshots_written, 'snapshot') + ' written. Tracking ',
    h('strong', {}, plural(stats.pairs, 'pair')), ' across ' + plural(stats.chains.length, 'chain') + '.');
  const problems = [];
  if (run.status === 'failed') problems.push('The last run failed, so these figures are older than they should be.');
  else if (run.status === 'partial') problems.push('The last run only partly worked; see Runs for what went wrong.');
  if (stale) problems.push('Nothing has run for over 30 minutes, so the market has moved on from what is shown here.');
  if (problems.length === 0) return line;
  return h('div', {}, line, h('p', { class: 'status alert', role: 'status' }, warnIcon(), h('span', {}, problems.join(' '))));
}

function filtersRow(stats) {
  const f = state.filters;
  const chain = h('select', { id: 'f-chain', onchange: (e) => { f.chain = e.target.value; pairsView(false); } },
    h('option', { value: '' }, 'All chains'),
    stats.chains.map((c) => h('option', { value: c.chain_id, selected: c.chain_id === f.chain }, c.chain_id + ' (' + c.pairs + ')')));
  const min = h('input', {
    id: 'f-min', type: 'number', inputmode: 'numeric', min: 0, max: 100, step: 5, value: f.minScore,
    onchange: (e) => {
      const n = Math.round(Number(e.target.value));
      f.minScore = Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
      pairsView(false);
    },
  });
  const hide = h('input', { id: 'f-hide', type: 'checkbox', checked: f.hideFlagged,
    onchange: (e) => { f.hideFlagged = e.target.checked; pairsView(false); } });
  return h('form', { class: 'filters', 'aria-label': 'Filter pairs', onsubmit: (e) => e.preventDefault() },
    h('div', { class: 'field' }, h('label', { for: 'f-chain' }, 'Chain'), chain),
    h('div', { class: 'field' }, h('label', { for: 'f-min' }, 'Lowest score'), min),
    h('label', { class: 'check' }, hide, 'Hide pairs with warnings'));
}

function emptyPairs(stats, filtered) {
  if (filtered && stats.pairs > 0) {
    return h('div', { class: 'empty' },
      h('p', {}, 'No pairs match these filters'),
      h('p', {}, 'Lower the score or include pairs with warnings to see more.'),
      h('button', { class: 'button', type: 'button', onclick: () => {
        state.filters = { chain: '', minScore: 0, hideFlagged: false };
        pairsView(false);
      } }, 'Clear the filters'));
  }
  return h('div', { class: 'empty' },
    h('p', {}, 'Nothing recorded yet'),
    h('p', {}, 'Run ', h('code', {}, 'pairwatch ingest'), ' once, or start the server with ',
      h('code', {}, '--ingest-every 300'), ', and pairs will appear here.'));
}

function pairsTable(pairs) {
  const now = Date.now();
  const rows = pairs.map((p) => h('tr', {},
    h('td', {}, h('div', { class: 'score' },
      h('span', { class: 'score__value num' }, p.score), meter(p.score, 100))),
    h('td', {}, h('a', { class: 'token', href: '#/pair/' + encodeURIComponent(p.chain_id) + '/' + encodeURIComponent(p.pair_address) },
      h('span', { class: 'token__symbol' }, p.base_symbol),
      h('span', { class: 'token__name' }, p.base_name + ' on ' + p.chain_id))),
    h('td', { class: 'r num' }, p.pair_created_at ? ago(p.pair_created_at, now).replace(/ (minute|hour|day)s?/, (m, u) => u[0]) : 'unknown'),
    h('td', { class: 'r num' }, money(p.liquidity_usd)),
    h('td', { class: 'r num wide' }, money(p.volume_h24_usd)),
    h('td', { class: 'r num wide' }, p.snapshots),
    h('td', { class: 'wide' }, flagsCell(p.flags))));
  return h('div', { class: 'table-wrap' }, h('table', {},
    h('caption', { class: 'skip' }, 'Tracked pairs, highest score first'),
    h('thead', {}, h('tr', {},
      h('th', { scope: 'col' }, 'Score'), h('th', { scope: 'col' }, 'Token'),
      h('th', { scope: 'col', class: 'r' }, 'Age'), h('th', { scope: 'col', class: 'r' }, 'Pool'),
      h('th', { scope: 'col', class: 'r wide' }, 'Volume, 24h'), h('th', { scope: 'col', class: 'r wide' }, 'Looks'),
      h('th', { scope: 'col', class: 'wide' }, 'Warnings'))),
    h('tbody', {}, rows)));
}

// ---------- one pair ----------

async function pairView(chain, address, first) {
  const token = ++state.token;
  if (first) show(page(h('h1', {}, 'Loading pair…')), { focus: true });
  let data;
  try {
    data = await api('/api/pairs/' + encodeURIComponent(chain) + '/' + encodeURIComponent(address));
  } catch {
    if (token === state.token && first) show(failure('this pair', () => pairView(chain, address, true)));
    return;
  }
  if (token !== state.token) return;
  const back = h('a', { class: 'back', href: '#/' }, '← All pairs');
  if (!data || data.history.length === 0) {
    show(page(back, h('h1', {}, 'No such pair'),
      h('p', { class: 'lede' }, 'pairwatch has never recorded a pair at this address. It may have been mistyped, or it was never surfaced by the feeds.')),
      { focus: first, title: 'No such pair | pairwatch' });
    return;
  }
  if (!first) return; // a quiet refresh must not disturb someone reading a chart

  const p = data.pair;
  const history = data.history;
  const latest = history[history.length - 1];
  const link = safeLink(p.url);

  const reasons = latest.flags.length > 0
    ? h('ul', { class: 'reasons' }, latest.flags.map((f) => h('li', { class: 'alert' }, warnIcon(), h('span', {}, FLAG_TEXT[f] || f))))
    : h('p', { class: 'reasons muted' }, 'No warnings at the last look.');

  const parts = Object.keys(PART_MAX).map((key) => {
    const got = latest.score_parts[key] || 0;
    return h('li', { class: 'part' },
      h('div', { class: 'part__head' }, h('span', {}, PART_TEXT[key][0]), h('span', { class: 'num' }, got + ' of ' + PART_MAX[key])),
      meter(got, PART_MAX[key]),
      h('p', {}, PART_TEXT[key][1]));
  });

  const node = page(
    back,
    h('h1', {}, p.base_symbol + ' / ' + p.quote_symbol),
    h('p', { class: 'lede' }, p.base_name + ', traded on ' + p.dex_id + ' on ' + p.chain_id +
      (p.pair_created_at ? '. The pair is ' + ago(p.pair_created_at) + ' old.' : '.')),
    h('p', { class: 'address' }, p.pair_address),
    h('div', { class: 'verdict' },
      h('div', {},
        h('p', { class: 'hero-score' }, latest.score, h('small', {}, ' out of 100')),
        reasons,
        h('dl', { class: 'facts' },
          h('div', {}, h('dt', {}, 'Pool'), h('dd', { class: 'num' }, money(latest.liquidity_usd))),
          h('div', {}, h('dt', {}, 'Volume, 24h'), h('dd', { class: 'num' }, money(latest.volume_h24_usd))),
          h('div', {}, h('dt', {}, 'Price'), h('dd', { class: 'num' }, price(latest.price_usd))),
          h('div', {}, h('dt', {}, 'Buys and sells, 24h'), h('dd', { class: 'num' },
            latest.buys_h24 == null ? 'unknown' : latest.buys_h24.toLocaleString('en') + ' / ' + latest.sells_h24.toLocaleString('en')))),
        link && h('p', { class: 'note' }, h('a', { class: 'button button--main', href: link, rel: 'noopener noreferrer', target: '_blank' }, 'Open on Dexscreener'))),
      h('div', {}, h('h2', {}, 'Where the score comes from'), h('ul', { class: 'parts' }, parts))),
    h('section', { class: 'section' },
      h('h2', {}, 'How it has changed'),
      h('div', { class: 'charts' },
        chart('Score', history.map((r) => ({ t: r.captured_at, v: r.score })), { max: 100, format: (v) => String(Math.round(v)) }),
        chart('Pool', history.map((r) => ({ t: r.captured_at, v: number(r.liquidity_usd) })), { format: money }))),
    h('section', { class: 'section' },
      h('h2', {}, 'Every look'),
      historyTable(history)),
  );
  show(node, { focus: true, title: p.base_symbol + ' | pairwatch' });
}

function historyTable(history) {
  const rows = history.slice().reverse().map((r) => h('tr', {},
    h('td', { class: 'num' }, when(r.captured_at)),
    h('td', { class: 'r num' }, r.score),
    h('td', { class: 'r num' }, money(r.liquidity_usd)),
    h('td', { class: 'r num wide' }, money(r.volume_h24_usd)),
    h('td', { class: 'r num wide' }, price(r.price_usd)),
    h('td', { class: 'wide' }, flagsCell(r.flags))));
  return h('div', { class: 'table-wrap' }, h('table', {},
    h('caption', { class: 'skip' }, 'Every recorded look at this pair, newest first'),
    h('thead', {}, h('tr', {},
      h('th', { scope: 'col' }, 'When'), h('th', { scope: 'col', class: 'r' }, 'Score'),
      h('th', { scope: 'col', class: 'r' }, 'Pool'), h('th', { scope: 'col', class: 'r wide' }, 'Volume, 24h'),
      h('th', { scope: 'col', class: 'r wide' }, 'Price'), h('th', { scope: 'col', class: 'wide' }, 'Warnings'))),
    h('tbody', {}, rows)));
}

// One series, one axis, starting at zero. Hover or use the arrow keys to read a point.
function chart(title, points, { max, format }) {
  const box = h('div', { class: 'chart' }, h('h3', {}, title));
  const known = points.filter((p) => p.v != null && Number.isFinite(p.v));
  if (known.length < 2) {
    box.append(h('p', {}, known.length === 0
      ? 'Nothing was reported for this, so there is nothing to draw.'
      : 'One look so far, at ' + format(known[0].v) + '. A line appears after the next run.'));
    return box;
  }
  // Drawn at the size it will be shown, so the 12px labels are never scaled down.
  const W = window.innerWidth < 832 ? Math.max(280, window.innerWidth - 64) : 560;
  const H = 200, L = 76, R = 14, T = 14, B = 30;
  const t0 = new Date(points[0].t).getTime();
  const t1 = new Date(points[points.length - 1].t).getTime();
  const top = max || Math.max(...known.map((p) => p.v)) * 1.1 || 1;
  const x = (t) => L + ((new Date(t).getTime() - t0) / (t1 - t0 || 1)) * (W - L - R);
  const y = (v) => T + (1 - v / top) * (H - T - B);

  const svg = s('svg', { viewBox: `0 0 ${W} ${H}`, role: 'img', tabindex: 0,
    'aria-label': `${title} over ${plural(known.length, 'look')}, from ${format(known[0].v)} to ${format(known[known.length - 1].v)}. Use the left and right arrow keys to read each one. The table below lists them all.` });
  for (const frac of [0, 0.5, 1]) {
    const gy = y(top * frac);
    svg.append(s('line', { class: 'chart__grid', x1: L, x2: W - R, y1: gy, y2: gy }));
    const label = s('text', { class: 'chart__label', x: L - 8, y: gy + 4, 'text-anchor': 'end' });
    label.textContent = format(top * frac);
    svg.append(label);
  }
  const first = s('text', { class: 'chart__label', x: L, y: H - 8 });
  first.textContent = when(points[0].t);
  const last = s('text', { class: 'chart__label', x: W - R, y: H - 8, 'text-anchor': 'end' });
  last.textContent = when(points[points.length - 1].t);
  svg.append(first, last);

  let d = '', open = false;
  for (const p of points) {
    if (p.v == null || !Number.isFinite(p.v)) { open = false; continue; }
    d += (open ? 'L' : 'M') + x(p.t).toFixed(1) + ' ' + y(p.v).toFixed(1);
    open = true;
  }
  svg.append(s('path', { class: 'chart__line', d }));
  if (known.length <= 24) {
    for (const p of known) svg.append(s('circle', { class: 'chart__dot', cx: x(p.t), cy: y(p.v), r: 4 }));
  }

  const cross = s('line', { class: 'chart__cross', y1: T, y2: H - B, visibility: 'hidden' });
  const dot = s('circle', { class: 'chart__dot', r: 5, visibility: 'hidden' });
  svg.append(cross, dot);
  const tip = h('div', { class: 'chart__tip num', hidden: true });
  let index = known.length - 1;

  function point(i) {
    index = Math.max(0, Math.min(known.length - 1, i));
    const p = known[index];
    cross.setAttribute('x1', x(p.t)); cross.setAttribute('x2', x(p.t));
    dot.setAttribute('cx', x(p.t)); dot.setAttribute('cy', y(p.v));
    cross.setAttribute('visibility', 'visible'); dot.setAttribute('visibility', 'visible');
    tip.textContent = format(p.v) + ' at ' + when(p.t);
    tip.hidden = false;
  }
  function clear() {
    cross.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden');
    tip.hidden = true;
  }
  svg.addEventListener('pointermove', (e) => {
    const rect = svg.getBoundingClientRect();
    const px = ((e.clientX - rect.left) / rect.width) * W;
    let best = 0;
    known.forEach((p, i) => { if (Math.abs(x(p.t) - px) < Math.abs(x(known[best].t) - px)) best = i; });
    point(best);
  });
  svg.addEventListener('pointerleave', () => { if (document.activeElement !== svg) clear(); });
  svg.addEventListener('focus', () => point(index));
  svg.addEventListener('blur', clear);
  svg.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowLeft') { point(index - 1); e.preventDefault(); }
    if (e.key === 'ArrowRight') { point(index + 1); e.preventDefault(); }
  });
  box.append(svg, tip);
  return box;
}

// ---------- runs ----------

async function runsView(first) {
  const token = ++state.token;
  if (first) show(page(h('h1', {}, 'Loading runs…')), { focus: true });
  let data;
  try {
    data = await api('/api/runs?limit=50');
  } catch {
    if (token === state.token && first) show(failure('runs', () => runsView(true)));
    return;
  }
  if (token !== state.token) return;
  const runs = data.runs;
  const words = { ok: 'Worked', partial: 'Partly worked', failed: 'Failed', running: 'Running' };
  const body = runs.length === 0
    ? h('div', { class: 'empty' }, h('p', {}, 'No runs yet'),
        h('p', {}, 'Each time the pipeline runs, it leaves a line here saying what it did, including when it fails.'))
    : h('div', { class: 'table-wrap' }, h('table', {},
        h('caption', { class: 'skip' }, 'Pipeline runs, newest first'),
        h('thead', {}, h('tr', {},
          h('th', { scope: 'col' }, 'Started'), h('th', { scope: 'col' }, 'Result'),
          h('th', { scope: 'col', class: 'r' }, 'New tokens'), h('th', { scope: 'col', class: 'r wide' }, 'Checked'),
          h('th', { scope: 'col', class: 'r' }, 'Snapshots'), h('th', { scope: 'col', class: 'r wide' }, 'Skipped'),
          h('th', { scope: 'col', class: 'wide' }, 'What went wrong'))),
        h('tbody', {}, runs.map((r) => h('tr', {},
          h('td', { class: 'num' }, when(r.started_at)),
          h('td', {}, r.status === 'ok' || r.status === 'running'
            ? words[r.status]
            : h('div', { class: 'flags' }, warnIcon(), h('span', {}, words[r.status] || r.status))),
          h('td', { class: 'r num' }, r.tokens_new),
          h('td', { class: 'r num wide' }, r.tokens_checked),
          h('td', { class: 'r num' }, r.snapshots_written),
          h('td', { class: 'r num wide' }, r.records_skipped),
          h('td', { class: 'wide' }, r.errors.length ? r.errors.join('; ') : h('span', { class: 'muted' }, 'nothing')))))));
  show(page(
    h('h1', {}, 'Pipeline runs'),
    h('p', { class: 'lede' }, 'Every run is recorded, including the ones that fail, so a gap in the data always has an explanation.'),
    body), { focus: first, title: 'Runs | pairwatch' });
}

// ---------- routing ----------

function route(first = true) {
  const parts = location.hash.replace(/^#\/?/, '').split('/').filter(Boolean).map(decodeURIComponent);
  let name = 'pairs';
  if (parts[0] === 'runs') name = 'runs';
  else if (parts[0] === 'pair' && parts.length === 3) name = 'pair';
  for (const link of document.querySelectorAll('[data-nav]')) {
    if (link.dataset.nav === name || (name === 'pair' && link.dataset.nav === 'pairs')) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  if (name === 'runs') runsView(first);
  else if (name === 'pair') pairView(parts[1], parts[2], first);
  else pairsView(first);
}

window.addEventListener('hashchange', () => route(true));
route(true);
state.timer = setInterval(() => { if (!document.hidden) route(false); }, REFRESH_MS);
