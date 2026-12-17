import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';
import { eclipsingBinary, eclipsingBinaryNote, hostEclipsingBinary } from '../src/lib/eclipsing-binary.ts';

// Types and periods as AAVSO's variable star index returned them on 2026-12-16.
const kepler47 = { Name: 'KID 10020423', VariabilityType: 'EA+BY+EP', Period: '7.44837605', Epoch: '2454963.2454', MinMag: '(0.18)Kp', OID: '243213' };
const nnSer = { Name: 'NN Ser', VariabilityType: 'EA/WD', Period: '0.130080115400' };

test('a host with an eclipsing type is an eclipsing binary with its period', () => {
  assert.deepEqual(eclipsingBinary('Kepler-47', kepler47), {
    host: 'Kepler-47', type: 'EA+BY+EP', periodDays: 7.44837605, url: 'https://vsx.aavso.org/index.php?view=detail.top&oid=243213',
  });
  assert.equal(eclipsingBinary('NN Ser', nnSer).periodDays, 0.1300801154);
  assert.equal(eclipsingBinary('Kepler-451', { VariabilityType: 'EA/HW+V361HYA', Period: '0.125765282' }).url, null);
});

test('the period is dropped when the eclipsing type is not listed first', () => {
  const dpLeo = eclipsingBinary('DP Leo', { VariabilityType: 'AM+E', Period: '0.06236285650' });
  assert.equal(dpLeo.type, 'AM+E');
  assert.equal(dpLeo.periodDays, null);
});

test('planet transits, other variability and doubtful types are not stellar eclipses', () => {
  for (const type of ['EP', 'EP+BY', 'EP+DSCT', 'EP+UV+BY', 'ELL', 'BY', 'EA:', 'EA|EP', 'EP|EA', 'ROT', ''])
    assert.equal(eclipsingBinary('Host', { VariabilityType: type, Period: '3.5' }), null, type);
  for (const record of [null, [], 'EA', {}, { VariabilityType: 7 }]) assert.equal(eclipsingBinary('Host', record), null);
});

test('the note names the host and the eclipse period', () => {
  assert.equal(eclipsingBinaryNote(eclipsingBinary('Kepler-47', kepler47)),
    'Kepler-47 is an eclipsing binary: its two stars pass in front of each other every 7.45 days, so a dip here may be a stellar eclipse, which EXOTIC does not fit.');
  assert.match(eclipsingBinaryNote(eclipsingBinary('NN Ser', nnSer)), /each other every 3\.1 hours, so/);
  assert.match(eclipsingBinaryNote({ host: 'DP Leo', type: 'AM+E', periodDays: null, url: null }), /each other, so a dip here/);
});

test('the lookup asks for the host star, caches the answer and never caches an outage', async () => {
  const original = globalThis.fetch;
  const requests = [];
  let reply = { ok: false, json: async () => ({}) };
  globalThis.fetch = async url => { requests.push(String(url)); return reply; };
  try {
    await assert.rejects(hostEclipsingBinary('Kepler-47 b'));
    reply = { ok: true, json: async () => ({ VSXObject: kepler47 }) };
    assert.equal((await hostEclipsingBinary('Kepler-47 b')).periodDays, 7.44837605);
    assert.equal((await hostEclipsingBinary('Kepler-47 c')).host, 'Kepler-47');
    assert.equal(requests.length, 2);
    assert.equal(new URL(requests[1]).searchParams.get('ident'), 'Kepler-47');
    // A star the index does not hold comes back as an empty list.
    reply = { ok: true, json: async () => ({ VSXObject: [] }) };
    assert.equal(await hostEclipsingBinary('K2-141 b'), null);
    assert.equal(await hostEclipsingBinary('TOI-4600.01'), null);
    assert.equal(new URL(requests.at(-1)).searchParams.get('ident'), 'TOI-4600');
    // A name without a planet suffix has no host to look up.
    assert.equal(await hostEclipsingBinary('Kepler47'), null);
    assert.equal(requests.length, 4);
  } finally { globalThis.fetch = original; }
});

// Renders the results page's yellow note with the given saved state and collects its text.
function caution(props, found, fetcher = async () => ({ ok: false })) {
  const source = ts.transpileModule(readFileSync(new URL('../src/components/result-caution.tsx', import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  const state = { found }, effects = [], exports = {};
  const jsx = (type, props) => ({ type, props });
  vm.runInNewContext(source, { exports, AbortController, URLSearchParams, fetch: fetcher, require: name => ({
    react: { useState: () => [state.found, next => { state.found = next; }], useEffect: callback => effects.push(callback) },
    'react/jsx-runtime': { jsx, jsxs: jsx, Fragment: 'Fragment' },
    '@/lib/eclipsing-binary': { eclipsingBinaryNote },
  })[name] });
  const text = node => Array.isArray(node) ? node.map(text).join('') : node && typeof node === 'object' ? text(node.props.children) : typeof node === 'string' ? node : '';
  const links = node => Array.isArray(node) ? node.flatMap(links) : node && typeof node === 'object' ? [...(node.type === 'a' ? [node.props.href] : []), ...links(node.props.children)] : [];
  const render = () => { const node = exports.ResultCaution(props); return node && { className: node.props.className, text: text(node).replace(/\s+/g, ' ').trim(), links: links(node) }; };
  return { render, effects, state };
}

test('the yellow note states the missing transit, the eclipsing binary, or both', () => {
  const binary = eclipsingBinary('Kepler-47', kepler47);
  const sentence = eclipsingBinaryNote(binary);
  assert.equal(caution({ planet: 'Qatar-1 b', transitOutsideFrames: false }, null).render(), null);
  assert.deepEqual(caution({ planet: 'Qatar-1 b', transitOutsideFrames: true }, null).render(), { className: 'submission-state submission-state--warning', links: [],
    text: 'EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit. Check it before submitting.' });
  assert.deepEqual(caution({ planet: 'Kepler-47 b', transitOutsideFrames: true }, { planet: 'Kepler-47 b', binary }).render(), { className: 'submission-state submission-state--warning', links: [binary.url],
    text: `EXOTIC predicted no transit midpoint in these frames, so this light curve may not show a transit. ${sentence} Variable star record (AAVSO). Check it before submitting.` });
  assert.equal(caution({ planet: 'Kepler-47 b', transitOutsideFrames: false }, { planet: 'Kepler-47 b', binary }).render().text,
    `${sentence} Variable star record (AAVSO). Check it before submitting.`);
  // A record fetched for another observation's planet is not shown.
  assert.equal(caution({ planet: 'Qatar-1 b', transitOutsideFrames: false }, { planet: 'Kepler-47 b', binary }).render(), null);
});

test('the yellow note asks for the planet\'s host record and keeps the result when the lookup fails', async () => {
  const requests = [];
  const binary = eclipsingBinary('Kepler-47', kepler47);
  const shown = caution({ planet: 'Kepler-47 b', transitOutsideFrames: false }, null, async url => { requests.push(url); return { ok: true, json: async () => ({ binary }) }; });
  assert.equal(shown.render(), null);
  shown.effects[0]();
  await new Promise(setImmediate);
  assert.deepEqual(requests, ['/api/eclipsing-binary?planet=Kepler-47+b']);
  assert.equal(shown.state.found.planet, 'Kepler-47 b');
  assert.equal(shown.state.found.binary, binary);
  assert.match(shown.render().text, /^Kepler-47 is an eclipsing binary/);
  const failed = caution({ planet: 'Kepler-47 b', transitOutsideFrames: true }, null, async () => { throw new TypeError('offline'); });
  failed.render(); failed.effects[0]();
  await new Promise(setImmediate);
  assert.equal(failed.state.found, null);
  assert.match(failed.render().text, /^EXOTIC predicted no transit midpoint/);
});
