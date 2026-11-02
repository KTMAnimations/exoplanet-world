import test from "node:test";
import assert from "node:assert/strict";
import * as comparison from "../src/lib/transit-comparison.ts";
import * as transitGeometry from "../src/lib/transit-geometry.ts";
const { uniformTransitFlux, limbDarkenedFlux, transitPosition, validTransitGeometry, limbIntensity, savedTransitFlux } = transitGeometry;

test("uniform overlap has exact central depth and no loss outside contact", () => {
  assert.equal(uniformTransitFlux(0, .1), .99);
  assert.equal(uniformTransitFlux(1.1, .1), 1);
  assert.equal(uniformTransitFlux(0, 1), 0);
  assert.ok(uniformTransitFlux(1, .1) > .99 && uniformTransitFlux(1, .1) < 1);
});
test("limb darkening increases a central transit depth and remains symmetric", () => {
  assert.ok(limbDarkenedFlux(0,.1,.3,.2) < .99);
  const model = { radiusRatio: .1, scaledAxis: 8, inclination: 89, u1: .3, u2: .2 };
  assert.ok(validTransitGeometry(model));
  assert.equal(transitPosition(.02,model).flux, transitPosition(-.02,model).flux);
  assert.equal(transitPosition(.5,model).flux, 1);
  assert.ok(!validTransitGeometry({ ...model, u1: .9, u2: .9 }));
});

test('nonlinear coefficients preserve the EXOTIC law, including negative coefficients', () => {
  const model = {radiusRatio:.185,scaledAxis:6,inclination:82.2,u1:.3,u2:.2,
    limbDarkening:{law:'claret',coefficients:[2.029,-3.594,4.052,-1.487],filter:'CV'}};
  assert.ok(validTransitGeometry(model));
  assert.equal(limbIntensity(1,model),1);
  assert.ok(Math.abs(limbIntensity(0,model)-.0) < 1e-12);
  assert.ok(validTransitGeometry({...model,limbDarkening:{law:'claret',coefficients:[2.030,-3.594,4.052,-1.487]}}));
  assert.ok(transitPosition(0,model).flux < 1);
  // Quadratic I(mu) is exactly a special case of the four-coefficient law.
  const quadraticAsClaret = {law:'claret',coefficients:[0,.7,0,-.2]};
  for(const z of [0,.2,.8,1,1.1]) assert.ok(Math.abs(limbDarkenedFlux(z,.1,.3,.2)-limbDarkenedFlux(z,.1,0,0,quadraticAsClaret))<1e-12);
  assert.ok(!validTransitGeometry({...model,limbDarkening:{law:'claret',coefficients:[2,0,0,0]}}));
});

test('small planets give a smooth, accurate limb-darkened curve', () => {
  // TOI-4600 b in Sloan r' (EXOTIC coefficients from a saved fit).
  const ld = {law:'claret',coefficients:[1.839,-3.062,3.448,-1.225]}, k = .0769, flux = z => limbDarkenedFlux(z,k,0,0,ld);
  const intensity = mu => limbIntensity(mu,{u1:0,u2:0,limbDarkening:ld});
  let total = 0, blocked = 0;
  for (let i = 0; i < 1e6; i++) { const r = (i+.5)/1e6, weight = intensity(Math.sqrt(1-r*r))*r; total += weight; if (r < k) blocked += weight; }
  assert.ok(Math.abs(1-flux(0)-blocked/total) < 1e-6, 'Central depth matches direct integration');
  for (let z = .002; z < .85; z += .002) assert.ok(Math.abs(flux(z-.002)-2*flux(z)+flux(z+.002)) < 1e-5, `No ripple at z=${z.toFixed(3)}`);
});

test('native curve playback interpolates model samples without extrapolating',()=>{
  const curve=[{phase:-.02,flux:1},{phase:0,flux:.96},{phase:.02,flux:1}];
  assert.equal(savedTransitFlux(0,curve),.96);
  assert.equal(savedTransitFlux(.02,curve),1);
  assert.equal(savedTransitFlux(.01,curve),.98);
  assert.equal(savedTransitFlux(.03,curve),null);
  assert.equal(savedTransitFlux(-.03,curve),null);
});

test("opening the visualizer fetches NASA geometry without a button click", async () => {
  const { readFileSync } = await import("node:fs");
  const { default: vm } = await import("node:vm");
  const { default: ts } = await import("typescript");
  const effects = [], values = [], calls = [];
  const jsx = (type, props) => ({ type, props });
  const exports = {};
  const source = ts.transpileModule(readFileSync(new URL("../src/components/transit-visualizer.tsx", import.meta.url), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  vm.runInNewContext(source, {
    exports, URLSearchParams, AbortController, AbortSignal, Error,
    require: name => ({
      react: { useState: initial => [initial, value => values.push(typeof value === "function" ? value({u1:.3,u2:.2}) : value)],
        useRef: value => ({ current: value }), useEffect: callback => effects.push(callback), useId: () => "gradient", useMemo: callback => callback() },
      "react/jsx-runtime": { jsx, jsxs: jsx },
      "@/lib/execution-context": {useObservationFetch: () => async (url, options) => { calls.push({url,options}); return new Response(JSON.stringify({radiusRatio:.15,scaledAxis:7,inclination:88})); }},
      "@/lib/transit-geometry": transitGeometry,
      "@/lib/transit-comparison": comparison,
      "@/lib/reference-aids": { catalogHost: name => name.endsWith(" b") },
      "@/lib/api-response": { readApiResponse: response => response.json() },
    })[name],
    fetch: async (url, options) => { calls.push({url,options}); return new Response(JSON.stringify({radiusRatio:.15,scaledAxis:7,inclination:88})); },
  });
  const tree = exports.TransitVisualizer({jobId:"job",planetName:"K2-31 b"});
  assert.equal(tree.props.open, true);
  const controls = tree.props.children[1].props.children;
  controls.type(controls.props);
  assert.equal(calls.length, 0);
  const cleanups = effects.map(callback => callback());
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /transit-model.*planet_name=K2-31/);
  assert.ok(values.some(value => value?.radiusRatio === .15 && value?.scaledAxis === 7));
  cleanups.forEach(cleanup => cleanup?.());
  assert.equal(calls[0].options.signal.aborted, true);
});


test("parameter comparisons preserve asymmetric uncertainties and missing values", () => {
  assert.equal(comparison.formatTransitParameter({value:.1655,plus:.002,minus:.003,kind:"published"}), "0.1655 +0.002 / −0.003");
  assert.equal(comparison.formatTransitParameter({value:88,plus:.3,minus:.3,kind:"fitted"}), "88 ± 0.3");
  assert.equal(comparison.formatTransitParameter({value:1.4448,plus:.1128,minus:.1128,kind:"derived"}), "1.44 ± 0.11");
  assert.equal(comparison.formatTransitParameter(null), "—");
  assert.equal(comparison.formatTransitParameter({value:NaN,plus:1,minus:1,kind:"fitted"}), "—");
  assert.equal(comparison.comparisonGeometry({radiusRatio:{value:.1}}), null);
});

async function visualizerHarness(props, fetcher) {
  const {readFileSync}=await import('node:fs'); const {default:vm}=await import('node:vm'); const {default:ts}=await import('typescript');
  const slots=[],effects=[];let cursor=0,dirty=true,tree;
  const changed=(before,deps)=>!before||deps.some((value,i)=>!Object.is(value,before[i]));
  const react={
    useState(initial){const index=cursor++;slots[index]??={value:initial};return[slots[index].value,value=>{const next=typeof value==='function'?value(slots[index].value):value;if(!Object.is(next,slots[index].value)){slots[index].value=next;dirty=true;}}];},
    useRef(initial){return slots[cursor++]??={current:initial};},useId:()=>"gradient",useMemo:callback=>callback(),
    useEffect(callback,deps){const index=cursor++;if(changed(slots[index]?.deps,deps))effects.push(()=>{slots[index]?.cleanup?.();slots[index]={deps,cleanup:callback()};});},
  };
  const jsx=(type,props)=>({type,props});const exports={};
  const source=ts.transpileModule(readFileSync(new URL('../src/components/transit-visualizer.tsx',import.meta.url),'utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.ReactJSX}}).outputText;
  vm.runInNewContext(source+'\nexports.Controls=GeometryControls;',{exports,require:name=>({react,'react/jsx-runtime':{jsx,jsxs:jsx},'@/lib/execution-context':{useObservationFetch:()=>fetcher},'@/lib/transit-geometry':transitGeometry,'@/lib/transit-comparison':comparison,'@/lib/reference-aids':{catalogHost:name=>name.endsWith(' b')},'@/lib/api-response':{readApiResponse:async response=>{const data=await response.json();if(!response.ok)throw Error(data.error);return data;}}})[name],fetch:fetcher,AbortController,AbortSignal,URLSearchParams,Error});
  return {async settle(){for(let i=0;i<30;i++){if(dirty){dirty=false;cursor=0;tree=exports.Controls(props);effects.splice(0).forEach(run=>run());}await new Promise(resolve=>setImmediate(resolve));if(!dirty)return tree;}throw Error('Did not settle');},cleanup(){slots.forEach(slot=>slot?.cleanup?.());}};
}
const nodes=tree=>Array.isArray(tree)?tree.flatMap(nodes):tree&&typeof tree==='object'?[tree,...nodes(tree.props?.children)]:[];
const measure=(value,kind='fitted')=>({value,plus:.01,minus:.01,kind});
const fitted={planetName:'TrES-3 b',parameters:{radiusRatio:measure(.18),inclination:measure(82),scaledAxis:measure(6,'fixed'),period:measure(1.3,'fixed')}};
const published={planetName:'TrES-3 b',parameters:{radiusRatio:measure(.16,'published'),inclination:measure(81,'published'),scaledAxis:measure(5.9,'published')},fetchedAt:'2026-10-19T00:00:00Z',sourceUrl:'https://exoplanetarchive.ipac.caltech.edu/overview/TrES-3%20b',stale:false};

test('local fit values appear while NASA is pending and survive its failure',async()=>{
  let release;const calls=[];
  const harness=await visualizerHarness({jobId:'job',planetName:'TRES-3 b',resultReady:true},async url=>{
    calls.push(url);if(url.includes('catalog=false'))return Response.json({result:fitted});
    await new Promise(resolve=>{release=resolve;});return Response.json({nasa:null,result:fitted,nasaError:'NASA is temporarily unavailable.'});
  });
  let tree=await harness.settle();assert.equal(calls.length,2);
  assert.match(JSON.stringify(tree),/0.18 ± 0.01/);
  release();tree=await harness.settle();assert.match(JSON.stringify(tree),/NASA is temporarily unavailable/);
  assert.match(JSON.stringify(tree),/0.18 ± 0.01/);harness.cleanup();
});

test('your calculated values draw the saved EXOTIC curve and keep it separate from edits',async()=>{
  const result={...fitted,curve:[{phase:-.02,flux:1},{phase:0,flux:.955},{phase:.02,flux:1}],limbDarkening:{law:'claret',coefficients:[2.029,-3.594,4.052,-1.487],filter:'CV'}};
  const harness=await visualizerHarness({jobId:'job',planetName:'TrES-3 b',resultReady:true},async()=>Response.json({result,nasa:published}));
  let tree=await harness.settle();
  assert.ok(nodes(tree).find(node=>node.type==='button'&&node.props.children==='Your calculated values').props['aria-pressed']);
  let chart=nodes(tree).find(node=>node.props?.['aria-label']==='Saved EXOTIC model versus orbital phase');
  assert.ok(chart);assert.match(JSON.stringify(chart),/M40,20 L300,/);
  const slider=nodes(tree).find(node=>node.props?.['aria-label']==='Transit orbital phase');
  assert.equal(slider.props.min,-.02);assert.equal(slider.props.max,.02);
  slider.props.onChange({target:{value:'0'}});tree=await harness.settle();
  chart=nodes(tree).find(node=>node.props?.['aria-label']==='Saved EXOTIC model versus orbital phase');
  assert.equal(nodes(chart).find(node=>node.type==='circle').props.cx,300);
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='NASA values').props.onClick();
  tree=await harness.settle();assert.equal(nodes(tree).some(node=>node.props?.['aria-label']==='Saved EXOTIC model versus orbital phase'),false);
  assert.match(JSON.stringify(tree),/EXOTIC nonlinear limb darkening/);
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='Your calculated values').props.onClick();tree=await harness.settle();
  nodes(tree).find(node=>node.type==='input'&&node.props.value===.18).props.onChange({target:{value:'.2'}});tree=await harness.settle();
  assert.equal(nodes(tree).some(node=>node.props?.['aria-label']==='Saved EXOTIC model versus orbital phase'),false);
  assert.match(JSON.stringify(tree),/0.18 ± 0.01/);
  harness.cleanup();
});

test('editing the illustration does not change fitted table values or get overwritten by a late lookup',async()=>{
  let release;
  const harness=await visualizerHarness({jobId:'job',planetName:'TrES-3 b',resultReady:true},async url=>{
    if(url.includes('catalog=false'))return Response.json({result:fitted});
    await new Promise(resolve=>{release=resolve;});return Response.json({nasa:published,result:fitted});
  });
  let tree=await harness.settle();
  const radius=nodes(tree).find(node=>node.type==='input'&&node.props.value===.18);
  radius.props.onChange({target:{value:'.25'}});await harness.settle();release();tree=await harness.settle();
  assert.ok(nodes(tree).some(node=>node.type==='input'&&node.props.value===.25));
  assert.match(JSON.stringify(tree),/0.18 ± 0.01/);
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='NASA values').props.onClick();
  tree=await harness.settle();assert.ok(nodes(tree).some(node=>node.type==='input'&&node.props.value===.16));
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='Your calculated values').props.onClick();
  tree=await harness.settle();assert.ok(nodes(tree).some(node=>node.type==='input'&&node.props.value===.18));
  harness.cleanup();
});

test('partial NASA geometry remains visible and saved catalog values are labelled',async()=>{
  const calls=[];
  const harness=await visualizerHarness({jobId:'job',planetName:'TrES-3 b',resultReady:false},async url=>{calls.push(url);return Response.json({nasa:{...published,stale:true,parameters:{...published.parameters,scaledAxis:null}},nasaError:'Showing saved published values.'});});
  let tree=await harness.settle();
  assert.match(JSON.stringify(tree),/0.16 ± 0.01/);assert.ok(nodes(tree).some(node=>node.type==='th'&&JSON.stringify(node.props.children).includes('(saved)')));
  assert.match(JSON.stringify(tree),/NASA geometry unavailable: missing a\/R★/);
  assert.ok(nodes(tree).some(node=>node.type==='details'&&node.props.open===true));
  assert.equal(nodes(tree).some(node=>node.type==='svg'),false);
  assert.equal(nodes(tree).find(node=>node.type==='button'&&node.props.children==='NASA values').props.disabled,true);
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='Retry NASA lookup').props.onClick();
  tree=await harness.settle();assert.ok(calls[1].includes('refresh=true'));harness.cleanup();
});

test('gallery geometry uses only the public endpoint and offers NASA versus calculated model curves',async()=>{
  const calls=[],result={...fitted,curve:[{phase:-.02,flux:1},{phase:0,flux:.955},{phase:.02,flux:1}]};
  const harness=await visualizerHarness({publicId:'public-job',planetName:'TrES-3 b',resultReady:true},async url=>{calls.push(url);return Response.json({result,nasa:published});});
  let tree=await harness.settle();assert.equal(calls.length,2);
  assert.ok(calls.every(url=>url.startsWith('/api/gallery/public-job/transit-model?')&&!url.includes('planet_name')));
  assert.match(JSON.stringify(tree),/Observation fit/);
  const chart=()=>nodes(tree).find(node=>node.type==='svg'&&node.props['aria-label']?.endsWith('versus orbital phase'));
  assert.match(chart().props['aria-label'],/Saved EXOTIC model/);
  const saved=JSON.stringify(chart());
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='NASA values').props.onClick();tree=await harness.settle();
  assert.match(chart().props['aria-label'],/Illustrative/);assert.notEqual(JSON.stringify(chart()),saved);
  nodes(tree).find(node=>node.type==='button'&&node.props.children==='Calculated values').props.onClick();tree=await harness.settle();
  assert.equal(JSON.stringify(chart()),saved);harness.cleanup();
});

test('gallery geometry never substitutes example parameters for a missing observation fit',async()=>{
  const harness=await visualizerHarness({publicId:'aavso-18518',planetName:'TrES-3 b',resultReady:true},async()=>Response.json({result:null,nasa:null}));
  const tree=await harness.settle();assert.equal(nodes(tree).some(node=>node.type==='svg'),false);
  assert.match(JSON.stringify(tree),/complete geometry is unavailable/);harness.cleanup();
});


test('compatible derived NASA geometry enables the model and identifies the derived ratio',async()=>{
  const nasa={...published,planetName:'TOI-2096 b',parameters:{radiusRatio:measure(.0485,'published'),inclination:measure(89.24,'published'),scaledAxis:{value:22.8757612415,plus:null,minus:null,kind:'derived',derivedFrom:['pl_orbsmax','st_rad']}}};
  const harness=await visualizerHarness({jobId:'job',planetName:'TOI-2096 b',resultReady:false},async()=>Response.json({nasa}));
  const tree=await harness.settle();
  assert.equal(nodes(tree).find(node=>node.type==='button'&&node.props.children==='NASA values').props.disabled,false);
  assert.match(JSON.stringify(tree),/derived from orbital distance and stellar radius/);
  assert.match(JSON.stringify(tree),/Uncertainty not propagated/);
  assert.ok(nodes(tree).some(node=>node.type==='input'&&node.props.value===22.8757612415));
  harness.cleanup();
});

test('a transit longer than the frames is explained and EXOTIC duration is marked as within frames',async()=>{
  // Saved TOI-4600 b fit: 5.8 h of frames against NASA's 7.54 h transit.
  const curve=[{phase:-.0013169211214539012,flux:1},{phase:0,flux:.9942},{phase:.0015906447902592213,flux:1}];
  const result={planetName:'TOI-4600 b',curve,parameters:{radiusRatio:measure(.1005),inclination:measure(89.54),scaledAxis:measure(94.85,'fixed'),period:measure(82.6869,'fixed'),durationHours:{value:3.12,plus:2.352,minus:2.352,kind:'derived'}}};
  const nasa={...published,parameters:{radiusRatio:measure(.0769,'published'),inclination:measure(89.76,'published'),scaledAxis:measure(92.65,'published'),durationHours:{value:7.54,plus:.14,minus:.13,kind:'published'}}};
  const text=node=>Array.isArray(node)?node.map(text).join(''):node&&typeof node==='object'?text(node.props?.children):node===false||node==null?'':String(node);
  const harness=await visualizerHarness({jobId:'job',planetName:'TOI-4600 b',resultReady:true},async()=>Response.json({result,nasa}));
  const tree=await harness.settle(),all=nodes(tree);
  assert.ok(all.some(node=>node.type==='p'&&text(node)==="NASA's transit lasts 7.5 h, longer than your frames (5.8 h), so they cover only part of it."));
  assert.ok(all.some(node=>node.type==='td'&&text(node)==='3.1 ± 2.4 (within frames)'));
  harness.cleanup();
  const covered=await visualizerHarness({jobId:'job',planetName:'TOI-4600 b',resultReady:true},async()=>Response.json({result,nasa:{...nasa,parameters:{...nasa.parameters,durationHours:measure(5,'published')}}}));
  assert.ok(!nodes(await covered.settle()).some(node=>node.type==='p'&&/longer than/.test(text(node))));covered.cleanup();
});
