/* Pixel detection, WCS validation, motion linking and rendering run here. */
let python, ready, manifest, current, scienceReady, active = false;
const send = value => self.postMessage(value);
const digest = async bytes => [...new Uint8Array(await crypto.subtle.digest('SHA-256',bytes))].map(n=>n.toString(16).padStart(2,'0')).join('');
async function get(url) {
  const response = await fetch(url,{credentials:'same-origin',signal:AbortSignal.timeout(120_000)});
  if (!response.ok) throw new Error(`Image or science download failed (${response.status}). Retry this field.`);
  return response;
}
async function bundle(url,sha,directory) {
  const cache = await caches.open('exoplanet-science-v2').catch(()=>null);
  const saved = await cache?.match(url).catch(()=>null);
  let bytes = saved ? new Uint8Array(await saved.arrayBuffer()) : null;
  if (!bytes || await digest(bytes)!==sha) {
    bytes = new Uint8Array(await (await get(url)).arrayBuffer());
    if (await digest(bytes)!==sha) throw new Error('Scientific source checksum mismatch. Reload.');
    await cache?.put(url,new Response(bytes)).catch(()=>{});
  }
  python.FS.mkdirTree(directory); python.unpackArchive(bytes,'zip',{extractDir:directory});
}
async function source(file,url) {
  // These are public DECam archive bytes, never uploaded/private observations.
  // Hash keys allow a stopped field to resume without downloading its FITS again.
  const cache=await caches.open('exoplanet-asteroid-fields-v1').catch(()=>null);
  const key=`/browser/asteroid-source/${file.stored_sha256}.fits.gz`;
  const saved=await cache?.match(key).catch(()=>null);
  let bytes=saved?new Uint8Array(await saved.arrayBuffer()):null;
  if (!bytes || bytes.length!==file.bytes || await digest(bytes)!==file.stored_sha256) {
    bytes=new Uint8Array(await (await get(url)).arrayBuffer());
    if (bytes.length!==file.bytes || await digest(bytes)!==file.stored_sha256) throw new Error('Source image checksum mismatch. Retry.');
    await cache?.put(key,new Response(bytes,{headers:{'Content-Length':String(bytes.length)}})).catch(()=>{});
  }
  if(cache){
    const keys=await cache.keys();let total=0;
    for(let i=keys.length-1;i>=0;i--){
      const item=await cache.match(keys[i]);total+=Number(item?.headers.get('Content-Length')||0);
      if(keys.length-1-i>=32 || total>160*1024*1024) await cache.delete(keys[i]);
    }
  }
  return bytes;
}
async function initialize() {
  manifest = await (await get(globalThis.asteroidsRuntimeManifestURL)).json();
  const base = new URL(manifest.indexURL,self.location.origin).href;
  importScripts(`${base}pyodide.js`);
  python = await self.loadPyodide({indexURL:base,stdout:()=>{},stderr:()=>{}});
  await python.loadPackage(['numpy','scipy','astropy','pillow','requests','ssl'],{checkIntegrity:true,messageCallback:()=>{}});
  await bundle(`/browser/asteroids-python.zip?sha256=${manifest.asteroidsPythonSha256}`,manifest.asteroidsPythonSha256,'/asteroids-science');
  python.runPython("import sys; sys.path[:0]=['/asteroids-science','/science']; from app.asteroids.browser_pixels import preview,analyze,finalize,preliminary");
}
async function parallel(items, visit) {
  let next=0;
  await Promise.all(Array.from({length:Math.min(2,items.length)},async()=>{
    while(next<items.length){const index=next++;await visit(items[index],index);}
  }));
}
async function loadFile(slot) {
  const {packet,prefix}=current,root='/field';
  const path=`${root}/input-${slot}.fits.gz`;
  if(python.FS.analyzePath(path).exists)return;
  if(packet.lazy_sources)packet.files[slot]=await(await get(`${prefix}/sources/${slot}`)).json();
  const file=packet.files[slot];
  current.bytes+=file.bytes;
  if(!Number.isFinite(current.bytes)||current.bytes>160*1024*1024)throw new Error('This field exceeds the device download limit.');
  const bytes=await source(file,`${prefix}/files/${slot}`);
  python.FS.writeFile(path,bytes);
}
// Python exceptions are outcomes of this field's pixels; network/storage errors are retried.
class FieldError extends Error { constructor(message,kind){super(message);this.kind=kind;} }
function science(code) {
  try { return python.runPython(code); }
  catch (error) {
    const text=String(error?.message||error),line=text.trim().split('\n').pop()||text;
    const message=line.replace(/^[\w.]*ArchiveError: /,'').slice(0,500);
    if(/Scientific source version/.test(message))throw new FieldError(message,'version');
    if(/MemoryError|RangeError|out of memory/i.test(text))throw new FieldError('This browser ran out of memory for the field','transient');
    const unreadable=/^OSError: .*FITS/m.test(text);
    throw new FieldError(message.replace(/^OSError: /,''),unreadable||/ArchiveError/.test(text)&&!/checksum/i.test(message)?'field':'transient');
  }
}
async function analyzeField(progress, preliminaryOnly = false, timing = {}) {
  if(!scienceReady)scienceReady=bundle(`/browser/python.zip?sha256=${manifest.pythonSha256}`,manifest.pythonSha256,'/science');
  const {packet,prefix}=current;
  const slots=packet.files.map((_,i)=>i);let loaded=0,began=performance.now();
  progress('Loading quality masks…');
  await parallel(slots,async slot=>{await loadFile(slot);progress(`Preparing analysis ${++loaded} / ${slots.length}`);});
  await scienceReady;
  timing.download_seconds=(performance.now()-began)/1000;began=performance.now();
  python.runPython('import importlib, shutil; importlib.invalidate_caches(); shutil.rmtree("/field/result", ignore_errors=True)');
  python.globals.set('_packet',JSON.stringify(packet));
  python.globals.set('_progress',message=>progress(`${message} · on this device`));
  const measured=JSON.parse(science("analyze(_packet,'/field',_progress)"));
  timing.analysis_seconds=(performance.now()-began)/1000;
  if(preliminaryOnly)return JSON.parse(python.runPython('preliminary()'));
  const checks=[];let checked=0;began=performance.now();
  if(measured.tracks)await parallel(packet.rows,async(row,i)=>{
    try{checks[i]=await(await get(`${prefix}/known/${i}`)).json();}
    catch(error){checks[i]={exposure:row.obs_id,reason:error.message};}
    progress(`Checking known objects ${++checked} / ${packet.rows.length}`);
  });
  if(measured.tracks)timing.catalog_seconds=(performance.now()-began)/1000;
  python.globals.set('_checks',JSON.stringify(checks));
  return JSON.parse(science('finalize(_checks)'));
}
async function analyzeFlag(flag,progress) {
  if(!scienceReady)scienceReady=bundle(`/browser/python.zip?sha256=${manifest.pythonSha256}`,manifest.pythonSha256,'/science');
  const {packet,prefix}=current;let loaded=0;
  await parallel(packet.files.map((_,i)=>i),async slot=>{await loadFile(slot);progress(`Loading analysis inputs ${++loaded} / ${packet.files.length}`);});
  await scienceReady;
  python.runPython('import importlib; importlib.invalidate_caches(); from app.asteroids.manual_pixels import analyze as analyze_flag');
  python.globals.set('_packet',JSON.stringify(packet));python.globals.set('_flag',JSON.stringify(flag));
  python.globals.set('_progress',message=>progress(message));
  const result=JSON.parse(python.runPython("__import__('json').dumps(analyze_flag(_packet,_flag,'/field',_progress),allow_nan=False)"));
  if(result.track){
    progress('Checking known objects…');
    await parallel(packet.rows,async(_,i)=>{try{await get(`${prefix}/known/${i}`);}catch{/* Server marks incomplete checks; never converts them to unmatched. */}});
  }
  return {packet_sha256:packet.sha256,method_sha256:flag.method_sha256,analysis_revision:flag.analysis_revision||0,result};
}
self.onmessage = async ({data}) => {
  if(active)return;
  active=true;
  const progress=message=>send({id:data.id,event:'progress',message});
  try {
    // Automatic search analyzes a whole leased field; manual flags remain human-seeded.
    const automatic=data.mode==='auto' && data.packet?.target.kind==='survey' && /^\/api\/asteroids\/auto\/browser-[a-f0-9]{16}\/fields\/[a-f0-9]{20}$/.test(data.prefix??'');
    if(data.mode!=='flag' && data.mode!=='preliminary' && !automatic && !(data.mode==='followup' && data.packet?.target.kind==='followup'))throw new Error('Mark an object before requesting analysis.');
    progress('Loading analysis tools…');
    const started=performance.now(),timing={};
    if(!ready)ready=initialize();
    // Failing to start the runtime says nothing about the field.
    try{await ready;}catch(error){ready=null;throw new FieldError(String(error?.message||error).slice(0,500),'runtime');}
    timing.startup_seconds=(performance.now()-started)/1000;
    current={packet:data.packet,prefix:automatic?data.prefix:`/api/asteroids/jobs/${data.jobId}/device/${data.packet.id}`,bytes:0};
    python.FS.mkdirTree('/field');
    // A field interrupted during download must never lend its inputs to the next one.
    if(automatic)for(const name of python.FS.readdir('/field'))if(name.startsWith('input-'))python.FS.unlink(`/field/${name}`);
    const submission=data.mode==='flag'?await analyzeFlag(data.flag,progress):await analyzeField(progress,data.mode==='preliminary',timing);
    send({id:data.id,event:'result',submission,...(automatic?{timing}:{})});
  }catch(error){
    let evidence;
    try{evidence=JSON.parse(python.FS.readFile('/field/result/field-manifest.json',{encoding:'utf8'}));}catch{}
    send({id:data.id,event:'error',message:error.message||'Device analysis failed. Retry this field.',kind:error.kind||'transient',evidence});
  }finally{
    // Inputs are deleted by the adapter; rendered results are not kept between fields.
    try{if(data.mode==='auto')python.runPython('import shutil; shutil.rmtree("/field/result", ignore_errors=True)');}catch{}
    active=false;
  }
};
