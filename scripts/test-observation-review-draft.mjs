import test from 'node:test';
import assert from 'node:assert/strict';
import { loadReviewDraft, saveReviewDraft, reviewDraftKey, clearObservationDrafts, assignComparisonLabels } from '../src/lib/observation-review-draft.ts';

test('comparison labels survive removal, re-addition and reloading without renumbering other stars', () => {
  const original = assignComparisonLabels([[20, 30], [40, 50]]);
  const labels = assignComparisonLabels([[40, 50], [60, 70]], original);
  assert.deepEqual(labels, { '20,30': 'C1', '40,50': 'C2', '60,70': 'C3' });
  assert.deepEqual(assignComparisonLabels([[20, 30]], labels), labels);
  assert.deepEqual(original, { '20,30': 'C1', '40,50': 'C2' });
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  const review = { frames: [{ path: 'frame', width: 100, height: 100, error: null }], settings: { planet_name: '' } };
  const draft = { step: 'stars', reference: 'frame', index: 0, targetInputs: ['10', '10'], comparisonInputs: ['', ''],
    comparisons: [[40, 50], [60, 70]], comparisonLabels: labels, settings: { planet_name: 'K2-31 b' } };
  saveReviewDraft('labels', draft);
  assert.deepEqual(loadReviewDraft('labels', review, []), draft);
  for (const invalid of [{ '40,50': 'C2', '60,70': 'C2' }, { '100,50': 'C1' }, { '40,50': 'bad' }, ['C1']]) {
    saveReviewDraft('labels', { ...draft, comparisonLabels: invalid });
    assert.equal(loadReviewDraft('labels', review, []), null);
  }
});

test('reload restores the star tab, later frame, coordinates and entered planet', () => {
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value) };
  const review = { frames: ['a', 'b', 'c'].map(path => ({ path, width: 100, height: 100, error: null })), settings: { planet_name: '', latitude: null } };
  const draft = { step: 'stars', reference: 'c', index: 2, targetInputs: ['20', '30'], comparisonInputs: ['', ''], comparisons: [[40, 50]], settings: { planet_name: 'CoRoT-2 b', latitude: 31.68 } };
  const key = reviewDraftKey('job', 'revision');
  saveReviewDraft(key, draft);
  assert.deepEqual(loadReviewDraft(key, review, ['b']), draft);
  assert.equal(loadReviewDraft(reviewDraftKey('other-job', 'revision'), review, []), null);
  assert.equal(loadReviewDraft(reviewDraftKey('job', 'changed'), review, []), null);
  assert.equal(loadReviewDraft(key, review, ['c']), null);
  saveReviewDraft(key, { ...draft, comparisons: [[200, 20]] });
  assert.equal(loadReviewDraft(key, review, []), null);
  saveReviewDraft(key, { ...draft, step: 'frames' });
  assert.equal(loadReviewDraft(key, review, []).step, 'frames');
});

test('removal clears all observation draft revisions while preserving other observations and account settings', () => {
  const values = new Map([['observation-review:job:old', '{}'], ['observation-review:job:new', '{}'],
    ['frame-exclusions:job:rev', '[]'], ['observation-review:other:rev', '{}'], ['account-settings', '{}']]);
  globalThis.localStorage = { get length() { return values.size; }, key: index => [...values.keys()][index] ?? null, removeItem: key => values.delete(key) };
  clearObservationDrafts('job');
  assert.deepEqual([...values.keys()], ['observation-review:other:rev', 'account-settings']);
});

test('reload preserves comparison mode and only reopens an observation owned by the signed-in account', async () => {
  const { saveOpenObservation, loadOpenObservation } = await import('../src/lib/observation-review-draft.ts');
  const values = new Map();
  globalThis.localStorage = { getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key) };
  const review = { frames: [{ path: 'frame', width: 100, height: 100, error: null }], settings: { planet_name: '', latitude: null } };
  const draft = { step: 'stars', mode: 'comparison', reference: 'frame', index: 0, targetInputs: ['20', '30'], comparisonInputs: ['', ''], comparisons: [[40, 50]], settings: { planet_name: 'K2-295 b', latitude: 31.68 } };
  const key = reviewDraftKey('job', 'revision');
  saveReviewDraft(key, draft);
  assert.deepEqual(loadReviewDraft(key, review, []), draft);
  saveOpenObservation('account', 'job');
  assert.equal(loadOpenObservation('account', ['job']), 'job');
  assert.equal(loadOpenObservation('other-account', ['job']), null);
  assert.equal(loadOpenObservation('account', ['other-job']), null);
  saveOpenObservation('account', null);
  assert.equal(loadOpenObservation('account', ['job']), null);
});
