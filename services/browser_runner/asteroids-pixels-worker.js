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
  python.runPython("import sys; sys.path[:0]=['/asteroids-science','/science']; from app.asteroids.browser_pixels import preview,analyze,finalize");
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
async function analyzeField(progress) {
  if(!scienceReady)scienceReady=bundle(`/browser/python.zip?sha256=${manifest.pythonSha256}`,manifest.pythonSha256,'/science');
  const {packet,prefix}=current;
  const slots=packet.files.map((_,i)=>i);let loaded=0;
  progress('Loading quality masks…');
  await parallel(slots,async slot=>{await loadFile(slot);progress(`Preparing analysis ${++loaded} / ${slots.length}`);});
  await scienceReady;
  python.runPython('import importlib; importlib.invalidate_caches()');
  python.globals.set('_packet',JSON.stringify(packet));
  python.globals.set('_progress',message=>progress(`${message} · on this device`));
  const measured=JSON.parse(python.runPython("analyze(_packet,'/field',_progress)"));
  const checks=[];let checked=0;
  if(measured.tracks)await parallel(packet.rows,async(row,i)=>{
    try{checks[i]=await(await get(`${prefix}/known/${i}`)).json();}
    catch(error){checks[i]={exposure:row.obs_id,reason:error.message};}
    progress(`Checking known objects ${++checked} / ${packet.rows.length}`);
  });
  python.globals.set('_checks',JSON.stringify(checks));
  return JSON.parse(python.runPython('finalize(_checks)'));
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
  return {packet_sha256:packet.sha256,method_sha256:flag.method_sha256,result};
}
self.onmessage = async ({data}) => {
  if(active)return;
  active=true;
  const progress=message=>send({id:data.id,event:'progress',message});
  try {
    if(data.action!=='analyze'){
      progress('Loading image viewer…');
      if(!ready)ready=initialize();await ready;
      current={packet:data.packet,prefix:`/api/asteroids/jobs/${data.jobId}/device/${data.packet.id}`,bytes:0};
      python.FS.mkdirTree('/field');
      if(data.mode==='preview'){
        let loaded=0;
        await parallel(current.packet.rows,async(_,index)=>{
          const slot=current.packet.files.findIndex(f=>f.row===index&&f.kind==='image');
          if(slot<0)throw new Error('Missing source exposure');
          await loadFile(slot);
          python.globals.set('_packet',JSON.stringify(current.packet));python.globals.set('_index',index);
          const frame=JSON.parse(python.runPython("preview(_packet,_index,'/field')"));
          send({id:data.id,event:'frame',frame});progress(`Loading images ${++loaded} / ${current.packet.rows.length}`);
        });
        send({id:data.id,event:'preview-ready'});
        return;
      }
    }else if(!current||current.packet.id!==data.id){throw new Error('Reload the field before checking motion.');}
    send({id:data.id,event:'result',submission:data.mode==='flag'?await analyzeFlag(data.flag,progress):await analyzeField(progress)});
  }catch(error){
    let evidence;
    try{evidence=JSON.parse(python.FS.readFile('/field/result/field-manifest.json',{encoding:'utf8'}));}catch{}
    send({id:data.id,event:'error',message:error.message||'Device analysis failed. Retry this field.',evidence});
  }finally{active=false;}
};
