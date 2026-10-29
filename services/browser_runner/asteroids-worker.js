/* All orbit computation stays in this device worker. No observation uploads. */
let python, ready, sourceHash;
const send = message => self.postMessage(message);
const digest = async bytes => [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(n => n.toString(16).padStart(2, '0')).join('');
async function get(url) {
  const response = await fetch(url, { credentials: 'same-origin', signal: AbortSignal.timeout(90_000) });
  if (!response.ok) throw new Error('Orbit tools could not be loaded. Retry.');
  return response;
}
async function initialize() {
  const manifest = await (await get(globalThis.asteroidsRuntimeManifestURL)).json();
  sourceHash = manifest.asteroidsSourceSha256;
  const base = new URL(manifest.indexURL, self.location.origin).href;
  importScripts(`${base}pyodide.js`);
  python = await self.loadPyodide({ indexURL: base, stdout: () => {}, stderr: () => {} });
  await python.loadPackage(['numpy', 'scipy', 'astropy'], { checkIntegrity: true, messageCallback: () => {} });
  const bytes = new Uint8Array(await (await get(`/browser/asteroids-python.zip?sha256=${manifest.asteroidsPythonSha256}`)).arrayBuffer());
  if (await digest(bytes) !== manifest.asteroidsPythonSha256) throw new Error('Orbit tools failed their checksum. Reload to retry.');
  python.FS.mkdirTree('/asteroids-science');
  python.unpackArchive(bytes, 'zip', { extractDir: '/asteroids-science' });
  if (await digest(python.FS.readFile('/asteroids-science/asteroid_orbits.py')) !== sourceHash) throw new Error('Orbit source version mismatch.');
  python.runPython("import sys; sys.path.insert(0, '/asteroids-science'); from asteroid_orbits import solve_json");
}
self.onmessage = async ({ data }) => {
  try {
    send({ id: data.id, event: 'loading' });
    if (!ready) ready = initialize();
    await ready;
    send({ id: data.id, event: 'computing' });
    python.globals.set('_asteroid_input', JSON.stringify(data.specification));
    const result = JSON.parse(python.runPython('solve_json(_asteroid_input)'));
    python.globals.delete('_asteroid_input');
    send({ id: data.id, event: 'result', result: { ...result, source_sha256: sourceHash, computed_at: new Date().toISOString(), execution: 'browser' } });
  } catch (error) {
    send({ id: data.id, event: 'error', message: error.message || 'Orbit computation failed. Retry.' });
  }
};
