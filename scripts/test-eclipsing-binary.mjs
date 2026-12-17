import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { eclipsingBinary, eclipsingBinaryNote, hostEclipsingBinary, nearestEclipse, reportSpan } from '../src/lib/eclipsing-binary.ts';

// Types, periods and epochs as AAVSO's variable star index returned them on 2026-12-16.
const kepler47 = { Name: 'KID 10020423', VariabilityType: 'EA+BY+EP', Period: '7.44837605', Epoch: '2454963.2454', MinMag: '(0.18)Kp', OID: '243213' };
const kepler1647 = { Name: 'KID 05473556', VariabilityType: 'EA', Period: '11.258815', Epoch: '2454956.4789', OID: '243535' };
const kepler453 = { Name: 'KID 09632895', VariabilityType: 'EA', Period: '27.322116', Epoch: '2454965.4243' };
const nnSer = { Name: 'NN Ser', VariabilityType: 'EA/WD', Period: '0.130080115400', Epoch: '2447344.02577' };
const toi1338 = { Name: 'TOI-1338', VariabilityType: 'EP', Period: '95.174', Epoch: '2458342.15' };
const binary47 = eclipsingBinary('Kepler-47', kepler47);

test('a host with an eclipsing type is an eclipsing binary with its period and epoch', () => {
  assert.deepEqual(binary47, {
    host: 'Kepler-47', type: 'EA+BY+EP', periodDays: 7.44837605, epoch: 2454963.2454, periodError: 5e-9,
    url: 'https://vsx.aavso.org/index.php?view=detail.top&oid=243213',
  });
  assert.equal(eclipsingBinary('NN Ser', nnSer).periodDays, 0.1300801154);
  assert.equal(eclipsingBinary('Kepler-451', { VariabilityType: 'EA/HW+V361HYA', Period: '0.125765282' }).url, null);
  assert.equal(eclipsingBinary('Host', { VariabilityType: 'EA', Period: '3.5', Epoch: '?' }).epoch, null);
});

test('the period and epoch are dropped when the eclipsing type is not listed first', () => {
  const dpLeo = eclipsingBinary('DP Leo', { VariabilityType: 'AM+E', Period: '0.06236285650', Epoch: '2454914.8323' });
  assert.equal(dpLeo.type, 'AM+E');
  assert.deepEqual([dpLeo.periodDays, dpLeo.epoch, dpLeo.periodError], [null, null, null]);
});

test('planet transits, other variability and doubtful types are not stellar eclipses', () => {
  for (const type of ['EP', 'EP+BY', 'EP+DSCT', 'EP+UV+BY', 'ELL', 'BY', 'EA:', 'EA|EP', 'EP|EA', 'ROT', ''])
    assert.equal(eclipsingBinary('Host', { VariabilityType: type, Period: '3.5' }), null, type);
  for (const record of [null, [], 'EA', {}, { VariabilityType: 7 }]) assert.equal(eclipsingBinary('Host', record), null);
});

test('the catalogue eclipse is placed within, before or after the frames', () => {
  // Liverpool RISE, 2025-08-12: Kepler-47's frames span the predicted primary eclipse.
  const during = nearestEclipse(binary47, 2460899.51307, 2460899.61557);
  assert.equal(during.position, 'during');
  assert.ok(Math.abs(during.mid - 2460899.6011) < 0.0005);
  // Liverpool RISE, 2025-07-22: Kepler-1647, mid-eclipse 1.6 hours into the run.
  const second = nearestEclipse(eclipsingBinary('Kepler-1647', kepler1647), 2460878.55020, 2460878.68979);
  assert.equal(second.position, 'during');
  assert.ok(Math.abs(second.mid - 2460878.6156) < 0.0005);
  const after = nearestEclipse(binary47, 2460899.40, 2460899.50);
  assert.deepEqual([after.position, after.hours.toFixed(1)], ['after', '2.4']);
  const before = nearestEclipse(binary47, 2460899.70, 2460899.80);
  assert.deepEqual([before.position, before.hours.toFixed(1)], ['before', '2.4']);
  // More than six hours from the frames is not a prediction for this night.
  assert.equal(nearestEclipse(binary47, 2460900.0, 2460900.1), null);
  // A short-period binary eclipses within any run.
  assert.equal(nearestEclipse(eclipsingBinary('NN Ser', nnSer), 2460899.5, 2460899.6).position, 'during');
});

test('a period too coarse to reach the frames, or no epoch, predicts nothing', () => {
  const coarse = eclipsingBinary('Host', { VariabilityType: 'EA', Period: '7.448', Epoch: '2454963.2454' });
  assert.equal(coarse.periodError, 0.0005);
  assert.equal(nearestEclipse(coarse, 2460899.3, 2460899.9), null);
  assert.equal(nearestEclipse({ ...binary47, epoch: null }, 2460899.5, 2460899.6), null);
  assert.equal(nearestEclipse({ host: 'TOI-1338 A b', type: null, periodDays: null, epoch: null, periodError: null, url: null }, 2460899.5, 2460899.6), null);
  assert.equal(nearestEclipse(binary47, NaN, 2460899.6), null);
});

test('the note names the host, the eclipse period and the eclipse on this night', () => {
  assert.equal(eclipsingBinaryNote(binary47),
    'Kepler-47 is an eclipsing binary: its two stars pass in front of each other every 7.45 days, so a dip here may be a stellar eclipse, which EXOTIC does not fit.');
  assert.equal(eclipsingBinaryNote(binary47, nearestEclipse(binary47, 2460899.51307, 2460899.61557)),
    'Kepler-47 is an eclipsing binary: its two stars pass in front of each other every 7.45 days. A stellar eclipse is predicted to be deepest at about 02:30 UTC, during these frames, and EXOTIC does not fit it.');
  assert.match(eclipsingBinaryNote(binary47, nearestEclipse(binary47, 2460899.40, 2460899.50)),
    /every 7\.45 days\. A stellar eclipse is predicted to be deepest about 2\.4 hours after these frames end, so a dip here may be its start, which EXOTIC does not fit\.$/);
  assert.match(eclipsingBinaryNote(binary47, nearestEclipse(binary47, 2460899.70, 2460899.80)),
    /deepest about 2\.4 hours before these frames begin, so a dip here may be its end, which EXOTIC does not fit\.$/);
  assert.match(eclipsingBinaryNote(binary47, { mid: 2460899.6011, position: 'after', hours: 0.4 }), /deepest less than an hour after these frames end/);
  assert.match(eclipsingBinaryNote(eclipsingBinary('NN Ser', nnSer)), /each other every 3\.1 hours, so/);
  assert.match(eclipsingBinaryNote({ ...binary47, periodDays: null }), /each other, so a dip here/);
  assert.equal(eclipsingBinaryNote({ host: 'TOI-1338 A b', type: null, periodDays: null, epoch: null, periodError: null, url: null }),
    'TOI-1338 A b orbits a pair of stars that can pass in front of each other, so a dip here may be a stellar eclipse, which EXOTIC does not fit.');
});

test('the first and last times are read from an EXOTIC report', () => {
  const report = '#TYPE=EXOPLANET\n#DATE,DIFF,ERR,DETREND_1,DETREND_2\n2460899.51365006,1.11,0.06,1.06,1.04\n2460899.51307116,1.12,0.06,1.06,1.04\n2460899.6155733,1.03,0.06,1.29,0.95\n';
  assert.deepEqual(reportSpan(report), [2460899.51307116, 2460899.6155733]);
  assert.equal(reportSpan('#TYPE=EXOPLANET\n'), null);
});

// Serves the two catalogues from fixed replies and records what was asked.
function catalogues(replies) {
  const requests = [];
  const original = globalThis.fetch;
  globalThis.fetch = async address => {
    const url = new URL(address);
    const query = url.searchParams;
    const kind = url.hostname === 'vsx.aavso.org' ? query.get('view') === 'api.object' ? 'name' : 'position' : 'nasa';
    requests.push(kind === 'name' ? `name ${query.get('ident')}` : kind === 'position' ? `position ${query.get('ra')} ${query.get('dec')} ${query.get('radius')}` : query.get('query'));
    const reply = replies[kind];
    if (reply === undefined) return { ok: false, json: async () => ({}) };
    return { ok: true, json: async () => kind === 'name' ? { VSXObject: reply } : kind === 'position' ? { VSXObjects: reply } : reply };
  };
  return { requests, restore: () => { globalThis.fetch = original; } };
}

test('the lookup asks for the host star, caches the answer and never caches an outage', async () => {
  const replies = {};
  const { requests, restore } = catalogues(replies);
  try {
    await assert.rejects(hostEclipsingBinary('Kepler-47 b'));
    replies.name = kepler47;
    assert.equal((await hostEclipsingBinary('Kepler-47 b')).periodDays, 7.44837605);
    assert.equal((await hostEclipsingBinary('kepler-47  b')).host, 'Kepler-47');
    assert.deepEqual(requests, ['name Kepler-47', 'name Kepler-47']);
    // A name without a planet suffix has no host to look up.
    assert.equal(await hostEclipsingBinary('Kepler47'), null);
    assert.equal(requests.length, 2);
  } finally { restore(); }
});

test('a host the index does not hold by name is found by NASA\'s coordinates', async () => {
  const { requests, restore } = catalogues({ name: [], nasa: [{ ra: 298.0791, dec: 46.2764, cb_flag: 1, tran_flag: 1 }], position: { VSXObject: [toi1338, kepler453] } });
  try {
    const found = await hostEclipsingBinary('Kepler-453 b');
    assert.deepEqual([found.host, found.type, found.periodDays], ['Kepler-453', 'EA', 27.322116]);
    assert.deepEqual(requests, ['name Kepler-453', "select top 2 ra,dec,cb_flag,tran_flag from ps where pl_name='Kepler-453 b' and default_flag=1", 'position 298.0791 46.2764 0.001']);
  } finally { restore(); }
});

test('a transiting planet around both stars is flagged when the index records only its transit', async () => {
  const circumbinary = catalogues({ name: toi1338, nasa: [{ ra: 99.5, dec: -59.5, cb_flag: 1, tran_flag: 1 }] });
  try {
    assert.deepEqual(await hostEclipsingBinary('TOI-1338 b'), { host: 'TOI-1338 b', type: null, periodDays: null, epoch: null, periodError: null, url: null });
    // The index holds the star, so its neighbours are not searched.
    assert.equal(circumbinary.requests.length, 2);
  } finally { circumbinary.restore(); }
  // An ordinary host, a planet that does not transit, a candidate NASA does not list, and no eclipsing star at the position.
  for (const [planet, replies] of [
    ['Qatar-1 b', { name: { VariabilityType: 'EP' }, nasa: [{ ra: 1, dec: 2, cb_flag: 0, tran_flag: 1 }] }],
    ['HD 202206 c', { name: [], nasa: [{ ra: 1, dec: 2, cb_flag: 1, tran_flag: 0 }], position: [] }],
    ['TOI-4600.01', { name: [], nasa: [] }],
    ['K2-141 b', { name: [], nasa: [{ ra: 1, dec: 2, cb_flag: 0, tran_flag: 1 }], position: { VSXObject: toi1338 } }],
  ]) {
    const { restore } = catalogues(replies);
    try { assert.equal(await hostEclipsingBinary(planet), null, planet); } finally { restore(); }
  }
  // NASA being unreachable is an outage, not "not a binary".
  const outage = catalogues({ name: { VariabilityType: 'EP' } });
  try { await assert.rejects(hostEclipsingBinary('WASP-12 b')); } finally { outage.restore(); }
});

// Renders a note component with the given saved state, in hook order, and collects its text.
function component(name, props, states, fetcher = async () => ({ ok: false })) {
  const source = ts.transpileModule(readFileSync(new URL('../src/components/result-caution.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const effects = [], exports = {};
  let index = 0;
  const jsx = (type, props) => ({ type, props });
  vm.runInNewContext(source, { exports, AbortController, URLSearchParams, Date, Math, Number, fetch: fetcher, setTimeout: callback => { callback(); return 1; }, clearTimeout() {}, require: name => ({
    react: { useState: () => { const slot = index++; return [states[slot], next => { states[slot] = next; }]; }, useEffect: callback => effects.push(callback) },
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    '@/lib/eclipsing-binary': { eclipsingBinaryNote, nearestEclipse, reportSpan },
  })[name] });
  const text = node => Array.isArray(node) ? node.map(text).join('') : node && typeof node === 'object' ? text(node.props.children) : typeof node === 'string' ? node : '';
  const links = node => Array.isArray(node) ? node.flatMap(links) : node && typeof node === 'object' ? [...(node.type === 'a' ? [node.props.href] : []), ...links(node.props.children)] : [];
  const render = () => {
    index = 0; effects.length = 0;
    const node = exports[name](props);
    return node && { className: node.props.className, text: text(node).replace(/\s+/g, ' ').trim(), links: links(node) };
  };
  return { render, effects, states };
}
const found = (planet, binary) => ({ planet, binary });
const yellow = 'submission-state submission-state--warning';
const sentence = eclipsingBinaryNote(binary47);

test('the result note states the missing transit, the eclipsing binary, or both', () => {
  assert.equal(component('ResultCaution', { planet: 'Qatar-1 b', transitOutsideFrames: false }, [null, null]).render(), null);
  assert.deepEqual(component('ResultCaution', { planet: 'Qatar-1 b', transitOutsideFrames: true }, [null, null]).render(), { className: yellow, links: [],
    text: 'EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit. Check it before submitting.' });
  assert.deepEqual(component('ResultCaution', { planet: 'Kepler-47 b', transitOutsideFrames: true }, [found('Kepler-47 b', binary47), null]).render(), { className: yellow, links: [binary47.url],
    text: `EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit. ${sentence} Variable star record (AAVSO). Check it before submitting.` });
  assert.equal(component('ResultCaution', { planet: 'Kepler-47 b', transitOutsideFrames: false }, [found('Kepler-47 b', binary47), null]).render().text,
    `${sentence} Variable star record (AAVSO). Check it before submitting.`);
  // A record fetched for another observation's planet is not shown.
  assert.equal(component('ResultCaution', { planet: 'Qatar-1 b', transitOutsideFrames: false }, [found('Kepler-47 b', binary47), null]).render(), null);
});

test('the result note places the eclipse from the report\'s times', async () => {
  const requests = [];
  const report = '#DATE,DIFF,ERR,DETREND_1,DETREND_2\n2460899.51307116,1.12,0.06,1.06,1.04\n2460899.6155733,1.03,0.06,1.29,0.95\n';
  const shown = component('ResultCaution', { planet: 'Kepler-47 b', transitOutsideFrames: true, reportUrl: '/report.txt' }, [null, null], async url => {
    requests.push(url);
    return url === '/report.txt' ? { ok: true, text: async () => report } : { ok: true, json: async () => ({ binary: binary47 }) };
  });
  assert.match(shown.render().text, /^EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit\. Check it before submitting\.$/);
  shown.effects.forEach(effect => effect());
  await new Promise(setImmediate);
  assert.deepEqual(requests, ['/api/eclipsing-binary?planet=Kepler-47+b&v=2']);
  assert.equal(shown.states[0].binary, binary47);
  assert.match(shown.render().text, /every 7\.45 days, so a dip here may be a stellar eclipse/);
  shown.effects.forEach(effect => effect());
  await new Promise(setImmediate);
  assert.equal(requests.at(-1), '/report.txt');
  assert.match(shown.render().text, /A stellar eclipse is predicted to be deepest at about 02:30 UTC, during these frames, and EXOTIC does not fit it\. Variable star record \(AAVSO\)\. Check it before submitting\.$/);
  // Times read from another observation's report are not used.
  assert.match(component('ResultCaution', { planet: 'Kepler-47 b', transitOutsideFrames: false, reportUrl: '/other.txt' }, [found('Kepler-47 b', binary47), { url: '/report.txt', times: [2460899.51, 2460899.62] }]).render().text, /so a dip here may be a stellar eclipse/);
});

test('the result note keeps the result when a lookup fails', async () => {
  const failed = component('ResultCaution', { planet: 'Kepler-47 b', transitOutsideFrames: true, reportUrl: '/report.txt' }, [null, null], async () => { throw new TypeError('offline'); });
  failed.render(); failed.effects.forEach(effect => effect());
  await new Promise(setImmediate);
  assert.equal(failed.states[0], null);
  assert.match(failed.render().text, /^EXOTIC predicted no transit midpoint/);
});

test('the note before a run uses the retained frames\' times', () => {
  const frames = ['2025-08-12T00:14:16.993Z', '2025-08-12T01:30:00.000Z', '2025-08-12T02:41:53.000Z'];
  assert.equal(component('EclipsingBinaryNote', { planet: 'Qatar-1 b', times: frames }, [null]).render(), null);
  assert.deepEqual(component('EclipsingBinaryNote', { planet: 'Kepler-47 b', times: frames }, [found('Kepler-47 b', binary47)]).render(), { className: yellow, links: [binary47.url],
    text: 'Kepler-47 is an eclipsing binary: its two stars pass in front of each other every 7.45 days. A stellar eclipse is predicted to be deepest at about 02:30 UTC, during these frames, and EXOTIC does not fit it. Variable star record (AAVSO).' });
  // Frames cut back to the hours before the eclipse.
  assert.match(component('EclipsingBinaryNote', { planet: 'Kepler-47 b', times: frames.slice(0, 2) }, [found('Kepler-47 b', binary47)]).render().text,
    /deepest less than an hour after these frames end, so a dip here may be its start/);
  assert.equal(component('EclipsingBinaryNote', { planet: 'Kepler-47 b', times: [] }, [found('Kepler-47 b', binary47)]).render().text, `${sentence} Variable star record (AAVSO).`);
});
