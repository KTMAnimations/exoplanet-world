/* Pixel detection, WCS validation, motion linking and rendering run here. */
let python, ready, active = false;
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
  const manifest = await (await get(globalThis.asteroidsRuntimeManifestURL)).json();
  const base = new URL(manifest.indexURL,self.location.origin).href;
  importScripts(`${base}pyodide.js`);
  python = await self.loadPyodide({indexURL:base,stdout:()=>{},stderr:()=>{}});
  await python.loadPackage(['numpy','scipy','astropy','pillow','requests','ssl'],{checkIntegrity:true,messageCallback:()=>{}});
  // Reuse the existing, hash-pinned compiled Photutils wheel in this bundle.
  await bundle(`/browser/python.zip?sha256=${manifest.pythonSha256}`,manifest.pythonSha256,'/science');
  await bundle(`/browser/asteroids-python.zip?sha256=${manifest.asteroidsPythonSha256}`,manifest.asteroidsPythonSha256,'/asteroids-science');
  python.runPython("import sys; sys.path[:0]=['/asteroids-science','/science']; from app.asteroids.browser_pixels import analyze,finalize");
}
self.onmessage = async ({data}) => {
  if (active) return;
  active = true;
  const progress = message => send({id:data.id,event:'progress',message});
  try {
    progress('Loading analysis tools on this device…');
    if (!ready) ready=initialize(); await ready;
    const packet=data.packet, prefix=`/api/asteroids/jobs/${data.jobId}/device/${packet.id}`;
    const root='/field'; python.FS.mkdirTree(root);
    if (packet.files.reduce((sum,f)=>sum+f.bytes,0)>160*1024*1024) throw new Error('This field exceeds the device download limit.');
    for (let i=0;i<packet.files.length;i++) {
      progress(`Loading image ${i+1} / ${packet.files.length}`);
      const bytes=await source(packet.files[i],`${prefix}/files/${i}`);
      python.FS.writeFile(`${root}/input-${i}.fits.gz`,bytes);
    }
    python.globals.set('_packet',JSON.stringify(packet));
    python.globals.set('_progress',message=>progress(`${message} · on this device`));
    const measured=JSON.parse(python.runPython("analyze(_packet,'/field',_progress)"));
    const checks=[];
    if (measured.tracks) for (let i=0;i<packet.rows.length;i++) {
      progress(`Checking known objects ${i+1} / ${packet.rows.length}`);
      try {checks.push(await (await get(`${prefix}/known/${i}`)).json());}
      catch(error) {checks.push({exposure:packet.rows[i].obs_id,reason:error.message});}
    }
    python.globals.set('_checks',JSON.stringify(checks));
    const submission=JSON.parse(python.runPython('finalize(_checks)'));
    send({id:data.id,event:'result',submission});
  } catch(error) {
    let evidence;
    try { evidence=JSON.parse(python.FS.readFile('/field/result/field-manifest.json',{encoding:'utf8'})); } catch {}
    send({id:data.id,event:'error',message:error.message||'Device analysis failed. Retry this field.',evidence});
  }
  finally {active=false;}
};
