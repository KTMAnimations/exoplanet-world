import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, cp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { getAccountAstrometryKey, saveAccountAstrometryKey } from '../src/lib/account-astrometry.ts';

test('account keys persist encrypted, remain isolated, and can be replaced or removed', async () => {
  const root = await mkdtemp(path.join(tmpdir(), 'astrometry-account-'));
  const oldRoot = process.env.EXOPLANET_WORLD_DATA_ROOT, oldSecret = process.env.EXOPLANET_WORLD_SESSION_SECRET;
  process.env.EXOPLANET_WORLD_DATA_ROOT = root;
  process.env.EXOPLANET_WORLD_SESSION_SECRET = 'test-account-encryption-secret-with-enough-length';
  const first = '11111111-1111-4111-8111-111111111111', second = '22222222-2222-4222-8222-222222222222';
  try {
    assert.equal(await getAccountAstrometryKey(first), null);
    await saveAccountAstrometryKey(first, 'private-key-123');
    assert.equal(await getAccountAstrometryKey(first), 'private-key-123');
    assert.equal(await getAccountAstrometryKey(second), null);
    const file = path.join(root, 'account-settings', `${first}.astrometry.json`);
    assert.equal((await readFile(file, 'utf8')).includes('private-key-123'), false);
    await cp(file, path.join(root, 'account-settings', `${second}.astrometry.json`));
    await assert.rejects(getAccountAstrometryKey(second));
    await saveAccountAstrometryKey(first, 'replacement-key-456');
    assert.equal(await getAccountAstrometryKey(first), 'replacement-key-456');
    await assert.rejects(saveAccountAstrometryKey('../other', 'valid-key-123'));
    await assert.rejects(saveAccountAstrometryKey(first, 'short'));
    await saveAccountAstrometryKey(first, null);
    assert.equal(await getAccountAstrometryKey(first), null);
  } finally {
    if (oldRoot === undefined) delete process.env.EXOPLANET_WORLD_DATA_ROOT; else process.env.EXOPLANET_WORLD_DATA_ROOT = oldRoot;
    if (oldSecret === undefined) delete process.env.EXOPLANET_WORLD_SESSION_SECRET; else process.env.EXOPLANET_WORLD_SESSION_SECRET = oldSecret;
    await rm(root, { recursive: true, force: true });
  }
});
