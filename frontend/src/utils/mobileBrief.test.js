import test from 'node:test';
import assert from 'node:assert/strict';
import { parseAppPath } from './appRoutes.js';
import { briefingPath } from './readingContext.js';
import { dayContext, digestSections, phoneLanding, timeInZone } from './mobileBrief.js';

test('mobile and standalone launch into today, without hijacking deep links or desktop', () => {
  assert.equal(phoneLanding('/', true, false), true);
  assert.equal(phoneLanding('/', false, true), true);
  assert.equal(phoneLanding('/', false, false), false);
  for (const url of ['/workspace', '/briefing', '/episodes/123', '/settings', '/qa']) {
    assert.equal(phoneLanding(url, true, true), false);
  }
  assert.equal(parseAppPath('/today').view, 'today');
});

test('reading latest never pins the current issue in the URL, archived dates stay put', () => {
  const latest = dayContext(null, 'owner', { top: 24 }, '2026-12-22');
  assert.equal(latest.periodStart, null);
  assert.equal(latest.readingDate, '2026-12-22');
  assert.doesNotMatch(briefingPath('reports', latest), /period_start/);
  const archived = dayContext('2026-12-21', 'owner', { top: 88 }, '2026-12-21');
  assert.match(briefingPath('reports', archived), /period_start=2026-12-21/);
});

test('today has priority over late imports and the cover is never duplicated', () => {
  const a = { episode_id: 'a' }, b = { episode_id: 'b' }, old = { episode_id: 'y' };
  const live = digestSections({ items: [a, b], arrivals: [old] });
  assert.deepEqual(live, { cover: a, late: false, items: [b], arrivals: [old] });
  const late = digestSections({ items: [], arrivals: [old] });
  assert.equal(late.cover, old);
  assert.equal(late.late, true);
  assert.deepEqual(late.arrivals, []);
  assert.equal(digestSections({}).cover, undefined);
});

test('server time is consistently UTC+8, independent of the phone timezone', () => {
  assert.equal(timeInZone('2026-12-31T16:00:00Z'), '00:00');
  assert.equal(timeInZone('2026-12-31T15:59:21Z'), '23:59');
  assert.equal(timeInZone(''), '');
});
