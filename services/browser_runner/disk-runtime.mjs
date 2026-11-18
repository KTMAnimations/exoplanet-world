import sqlite3InitModule from '@sqlite.org/sqlite-wasm';
import { DiskStore } from './disk-store.mjs';
import { createDiskFilesystem } from './disk-filesystem.mjs';

export async function prepareSqlite(wasmURL) {
  const response = await fetch(wasmURL, { cache: 'force-cache', signal: AbortSignal.timeout(60_000) });
  if (!response.ok) throw new Error(response.status === 404 ? 'Scientific files unavailable. Reload this page.' : 'Could not download local disk storage. Retry opening this observation.');
  const bytes = new Uint8Array(await response.arrayBuffer());
  const expected = /\/disk-([a-f0-9]{16})\.wasm$/.exec(wasmURL)?.[1];
  const actual = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), value => value.toString(16).padStart(2, '0')).join('');
  if (!expected || actual.slice(0, 16) !== expected) throw new Error('The local storage download failed its integrity check. Reload this page.');
  return sqlite3InitModule({ wasmBinary: bytes, locateFile: name => name.endsWith('.wasm') ? wasmURL : name,
    print: () => {}, printErr: () => {} });
}

export async function mountDisk(python, root, key, wasmURL, onError, preparedSqlite) {
  if (!/^[a-f0-9]{64}$/.test(key)) throw new Error('Invalid local storage identity');
  if (!navigator.storage?.getDirectory || typeof globalThis.FileSystemFileHandle?.prototype?.createSyncAccessHandle !== 'function') {
    throw new Error('This browser cannot provide disk-backed local processing. Update your browser or choose Server. Your saved observations are preserved.');
  }
  const sqlite = preparedSqlite ?? await prepareSqlite(wasmURL);
  const pool = await sqlite.installOpfsSAHPoolVfs({ name: `science-${key}`, directory: `/exoplanet-local-v1/${key}/filesystem`,
    initialCapacity: 6, preserveOnInitFailure: true });
  const db = new pool.OpfsSAHPoolDb('/science.sqlite', 'c');
  let store;
  try {
    store = new DiskStore(db);
    // Unlinked files with open descriptors belonged to an interrupted process.
    for (const entry of db.selectObjects('SELECT id FROM entries WHERE parent IS NULL AND id != 1')) store.remove(entry.id);
    store.checkpoint();
    python.FS.mount(createDiskFilesystem(python.FS, store, onError), {}, root);
  } catch (error) { if (store) store.close(); else db.close(); throw error; }
  store.memoryBytes = () => sqlite.wasm.heap8u().buffer.byteLength;
  return store;
}
