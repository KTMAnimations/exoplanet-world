import test from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { contributorToken, verifyContributor, CONTRIBUTOR_SECONDS, contributionRateLimit } from '../src/lib/discovery-contribution-security.ts';
import { discoveryToken, verifyDiscoveryToken, hashDiscoveryPassword } from '../src/lib/discovery-security.ts';

const secret = 'contribution-domain-test-secret-32-characters';
const now = 1792750000000;
test('public contributor capabilities never unlock results or represent an account', async () => {
  const id = randomUUID(), token = contributorToken(secret, id, now);
  const password = await hashDiscoveryPassword('test-password');
  assert.equal(verifyContributor(token, secret, now), id);
  assert.equal(verifyDiscoveryToken(token, 'owner', 'session', password, secret, now), false);
  const access = discoveryToken('owner', 'session', password, secret, now);
  assert.equal(verifyContributor(access, secret, now), null);
  assert.equal(verifyContributor(token, secret + 'different', now), null);
});
test('tampered, expired, oversized and malformed capabilities are rejected', () => {
  const token = contributorToken(secret, randomUUID(), now);
  for (const value of [token + '.extra', token.replace(/^./, 'Z'), '', 'x'.repeat(1025), token.split('.')[0] + '.' + 'é'.repeat(43)]) {
    assert.equal(verifyContributor(value, secret, now), null);
  }
  assert.equal(verifyContributor(token, secret, now + CONTRIBUTOR_SECONDS * 1000), null);
  assert.equal(verifyContributor(token, secret, now - 1000), null);
});
test('admission buckets refill and separate contributor and bootstrap capacity', () => {
  const subject = randomUUID();
  for (let i = 0; i < 12; i++) assert.equal(contributionRateLimit(subject, secret, false, now), true);
  assert.equal(contributionRateLimit(subject, secret, false, now), false);
  assert.equal(contributionRateLimit(subject, secret, true, now), true);
  assert.equal(contributionRateLimit(subject, secret, false, now + 500), true);
});
