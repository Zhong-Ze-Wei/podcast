import test from 'node:test';
import assert from 'node:assert/strict';
import { readResearchScope, researchPath } from './researchRoute.js';

const scopeOf = path => readResearchScope(path.split('?')[1]);

test('asking about a daily edition preserves its calendar date', () => {
  assert.deepEqual(scopeOf(researchPath({ scope: 'daily', date: '2026-11-17' })), {
    scope: 'daily', issue: { type: 'day', start: '2026-11-17' },
  });
});

test('weekly and monthly report links keep their own retrieval scope', () => {
  assert.deepEqual(scopeOf(researchPath({ scope: 'briefing', periodType: 'month', periodStart: '2026-11-01' })), {
    scope: 'briefing', issue: { type: 'month', start: '2026-11-01' },
  });
  assert.deepEqual(readResearchScope('?scope=briefing&period=week&date=2026-02-31'), { scope: 'briefing' });
  assert.deepEqual(readResearchScope('?scope=briefing&period=day&date=2026-11-17'), { scope: 'briefing' });
});

test('episode links only use the selected episode', () => {
  assert.deepEqual(readResearchScope('?episode=my-episode&scope=daily&date=2026-11-17'), { episodeId: 'my-episode' });
  assert.deepEqual(scopeOf(researchPath()), {});
});
