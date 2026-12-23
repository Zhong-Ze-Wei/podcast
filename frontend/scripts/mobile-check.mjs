// Run on a production build made with --base=/podcast/. No live user or service is accessed.
// Install Playwright locally for this optional browser test. Node's NODE_PATH can point at a shared install.
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { mkdir, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const require = createRequire(import.meta.url);
const { chromium, webkit, firefox } = require('playwright');
const host = 'https://reader.example.test/podcast/';
const dist = new URL('../dist/', import.meta.url);
const output = process.env.PHONE_SHOTS;
if (output) await mkdir(output, { recursive: true });
const examples = [
  ['城市漫游指南', '一座城市，如何把夜晚还给行人？', '沿着河畔走过三条老街。照明的角度、商店的开门时间和一张路边长椅，都在悄悄改变人们回家的路线。'],
  ['制造现场', '把研发部搬到生产线旁边', '设计团队第一次跟着工人上夜班，才发现在图纸上看不见的半毫米误差。'],
  ['日常变量', '人为什么会记得气味？', '从一间老面包房开始，追踪嗅觉与记忆之间的联系。'],
  ['慢速电台', '在海边录下潮汐的声音', '一位声音采集者，在同一片沙滩度过了四季。'],
];
const items = examples.map(([feed, title, excerpt], index) => ({
  feed_id: 'f' + index, feed, title, excerpt, episode_id: 'e' + index, kind: 'description',
  time: ['15:12', '13:30', '08:01', '06:00'][index], duration: 2160 + index * 420,
  published: '2026-04-08T08:30:00+08:00',
}));
const user = { id: 'synthetic', email: 'reader@example.test', username: 'Reader', role: 'user' };
const episodes = items.map(row => ({
  ...row, id: row.episode_id, feed_title: row.feed, summary: row.excerpt, description: row.excerpt,
  audio_url: '/api/sample.wav', status: 'new', audio_type: 'audio/wav', is_read: false, is_starred: false,
  actions: {}, artifacts: {}, active_tasks: [], transcription_providers: [],
}));
const feeds = items.map(row => ({ id: row.feed_id, title: row.feed, type: 'rss', episode_count: 1, description: row.excerpt }));
const sample = Buffer.alloc(44 + 80 * 8000);
sample.write('RIFF'); sample.writeUInt32LE(sample.length - 8, 4); sample.write('WAVEfmt ', 8);
sample.writeUInt32LE(16, 16); sample.writeUInt16LE(1, 20); sample.writeUInt16LE(1, 22);
sample.writeUInt32LE(8000, 24); sample.writeUInt32LE(16000, 28); sample.writeUInt16LE(2, 32);
sample.writeUInt16LE(16, 34); sample.write('data', 36); sample.writeUInt32LE(sample.length - 44, 40);

async function fixture(route, state) {
  const url = new URL(route.request().url());
  if (!url.href.startsWith(host)) return route.abort();
  const path = url.pathname.slice('/podcast/'.length);
  if (!path.startsWith('api/')) {
    const name = path.match(/\.\w+$/) ? path : 'index.html';
    if (name.startsWith('assets/') || ['index.html', 'manifest.json', 'icon-192.png', 'icon-512.png', 'sw.js'].includes(name)) {
      return route.fulfill({ path: fileURLToPath(new URL(name, dist)) });
    }
    return route.fulfill({ status: 404 });
  }
  const send = (data, extra) => route.fulfill({ json: { success: true, data, ...extra } });
  const list = data => send(data, { pagination: { page: 1, per_page: 24, total: data.length, has_next: false } });
  state.requests.push([path, url.search]);
  if (path === 'api/auth/me') {
    if (state.noSessionNetwork) return route.abort();
    return state.auth ? send({ user }) : route.fulfill({ status: 401, json: {} });
  }
  if (path === 'api/auth/login') { state.auth = true; return send({ user, token: 'synthetic' }); }
  if (path === 'api/feeds') return list(feeds);
  if (path === 'api/tasks') return list([]);
  if (path === 'api/episodes/library-revision' || path === 'api/library-revision') return send({ episodes: state.revision, daily_reports: state.latest });
  if (path === 'api/episodes') return list(episodes);
  if (/^api\/episodes\/e\d+$/.test(path)) {
    if (state.holdFirst && path.endsWith('/e0')) await state.holdFirst;
    return send(episodes.find(ep => ep.id === path.split('/').pop()));
  }
  if (path === 'api/sample.wav') return route.fulfill({ body: sample, contentType: 'audio/wav', headers: { 'Accept-Ranges': 'bytes' } });
  if (path === 'api/daily-reports/live') {
    if (!state.auth) return route.fulfill({ status: 401, json: {} });
    if (state.offline) return route.abort();
    return send({ date: '2026-04-08', as_of: '2026-04-08T16:20:00+08:00', items: state.items, arrivals: state.arrivals,
      episode_count: state.items.length, refresh_enabled: true,
      previous: { date: '2026-04-07', state: 'ready', archived: true, headline: '从海岸到街区，重新想象公共空间' } });
  }
  if (path === 'api/daily-reports/archive') return send({ issues: [...new Set([state.latest, '2026-04-07', '2026-04-06'])]
    .map(date => ({ date, headline: '从海岸到街区，重新想象公共空间', episode_count: 4 })) });
  if (path === 'api/daily-reports') {
    const date = url.searchParams.get('date') || state.latest;
    return send({ date, episode_count: 4, digest: { items, episode_count: 4 },
      delivery: { state: state.fallback ? 'paused' : 'ready' }, editions: state.fallback ? {} : { beta1: {
        status: 'ready', headline: '从海岸到街区，重新想象公共空间', summary: '四档节目从不同角度讨论我们身边的空间，声音、步行与日常记忆贯穿其中。',
        items: items.map(source => ({ title: source.title, finding: source.excerpt, source, evidence: '照明的角度', evidence_verified: true })),
      } } });
  }
  if (path.endsWith('/generate')) return route.abort();
  return send({});
}

async function check(browser, engine, width, height, language, journeys) {
  const state = { auth: true, requests: [], latest: '2026-04-07', items, arrivals: [], revision: 0 };
  const context = await browser.newContext({ viewport: { width, height }, hasTouch: true, locale: language, reducedMotion: 'reduce' });
  const errors = [];
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  page.setDefaultTimeout(8000);
  await page.route('**/*', route => fixture(route, state));
  const shot = async name => {
    const overflow = await page.evaluate(() => {
      const outside = [];
      for (const el of document.querySelectorAll('.today-page,.daily-reader,.phone-dock,.app-page-content,.app-main,.auth-screen,dialog[open],.app-page-content .overflow-y-auto')) {
        if (el.clientWidth > 0 && el.scrollWidth - el.clientWidth > 2) outside.push([el.tagName, el.className, el.scrollWidth - el.clientWidth]);
      }
      return outside;
    });
    if (output) await page.screenshot({ path: `${output}/${engine}-${language}-${width}-${name}.png`, animations: 'disabled' });
    assert.deepEqual(overflow, [], name + ' has horizontal overflow: ' + JSON.stringify(overflow));
  };
  try {
    await page.goto(width < 768 ? host : host + 'today');
    await page.locator('.brief-cover').waitFor();
    const phone = await page.evaluate(() => matchMedia('(max-width: 767px), (pointer: coarse) and (orientation: landscape) and (max-height: 500px)').matches);
    const manifest = await page.evaluate(async () => {
      const url = document.querySelector('link[rel=manifest]').href;
      const spec = await (await fetch(url)).json();
      return [spec.display, new URL(spec.start_url, url).href, new URL(spec.scope, url).href];
    });
    assert.deepEqual(manifest, ['standalone', host, host]);
    assert.equal(await page.locator('.phone-dock').isVisible(), phone);
    if (phone) {
      assert.equal(new URL(page.url()).pathname, '/podcast/today');
      assert.ok((await page.locator('.app-sidebar').boundingBox()).x < -200);
      assert.equal(await page.locator('.task-launcher').isVisible(), false);
      assert.ok(await page.locator('.phone-dock button').last().evaluate(button => {
        const box = button.getBoundingClientRect();
        return button.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
      }));
    }
    await shot('today');
    if (!journeys) return;
    if (phone) {
      await page.locator('.mobile-app-header > button').nth(-2).click();
      await page.locator('.task-panel[role=dialog]').waitFor();
      const tasks = await page.locator('.task-panel').boundingBox();
      assert.ok(tasks.height >= height - 2);
      await page.keyboard.press('Escape');
      await page.locator('.task-panel[role=dialog]').waitFor({ state: 'hidden' });
      await page.locator('.mobile-app-header .phone-install').click();
      await shot('install');
      await page.locator('.install-sheet header button').click();
      await page.locator('.mobile-app-header > button').last().click();
      await page.locator('.app-sidebar[aria-modal=true]').waitFor();
      await page.locator('.app-sidebar button').first().click();
      await page.locator('.app-sidebar[aria-hidden=true]').waitFor({ state: 'attached' });
    }
    await page.locator('.cover-play').click();
    await page.locator('.player-bar').waitFor();
    if (phone) assert.equal(await page.locator('.player-volume').isVisible(), false);
    await shot('mini');
    await page.locator('.player-title').click();
    await page.locator('.now-playing[open]').waitFor();
    await shot('player');
    const controls = await page.locator('.now-playing .player-controls').boundingBox();
    assert.ok(controls.y >= 0 && controls.y + controls.height <= height, 'playback controls must fit');
    await page.locator('.track-extras select').selectOption('1.5');
    assert.equal(await page.locator('audio').evaluate(a => a.playbackRate), 1.5);
    await page.locator('.now-playing .player-controls button').last().click();
    await page.waitForFunction(() => document.querySelector('audio').currentTime >= 29);
    await page.locator('.now-playing header button').last().click();
    await page.locator('.player-bar').waitFor({ state: 'detached' });
    if (width === 390) {
      let release;
      state.holdFirst = new Promise(resolve => { release = resolve; });
      const started = page.waitForRequest('**/api/episodes/e0');
      await page.locator('.cover-play').click();
      await started;
      await page.locator('.listen-circle').first().click();
      await page.locator('.player-title').filter({ hasText: items[1].title }).waitFor();
      release();
      await page.locator('.player-title').click();
      await page.locator('#player-track').filter({ hasText: items[1].title }).waitFor();
      await page.locator('.now-playing header button').last().click();
      await page.locator('.player-bar').waitFor({ state: 'detached' });
    }
    state.offline = true;
    await page.locator('.refresh-brief').click();
    await page.locator('.brief-error').waitFor();
    assert.equal(await page.locator('.brief-cover h2').textContent(), items[0].title);
    state.offline = false;
    state.items = [];
    state.arrivals = [items[2]];
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await page.locator('.brief-cover h2').filter({ hasText: items[2].title }).waitFor();
    await shot('late');
    state.arrivals = [];
    await page.locator('.refresh-brief').click();
    await page.locator('.cover-actions button').first().waitFor();
    await page.locator('.brief-cover .brief-source').waitFor({ state: 'detached' });
    await shot('quiet');
    await page.locator('.yesterday-link').click();
    await page.locator('#daily-headline').waitFor();
    assert.equal(new URL(page.url()).searchParams.get('period_start'), '2026-04-07');
    await shot('issue');
    await page.locator('.studio-topbar > button').last().click();
    await page.locator('.daily-archive-list button').last().click();
    await page.locator('time[datetime="2026-04-06"]').first().waitFor({ state: 'attached' });
    state.latest = '2026-04-08';
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.locator('.daily-date-controls time[datetime="2026-04-06"]').waitFor();
    await page.locator('.daily-journey button').last().click();
    await page.locator('.daily-date-controls time[datetime="2026-04-08"]').waitFor();
    assert.equal(new URL(page.url()).searchParams.has('period_start'), false);
    state.latest = '2026-04-09';
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.locator('.daily-date-controls time[datetime="2026-04-09"]').waitFor();
    state.fallback = true;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await page.locator('.daily-delivery').waitFor();
    await shot('fallback');
    if (phone) {
      for (const [index, name, wait] of [[2,'recent','.app-page-content input[type=search]'], [3,'list','.app-page-content h2'], [4,'ask','.research-chat']]) {
        await page.locator('.phone-dock button').nth(index).click();
        await page.locator(wait).first().waitFor();
        if (index === 2) await page.locator('.app-page-content h3').first().waitFor();
        await shot(name);
        if (name === 'recent') {
          await page.locator('.filter-toggle').click();
          await page.locator('#recent-days').fill('10');
          await page.locator('.recent-page form button').click();
          await page.locator('#recent-days').waitFor({ state: 'hidden' });
          assert.equal(await page.locator('.app-page-content img[src*="placeholder.png"]').count(), 0);
        } else if (name === 'list') {
          await page.locator('.subscribe-action').click();
          await page.locator('.add-feed-dialog input').fill('https://example.test/feed');
          await shot('subscribe');
          await page.locator('.add-feed-dialog form button[type=button]').click();
          await page.locator('.add-feed-dialog').waitFor({ state: 'detached' });
        }
      }
    }
    state.noSessionNetwork = true;
    await page.goto(host + 'today');
    await page.locator('.load-message[role=alert]').waitFor();
    assert.equal(await page.locator('#account-identity').count(), 0);
    state.noSessionNetwork = false;
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await page.locator('.brief-cover').waitFor();
    state.auth = false;
    await page.goto(host + 'today');
    await page.locator('#account-identity').waitFor();
    await shot('login');
    await page.locator('#account-identity').fill('reader');
    await page.locator('#account-password').fill('example');
    await page.locator('.auth-screen button[type=submit]').click();
    await page.locator('.brief-cover').waitFor();
    state.auth = false;
    await page.locator('.refresh-brief').click();
    await page.locator('#account-identity').waitFor();
    assert.equal(await page.evaluate(() => localStorage.getItem('podcast_auth_token')), null);
    state.auth = true;
    await page.addInitScript(() => Object.defineProperty(navigator, 'standalone', { value: true }));
    await page.goto(host);
    await page.locator('.brief-cover').waitFor();
    assert.equal(await page.locator('.phone-install').count(), 0);
    // A tokenless trusted session may lose network authorization.
    state.auth = false;
    await page.locator('.refresh-brief').click();
    await page.locator('#account-identity').waitFor();
    if (width === 390) {
      const login = async tab => {
        await tab.locator('#account-identity').fill('reader');
        await tab.locator('#account-password').fill('example');
        await tab.locator('.auth-screen button[type=submit]').click();
        await tab.locator('.brief-cover').waitFor();
      };
      await login(page);
      const settings = await context.newPage();
      await settings.route('**/*', route => fixture(route, state));
      await settings.goto(host + 'settings?section=account');
      const logout = settings.getByRole('button', { name: '退出', exact: true });
      await logout.waitFor({ timeout: 6000 });
      state.auth = false;
      await logout.click();
      await page.locator('#account-identity').waitFor();
      assert.equal(await page.locator('.brief-cover').count(), 0);
      await login(settings);
      assert.equal(new URL(settings.url()).pathname, '/podcast/today');
      assert.equal(await settings.locator('.settings-tabs').count(), 0);
      await settings.close();
    }
    assert.equal(state.requests.some(([path]) => path.endsWith('/generate')), false);
    assert.deepEqual(errors, []);
  } catch (error) {
    if (output) await page.screenshot({ path: `${output}/${engine}-${language}-${width}-failure.png` });
    console.error({ engine, width, height, language, errors, url: page.url() });
    throw error;
  } finally { await context.close(); }
}
const targets = process.env.PHONE_QUICK ? { chromium } : { chromium, webkit, firefox };
for (const [name, engine] of Object.entries(targets)) {
  const home = name === 'firefox' && process.platform === 'darwin' ? await mkdtemp(join(tmpdir(), 'pod-browser-')) : null;
  let browser;
  try {
    if (home) {
      for (const dir of ['Library/Application Support', 'Documents', 'Downloads', 'Desktop']) {
        await mkdir(join(home, dir), { recursive: true, mode: 0o700 });
      }
    }
    browser = await engine.launch(home ? { env: { ...process.env, HOME: home, CFFIXED_USER_HOME: home } } : {});
    const sizes = process.env.PHONE_QUICK ? [[390,844,'zh-CN',true]] : [
      [320,568,'zh-CN',true],[375,667,'en-US',true],[390,844,'zh-CN',true],[430,932,'zh-CN',false],
      [740,360,'zh-CN',false],[844,390,'zh-CN',true],[768,1024,'zh-CN',false],[1440,960,'zh-CN',true],
    ];
    for (const row of sizes) {
      await check(browser, name, ...row);
      console.log(name, row[0], row[2], row[3] ? 'journeys passed' : 'layout passed');
    }
  } finally {
    await browser?.close();
    if (home) await rm(home, { recursive: true, force: true });
  }
}
