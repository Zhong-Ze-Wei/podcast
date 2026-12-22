import test from 'node:test';
import assert from 'node:assert/strict';
import { publicPath, appPath } from './publicPath.js';

test('mounted navigation keeps queries and avoids duplicate prefixes', () => {
  assert.equal(publicPath('/briefing?mode=quotes', '/podcast'), '/podcast/briefing?mode=quotes');
  assert.equal(publicPath('/podcast/episodes/123', '/podcast'), '/podcast/episodes/123');
  assert.equal(publicPath('https://example.com/audio.mp3', '/podcast'), 'https://example.com/audio.mp3');
  assert.equal(appPath('/podcast/settings', '/podcast'), '/settings');
  assert.equal(appPath('/podcaster/settings', '/podcast'), '/podcaster/settings');
  assert.equal(appPath('/settings', ''), '/settings');
});
