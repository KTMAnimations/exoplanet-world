//dedicated worker owns interpreter and files
let python;
let boot;
let initialized = false;
let fatalMessage;
let sourceReadFailure;
let diskStore;
let diskFailure;
let diskRoot;
let inspectionVersion;
let mountedZip = false;
//python holds browser verified original frames
let browserVerifiedFrames = false;
function forgetBrowserVerifiedFrames() {
  if (!browserVerifiedFrames) return;
  python.runPython("from app.file_integrity import remember_browser_frames\nremember_browser_frames({})");
  browserVerifiedFrames = false;
}
let chain = Promise.resolve();
let preparationInput = null;
let pendingRegistration;
function finishRegistration(message) {
  if (!pendingRegistration) return false;
  const { jobId, sha256, timer } = pendingRegistration;
  pendingRegistration = undefined;
  clearTimeout(timer);
  const idle = message?.command === "warm-registration" && jobId === message.jobId && sha256 === message.sha256;
  try { return python.runPython(idle ? "_finish_frame(True)" : "_finish_frame(False)"); }
  catch { return false; }
}
let preparationOnly = false;
let candidateOnly = false;
let fitReady = false;
let needsPlotting = false;
const send = value => globalThis.postMessage(value);
const sourceError = error => `The browser could not read the saved observation file (${error.name}: ${error.message}). Restore the observation to retry, or reconnect the original file below. Your saved review choices are preserved.`;

async function download(url, timeout = 60_000, progress, cache = "no-cache") {
  for (let attempt = 0; ; attempt++) {
    const controller = new AbortController();
    let timer;
    const received = () => {
      clearTimeout(timer);
      timer = setTimeout(() => controller.abort(new Error("The scientific file download timed out waiting for data. Retry opening this observation.")), timeout);
    };
    received();
    try {
      const response = await fetch(url, { cache, signal: controller.signal });
      received();
      if (!response.ok) {
        await response.body?.cancel();
        const error = new Error(response.status === 404 ? "Scientific files unavailable. Reload this page."
          : `Science download returned HTTP ${response.status}. Retry loading the observation.`);
        error.retryable = response.status === 429 || response.status >= 500;
        throw error;
      }
      if (!response.body?.getReader) return new Uint8Array(await response.arrayBuffer());
      const reader = response.body.getReader(), chunks = [];
      let loaded = 0;
      progress?.(0);
      try {
        for (;;) {
          const {done, value} = await reader.read();
          if (done) break;
          if (!value.byteLength) continue;
          received(); chunks.push(value); loaded += value.byteLength; progress?.(loaded);
        }
      } finally { reader.releaseLock(); }
      const data = new Uint8Array(loaded);
      let offset = 0;
      for (const chunk of chunks) { data.set(chunk, offset); offset += chunk.byteLength; }
      return data;
    } catch (error) {
      if (attempt >= 1 || error.retryable === false) throw controller.signal.reason ?? error;
      await new Promise(resolve => setTimeout(resolve, 500));
    } finally { clearTimeout(timer); }
  }
}

function protectSourceReads() {
  const fs = python.FS;
  const operations = fs.filesystems.WORKERFS.stream_ops;
  const read = operations.read;
  const windows = new WeakMap();
  operations.read = function (stream, buffer, offset, length, position) {
    try {
      //combine sequential reads of fits headers
      const file = stream.node.contents;
      if (length !== 4096 || !(file instanceof Blob) || file.size !== stream.node.size
          || !Number.isSafeInteger(position) || position < 0 || position >= file.size) {
        return read.apply(this, arguments);
      }
      const needed = Math.min(length, file.size - position);
      let block = windows.get(stream);
      if (!block || block.file !== file || position < block.start || position + needed > block.start + block.bytes.length) {
        //extension headers are usually shorter
        const size = Math.min(position === 0 ? 32768 : 12288, file.size - position);
        if (size === needed) return read.apply(this, arguments);
        //speculative reads can fail independently
        try {
          const bytes = new Uint8Array(size);
          if (read.call(this, stream, bytes, 0, size, position) === size) {
            block = { file, start: position, bytes };
            windows.set(stream, block);
          } else block = null;
        } catch { block = null; }
        if (!block) return read.apply(this, arguments);
      }
      const start = position - block.start;
      buffer.set(block.bytes.subarray(start, start + needed), offset);
      return needed;
    } catch (error) {
      if (!(error instanceof DOMException)) throw error;
      //avoid domexception poisoning the interpreter
      sourceReadFailure = sourceError(error);
      throw new fs.ErrnoError(29); //eio from pinned emscripten errno table
    }
  };
}

async function loadAnalysisBundle(manifest, cache, key, onBytes) {
  const saved = await cache?.match(key).catch(() => null);
  const checksum = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)), value => value.toString(16).padStart(2, "0")).join("");
  let data = saved ? await saved.arrayBuffer().then(bytes => new Uint8Array(bytes)).catch(() => null) : null;
  if (!data || await checksum(data) !== manifest.pythonSha256) {
    await cache?.delete(key).catch(() => {});
    //content length may count compressed bytes
    const total = manifest.pythonBytes;
    data = await download(key, 60_000, Number.isSafeInteger(total) && total > 0 ? onBytes : undefined);
    if (await checksum(data) !== manifest.pythonSha256) throw new Error("The browser science download failed its integrity check. Reload and try again.");
    await cache?.put(key, new Response(data)).catch(() => {});
  }
  return data;
}

async function initialize(origin, framePreparationOnly = false, colorFrames = false) {
  const totalSteps = framePreparationOnly ? 6 : 8;
  const step = (completed, detail) => send({event:"progress",message:`Preparing Local · ${completed} of ${totalSteps} steps · ${detail}`});
  step(0, "Reading runtime settings");
  const manifestURL = globalThis.browserRuntimeManifestURL ?? "/browser/runtime.json";
  //keep pinned manifest pairs for older tabs
  const cache = await globalThis.caches?.open("exoplanet-science-v2").catch(() => null);
  const pinnedManifest = /\/runtime-[a-f0-9]{16}\.json$/.test(manifestURL);
  let manifestBytes = pinnedManifest ? await cache?.match(manifestURL).then(response => response?.arrayBuffer()).catch(() => null) : null;
  if (!manifestBytes) {
    manifestBytes = await download(manifestURL, 20_000);
    if (pinnedManifest) await cache?.put(manifestURL, new Response(manifestBytes)).catch(() => {});
  }
  const manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
  inspectionVersion = manifestURL + ":" + manifest.pythonSha256;
  const key = `/browser/python.zip?sha256=${manifest.pythonSha256}`;
  let showBundleProgress = false, lastBytes = null, lastActivity = 0;
  const reportBytes = loaded => {
    lastBytes = loaded;
    if (showBundleProgress) send({event:"progress",message:`Downloading analysis files · ${loaded} of ${manifest.pythonBytes} bytes`});
    else if (loaded > 0 && Date.now() - lastActivity > 5000) {
      lastActivity = Date.now();
      send({event:"startup-activity"});
    }
  };
  const bundle = loadAnalysisBundle(manifest, cache, key, reportBytes);
  void bundle.catch(() => {}); //startup and transfer finish independently
  step(1, "Loading Python");
  const base = new URL(manifest.indexURL, origin).href;
  globalThis.importScripts(`${base}pyodide.js`);
  python = await globalThis.loadPyodide({ indexURL: base,
    stdout: text => send({ event: "progress", log: text }),
    stderr: text => send({ event: "progress", log: text }),
  });
  protectSourceReads();
  step(2, "Loading scientific libraries");
  //monochrome calibration skips plotting libraries
  needsPlotting = !framePreparationOnly && manifest.packages.includes("bokeh");
  const packages = candidateOnly ? ["numpy", "scipy"] : framePreparationOnly && !colorFrames
    ? [...manifest.packages.filter(name => !['pandas', 'matplotlib', 'pillow', 'scikit-image', 'bokeh'].includes(name)), 'python-dateutil']
    : manifest.packages.filter(name => name !== "bokeh");
  const packageProgress = () => send({event:"progress",message:`Loading scientific libraries · ${packages.filter(name => Object.hasOwn(python.loadedPackages ?? {}, name)).length} of ${packages.length} packages`});
  packageProgress();
  await python.loadPackage(packages, {
    messageCallback: packageProgress, checkIntegrity: true,
  });
  step(3, "Opening analysis files");
  showBundleProgress = true;
  if (lastBytes !== null) reportBytes(lastBytes);
  const data = await bundle;
  step(4, "Unpacking analysis files");
  if (cache) {
    //keep four manifest pairs for open observations
    const current = new Set([new URL(key, origin).href, new URL(manifestURL, origin).href]);
    const previous = (await cache.keys().catch(() => [])).filter(request => !current.has(request.url));
    for (const request of previous.slice(0, -6)) await cache.delete(request).catch(() => {});
  }
  python.FS.mkdirTree("/science");
  if (candidateOnly) {
    globalThis.CandidateFitWorkers.initialize(python, data);
    initialized = true;
    return manifest.pythonSha256;
  }
  python.unpackArchive(data, "zip", { extractDir: "/science" });
  step(5, "Loading frame analysis");
  python.globals.set("_origin", origin);
  python.globals.set("_runtime_digest", manifest.pythonSha256);
  python.globals.set("_preparation_only", framePreparationOnly);
  python.globals.set("_startup_progress", (completed, detail) => step(5 + completed, detail));
  python.globals.set("_emit", message => send({ event: "progress", ...JSON.parse(message) }));
  python.runPython(`
import sys, json
sys.path.insert(0, '/science')
from browser_support import initialize
initialize(_origin, frame_preparation_only=bool(_preparation_only), defer_fit=True, progress=_startup_progress)
import engine
engine.emit_callback = _emit
engine.runtime_sha256 = _runtime_digest
`);
  //unsupported simd keeps scipy selector
  if (!framePreparationOnly) await globalThis.AlignmentMedianKernel?.installAlignmentMedian(python);
  initialized = true;
  step(totalSteps, "Ready");
  send({ event: "ready", manifest });
}

async function mountFileSource(message, root) {
    if (!(message.file instanceof Blob) || !message.file.size) {
      sourceReadFailure = "The saved observation file is unavailable. Reconnect the original file below; your saved review choices are preserved.";
      throw new Error(sourceReadFailure);
    }
    try { await message.file.slice(0, 1).arrayBuffer(); }
    catch (error) { sourceReadFailure = sourceError(error); throw new Error(sourceReadFailure); }
    const source = `${root}/source`;
    python.FS.mkdirTree(source);
    try { python.FS.unmount(source); } catch { /*ignore error on first mount*/ }
    python.FS.mount(python.FS.filesystems.WORKERFS, { blobs: [{ name: message.report ? "input.txt" : "input.zip", data: message.file }] }, source);
    if (message.expectedSha256) {
      if (!/^[a-f0-9]{64}$/.test(message.expectedSha256)) throw new Error("Invalid saved observation checksum");
      send({ event: 'progress', message: 'Verifying original input…' });
      python.globals.set("_source_path", `${source}/${message.report ? "input.txt" : "input.zip"}`);
      const checksum = python.runPython(`
import hashlib
from browser_storage import open_source
with open_source(_source_path) as _source_stream:
    _source_checksum = hashlib.file_digest(_source_stream, 'sha256').hexdigest()
_source_checksum
`);
      if (checksum !== message.expectedSha256) throw new Error("This file does not match the original observation. Choose the original ZIP or report; the saved observation has not been replaced.");
    }
}

async function loadDiskRuntime() {
  const wasm = globalThis.browserDiskWasmURL;
  //retry module load after release restarts
  for (let attempt = 0; ; attempt++) {
    let timer;
    const address = attempt ? `${globalThis.browserDiskRuntimeURL}${globalThis.browserDiskRuntimeURL.includes('?') ? '&' : '?'}retry=${attempt}` : globalThis.browserDiskRuntimeURL;
    const diskModule = Promise.race([import(address), new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error('Local storage download timed out. Retry opening this observation.')), 60_000);
    })]).finally(() => clearTimeout(timer));
    try {
      const [storage, bytes] = await Promise.all([diskModule, download(wasm, 60_000, undefined, attempt ? 'reload' : 'force-cache')]);
      return { mountDisk: storage.mountDisk, sqlite: await storage.prepareSqlite(wasm, bytes) };
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
      if (attempt >= DISK_RUNTIME_WAITS.length) throw new Error('Could not load local disk storage. Check your connection and retry.');
      await new Promise(resolve => setTimeout(resolve, DISK_RUNTIME_WAITS[attempt] * 1000));
    }
  }
}
const DISK_RUNTIME_WAITS = [2, 5, 10, 20];

async function execute(message) {
  const { id, command, jobId } = message;
  if (!/^[a-f0-9-]{36}$/.test(jobId)) throw new Error("Invalid browser observation");
  const registered = finishRegistration(message);
  if (command === "warm-registration") return send({id, result:registered});
  if (command === "fit-candidates") {
    if (message.origin !== location.origin || (boot && !candidateOnly)) throw new Error("Expected an isolated fitting worker.");
    candidateOnly = true;
    boot ??= initialize(message.origin, true);
    if (await boot !== message.digest) throw new Error("Fit helper uses a different science bundle.");
    const result = globalThis.CandidateFitWorkers.fit(python, message);
    return globalThis.postMessage({ id, result }, [result.buffer]);
  }
  if (candidateOnly) throw new Error("This interpreter only fits candidates.");
  if (!boot) {
    preparationOnly = message.command === 'preparation-setup';
    boot = initialize(message.origin, preparationOnly, message.review?.frames?.some(frame => frame.bayer_pattern));
  }
  if (preparationOnly && !['preparation-setup', 'preparation-measure'].includes(command)) throw new Error('This interpreter only prepares frames.');
  //compile sqlite alongside python
  const opensDisk = (command === 'mount' || command === 'warm-archive-frame') && message.storageKey;
  const disk = opensDisk && !diskRoot ? loadDiskRuntime() : undefined;
  const [, storage] = await Promise.all([boot, disk]);
  //load interpreter while originals download
  if (command === 'warmup') return send({id, result:true});
  const root = `/observations/${jobId}`;
  python.FS.mkdirTree(root);
  if (command === 'preparation-setup') {
    if (diskStore) throw new Error('Parallel checks require an isolated interpreter.');
    const fs = python.FS;
    const dataset = `${root}/dataset`;
    const inputs = `${dataset}/.browser-preparation-inputs/calibrations`;
    fs.mkdirTree(inputs);
    const files = message.calibrations;
    if (!Array.isArray(files) || files.some(file => !(file.data instanceof Blob))) throw new Error('Calibration inputs unavailable.');
    fs.mount(fs.filesystems.WORKERFS, { blobs: files.map((file, index) => ({name: String(index), data: file.data})) }, inputs);
    for (const [index, file] of files.entries()) {
      const path = preparationSourcePath(dataset, file.path);
      fs.mkdirTree(path.slice(0, path.lastIndexOf('/')));
      fs.symlink(`${inputs}/${index}`, path);
    }
    fs.writeFile(`${root}/observation-review.json`, JSON.stringify(message.review));
  }
  if (command === 'preparation-measure') {
    const fs = python.FS;
    const dataset = `${root}/dataset`;
    const inputs = `${dataset}/.browser-preparation-inputs/frame`;
    if (!(message.source instanceof Blob)) throw new Error('Original frame unavailable.');
    if (preparationInput) {
      fs.unlink(preparationInput);
      fs.unmount(inputs);
    }
    fs.mkdirTree(inputs);
    fs.mount(fs.filesystems.WORKERFS, { blobs: [{name:'current', data:message.source}] }, inputs);
    preparationInput = preparationSourcePath(dataset, message.path);
    fs.mkdirTree(preparationInput.slice(0, preparationInput.lastIndexOf('/')));
    fs.symlink(`${inputs}/current`, preparationInput);
  }
  if (command === 'preparation-commit') {
    //validate identity before writing disposable pixels
    const {files, ...request} = message;
    python.globals.set('_request_json', JSON.stringify({...request, command:'preparation-validate'}));
    python.runPython('engine.dispatch(json.loads(_request_json))');
    if (!Array.isArray(files) || files.length !== request.artifacts.length) throw new Error('Prepared image files are incomplete.');
    for (const file of files) {
      if (!request.artifacts.includes(file.path) || !(file.data instanceof Uint8Array)) throw new Error('Invalid prepared image file.');
      const path = `${root}/${file.path}`;
      python.FS.mkdirTree(path.slice(0, path.lastIndexOf('/')));
      python.FS.writeFile(`${path}.incoming`, file.data);
      python.FS.rename(`${path}.incoming`, path);
    }
  }
  if (opensDisk && diskRoot !== root) {
    if (diskRoot) throw new Error('Reopen the worker before opening another local filesystem.');
    send({ event: 'progress', message: 'Opening local disk storage…' });
    diskStore = await storage.mountDisk(python, root, message.storageKey, globalThis.browserDiskWasmURL, error => {
      //first failure is the real cause
      if (diskFailure) return;
      const reason = String(error?.message || '');
      diskFailure = /SQLITE_FULL|disk is full|QuotaExceeded|quota/i.test(reason)
        ? 'This computer or browser is out of storage space. Free disk space or remove finished observations from this browser, then reopen this observation; it resumes from its last saved state.'
        : `Local disk storage failed. Free space or reopen this observation to recover its last saved state. ${reason}`;
    }, storage.sqlite);
    diskRoot = root;
    python.runPython('engine.disk_backed = True');
  }
  if (command === "warm-archive-frame") {
    if (!diskStore || !(message.source instanceof Blob)) throw new Error("Original frame unavailable.");
    const fs = python.FS, input = "/tmp/archive-frame";
    fs.mkdirTree(input);
    fs.mount(fs.filesystems.WORKERFS, {blobs:[{name:"original",data:message.source}]}, input);
    try {
      python.globals.set("_archive_frame", JSON.stringify([root, message.path, message.sha256, message.playback !== false, message.alignment === true]));
      const prepared = python.runPython(`
from pathlib import Path
from app.browser_frame_preparation import warm_archive_frame
from app.alignment_sources import finish_frame as _finish_frame
from app.file_integrity import add_browser_frames, browser_verified
_warm_root, _warm_path, _warm_sha, _warm_playback, _warm_alignment = json.loads(_archive_frame)
_warm_source = Path('/tmp/archive-frame/original')
add_browser_frames({str(_warm_source): [_warm_source.stat().st_size, _warm_sha]})
try:
    _warm_result = warm_archive_frame(Path(_warm_root), _runtime_digest, _warm_path, _warm_sha, _warm_source, playback=_warm_playback, alignment=_warm_alignment)
finally:
    browser_verified.pop(str(_warm_source.resolve()), None)
_warm_result
`);
      diskStore.checkpoint();
      return send({id, result:prepared});
    } finally {
      if (message.alignment === true) {
        //release unused frame after idle window
        pendingRegistration = {jobId, sha256:message.sha256, timer:setTimeout(() => finishRegistration(), 500)};
      }
      fs.unmount(input);
    }
  }
  if (command === "mount") {
    mountedZip = false;
    //name each slow step for users
    send({ event: "progress", message: "Opening this observation's saved files" });
    if (message.resultsOnly) {
      forgetBrowserVerifiedFrames();
      //released originals keep outputs and settings
      if (!diskStore) throw new Error('Saved browser results need local disk storage. Reload this observation.');
    } else if (message.directory) {
      //build prepends archive providers module
      const archives = globalThis.ArchiveProviders;
      const provider = archives?.directoryProvider(message.directory.kind);
      if (!diskStore || !provider || message.directory.version !== 1
        || !Array.isArray(message.directoryFiles) || !message.directoryFiles.length
        || message.directoryFiles.length !== message.directory.files?.length || message.directoryFiles.length > 10000) {
        throw new Error('Invalid disk-backed original sequence');
      }
      const fs = python.FS;
      //read only mounts of original blobs
      const folders = new Map();
      message.directory.files.forEach((frame, index) => {
        if (typeof frame.path !== 'string' || !archives.archiveFramePath(provider, frame.path)
          || !(message.directoryFiles[index] instanceof Blob) || message.directoryFiles[index].size !== frame.bytes) {
          throw new Error('An original frame is unavailable. Download the observation again.');
        }
        const folder = archives.archiveFrameFolder(frame.path);
        if (!folders.has(folder)) folders.set(folder, []);
        folders.get(folder).push({ name: archives.archiveFrameName(frame.path), data: message.directoryFiles[index] });
      });
      for (const folder of Object.values(archives.ROLE_FOLDERS)) {
        try { fs.unmount(`${root}/dataset/${folder}`); } catch { /*ignore error when not mounted*/ }
      }
      for (const [folder, blobs] of folders) {
        fs.mkdirTree(`${root}/dataset/${folder}`);
        fs.mount(fs.filesystems.WORKERFS, { blobs }, `${root}/dataset/${folder}`);
      }
      fs.writeFile(`${root}/${provider}-source.json`, message.directory.manifest_json);
      fs.writeFile(`${root}/dataset/${provider}-provenance.json`, message.directory.provenance_json);
    } else {
      forgetBrowserVerifiedFrames();
      await mountFileSource(message, root);
      mountedZip = !message.report;
    }
    const diskMarker = `${root}/.browser-disk-workspace-v1`;
    if (message.snapshot && (!diskStore || !python.FS.analyzePath(diskMarker).exists)) {
      //only load snapshots from this app
      send({ event: "progress", message: "Restoring the saved review" });
      python.unpackArchive(new Uint8Array(await message.snapshot.arrayBuffer()), "zip", { extractDir: root });
    }
    if (message.directory) {
      send({ event: "progress", message: `Checking ${message.directory.files.length.toLocaleString()} original frames` });
      python.globals.set('_directory_root', root);
      python.globals.set('_directory_provider', globalThis.ArchiveProviders.directoryProvider(message.directory.kind));
      //skip rehashing frames verified while saving
      const hashes = Array.isArray(message.directoryHashes) ? message.directoryHashes : [];
      const verified = {};
      message.directory.files.forEach((frame, index) => {
        if (typeof frame.sha256 === 'string' && hashes[index] === frame.sha256) verified[`${root}/dataset/${frame.path}`] = [frame.bytes, frame.sha256];
      });
      python.globals.set('_verified_frames', JSON.stringify(verified));
      browserVerifiedFrames = true;
      const checksum = python.runPython("import json\nfrom app.file_integrity import remember_browser_frames\nremember_browser_frames(json.loads(_verified_frames))\nfrom app.browser_lco_inputs import directory_source\ndirectory_source(__import__('pathlib').Path(_directory_root), check_files=False, provider=_directory_provider)['source_sha256']");
      if (checksum !== message.directory.source_sha256 || message.expectedSha256 && checksum !== message.expectedSha256) {
        throw new Error('The original sequence does not match this observation. Download it again; your saved review choices are preserved.');
      }
    }
    if (diskStore) python.FS.writeFile(diskMarker, '1\n');
    diskStore?.checkpoint();
    if (diskStore && mountedZip && message.expectedSha256 && diskStore.hasInspection(inspectionVersion + ":" + message.expectedSha256))
      return send({ id, result: { inspected: true } });
    return send({ id, result: true });
  }
  if (command === "file") {
    const path = message.path;
    if (typeof path !== "string" || path.startsWith("/") || path.split("/").some(part => ["", ".", ".."].includes(part))) throw new Error("Invalid result path");
    const data = python.FS.readFile(`${root}/${path}`);
    return globalThis.postMessage({ id, result: data }, [data.buffer]);
  }
  //load exotic prerequisites before pressing start
  if ((command === "reduce" || command === "prepare-reduce") && !fitReady) {
    const announce = command === "reduce";
    if (needsPlotting) {
      if (announce) send({ event: "progress", message: "Loading EXOTIC plotting tools" });
      await python.loadPackage(["bokeh"], { checkIntegrity: true });
      needsPlotting = false;
    }
    if (announce) send({ event: "progress", message: "Loading EXOTIC photometry and spectral library" });
    python.runPython("from browser_support import install_reduction_adapters, install_phoenix_transport\ninstall_reduction_adapters()\ninstall_phoenix_transport()");
    fitReady = true;
  }
  if (command === "prepare-reduce") return send({ id, result: true });
  const request = {...message};
  delete request.fitCores;
  if (command === 'solve-copy-match') {
    if (diskStore || !(message.image instanceof Uint8Array)) throw new Error('Expected an isolated reference image.');
    python.FS.writeFile(`${root}/reference.fits`, message.image);
    delete request.image;
  }
  if (command.startsWith('preparation-')) for (const key of ['source','files','calibrations','review']) delete request[key];
  python.globals.set("_request_json", JSON.stringify(request));
  const dispatch = "json.dumps(engine.dispatch(json.loads(_request_json)), allow_nan=False)";
  const result = JSON.parse(command === "reduce" && globalThis.CandidateFitWorkers
    ? await globalThis.CandidateFitWorkers.dispatch(python, message, dispatch) : python.runPython(dispatch));
  if (diskFailure) throw new Error(diskFailure);
  if (sourceReadFailure) throw new Error(sourceReadFailure);
  if (command === 'inspect' && diskStore && mountedZip && /^[a-f0-9]{64}$/.test(result.sourceSha256)) {
    diskStore.rememberInspection(inspectionVersion + ":" + result.sourceSha256);
  }
  if (command === 'preparation-source') {
    const data = python.FS.readFile(`${root}/${result}`);
    return globalThis.postMessage({id, result:data}, [data.buffer]);
  }
  if (command === 'preparation-measure') {
    const files = result.artifacts.map(path => ({path, data:python.FS.readFile(`${root}/${path}`)}));
    //side worker keeps calibration inputs only
    python.globals.set('_preparation_root', root);
    python.runPython("__import__('shutil').rmtree(__import__('pathlib').Path(_preparation_root) / 'preview-calibration', ignore_errors=True)\n__import__('shutil').rmtree(__import__('pathlib').Path(_preparation_root) / 'previews', ignore_errors=True)");
    return globalThis.postMessage({id, result:{...result,files}}, files.map(file => file.data.buffer));
  }
  if (command === "solve-export" || command === "solve-copy") {
    const image = python.FS.readFile(result.path);
    python.FS.unlink(result.path);
    diskStore?.checkpoint();
    return globalThis.postMessage({ id, result: command === "solve-copy" ? { image, header: result.header } : { image, hints: result.hints } }, [image.buffer]);
  }
  if (["snapshot", "bundle"].includes(command)) {
    const data = python.FS.readFile(result);
    python.FS.unlink(result);
    diskStore?.checkpoint();
    return globalThis.postMessage({ id, result: data }, [data.buffer]);
  }
  diskStore?.checkpoint();
  send({ id, result });
}

globalThis.onmessage = event => {
  const message = event.data;
  chain = chain.then(() => {
    if (fatalMessage) return send({ id: message.id, error: fatalMessage, fatal: true });
    sourceReadFailure = null;
    return execute(message);
  }).catch(error => {
    const description = diskFailure || sourceReadFailure || error?.message || String(error);
    const fatal = !initialized || error?.pyodide_fatal_error === true || error instanceof WebAssembly.RuntimeError
      || Boolean(diskFailure || diskStore?.failed) || /Pyodide already .*can no longer be used/.test(description);
    if (fatal) fatalMessage = description;
    send({ id: message.id, error: description, fatal, sourceUnavailable: Boolean(sourceReadFailure) });
  });
};

function preparationSourcePath(dataset, path) {
  if (typeof path !== 'string' || path.startsWith('/') || path.split('/').some(part => ['', '.', '..', '.browser-preparation-inputs'].includes(part))) {
    throw new Error('Invalid preparation input path.');
  }
  return `${dataset}/${path}`;
}
