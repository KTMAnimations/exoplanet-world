import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import ts from 'typescript';

function moduleAt(path, mocks, globals = {}) {
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL(path, import.meta.url), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, { exports, require: name => mocks[name], ...globals });
  return exports;
}

test('status polling recovers from an HTML 502 without clearing action errors', async () => {
  const states = [];
  let cursor = 0;
  let effect;
  let retry;
  const responses = [new Response('<!DOCTYPE html>', { status: 502 })];
  const jsx = (type, props) => ({ type, props });
  const Component = moduleAt('../src/components/reference-aids.tsx', {
    react: {
      useState: initial => {
        const index = cursor++;
        if (!(index in states)) states[index] = initial;
        return [states[index], value => { states[index] = value; }];
      },
      useRef: value => ({ current: value }), useLayoutEffect: () => {},
      useEffect: callback => { effect = callback; },
    },
    'react/jsx-runtime': { jsx, jsxs: jsx }, 'lucide-react': {},
    '@/lib/api-response': moduleAt('../src/lib/api-response.ts', {}, { Error }),
    '@/lib/reference-aids': moduleAt('../src/lib/reference-aids.ts', {}),
    '@/lib/fits-display': { pixelsForFrame: () => {} },
  }, {
    AbortController, AbortSignal, URLSearchParams, Error,
    fetch: async () => responses.shift(),
    setTimeout: callback => { retry = callback; return 1; }, clearTimeout: () => {},
  }).ReferenceAids;
  const props = {
    jobId: 'job', planetName: 'CoRoT-2 b', disabled: false,
    reference: { reference_file: 'frame', frame_review_revision: 'rev', width: 10, height: 10,
      calibration: { available: true, counts: { bias: 0, dark: 0, flat: 0 }, warnings: [] } },
    onPreview: () => {}, onSolution: () => {},
  };
  const render = () => { cursor = 0; return Component(props); };
  const flush = () => new Promise(resolve => setImmediate(resolve));
  render();
  const cleanup = effect();
  await flush();
  assert.match(JSON.stringify(render()), /HTTP 502.*Reconnecting automatically/);
  // A separate calibration request fails while status is disconnected.
  responses.push(new Response(JSON.stringify({ error: 'Calibration unavailable' }), { status: 502 }));
  await render().props.children[0].props.children[0].props.onClick();
  responses.push(new Response(JSON.stringify({ state: 'solving', configured: true,
    reference_file: 'frame', frame_review_revision: 'rev', planet_name: 'CoRoT-2 b' })));
  await retry();
  const recovered = JSON.stringify(render());
  assert.doesNotMatch(recovered, /HTTP 502|Reconnecting automatically/);
  assert.match(recovered, /Calibration unavailable/);
  assert.match(recovered, /Plate solving…/);
  cleanup();
});
