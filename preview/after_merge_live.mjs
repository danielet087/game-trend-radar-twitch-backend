// Read-only check of the live site after igdb-backend#55 (2026-12-11): the console
// store links of a few versions the program ID matching changes. Prints LIVE lines.
import { chromium } from 'playwright';

const BASE = 'https://danielet087.github.io/game-trend-radar/';
const out = (tag, value) => console.log(`LIVE ${tag} ` + JSON.stringify(value));
const json = async path => {
  try { const r = await fetch(BASE + path + '?t=' + Date.now(), { cache: 'no-store' }); return r.ok ? r.json() : { status: r.status }; }
  catch (e) { return { error: String(e) }; }
};
const WANT = {
  chained: /chained beasts|鏈獸|鎖鏈獸/i,
  seance: /s[ée]ance of blake manor/i,
  drg: /deep rock galactic|深巖銀河/i,
  cod: /modern warfare 4|現代戰爭\s*4/i,
  llama: /wish upon a llama/i,
  dig: /掘地求財|土給得/,
};
const names = game => Object.entries(game).filter(([key, value]) => /name/i.test(key) && typeof value === 'string').map(([, value]) => value).join(' | ');

const consoles = await json('data/nintendo_upcoming.json');
out('generated_at', consoles.generated_at || consoles.status || consoles.error || null);
const all = (consoles.games || []).concat(consoles.undated_games || []);
const hosts = {};
for (const game of all) for (const [platform, url] of Object.entries(game.platform_urls || {})) {
  if (!['NS', 'NS2'].includes(platform) || typeof url !== 'string') continue;
  let key = 'other';
  try { const u = new URL(url); key = u.hostname + (u.hostname === 'ec.nintendo.com' ? u.pathname.split('/').slice(0, 2).join('/') : u.pathname.split('/').slice(0, 3).join('/')); } catch {}
  hosts[platform] = hosts[platform] || {};
  hosts[platform][key] = (hosts[platform][key] || 0) + 1;
}
out('ns_link_hosts', hosts);
const found = [];
for (const game of all) {
  const text = names(game);
  for (const [tag, pattern] of Object.entries(WANT)) {
    if (!pattern.test(text)) continue;
    found.push({ tag, id: game.id });
    out('console ' + tag, { id: game.id, names: text.slice(0, 160), platform_urls: game.platform_urls || null, platform_prices: game.platform_prices || null,
      releases: (game.releases || []).filter(row => ['NS', 'NS2', 'PS5'].includes(row.platform))
        .map(row => ({ platform: row.platform, date: row.date, region: row.region, source: row.source })) });
  }
}

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
const errors = [];
page.on('pageerror', error => errors.push(String(error).slice(0, 200)));
const seen = new Set();
for (const { tag, id } of found) {
  const number = String(id).replace('igdb:', '');
  if (seen.has(number)) continue;
  seen.add(number);
  await page.goto(BASE + 'game.html?igdb=' + number + '#gameVersions', { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForLoadState('networkidle', { timeout: 30000 }).catch(() => {});
  await page.waitForTimeout(1500);
  out('page ' + tag + ' ' + number, await page.evaluate(() => {
    const text = el => (el?.textContent || '').replace(/\s+/g, ' ').trim();
    return { title: text(document.getElementById('gameTitle')),
      versions: [...document.querySelectorAll('#gameVersionRows tr[data-platform]')].map(tr => ({ platform: tr.dataset.platform, text: text(tr).slice(0, 220),
        links: [...tr.querySelectorAll('a')].map(a => `${text(a)} ${a.getAttribute('href')}`).slice(0, 4) })) };
  }));
}
out('page_errors', errors);
await browser.close();
