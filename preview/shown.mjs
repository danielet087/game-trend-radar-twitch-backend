// What the site shows for each console version: its day, time and label.
// Usage: node shown.mjs <site checkout> <nintendo_upcoming.json>
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const [root, file] = process.argv.slice(2);
const load = path => import(pathToFileURL(resolve(root, path)).href);
const { consoleData } = await load('src/data/native.mjs');
const { releaseClock, releaseEvidence } = await load('src/domain/release-display.mjs');
const payload = JSON.parse(readFileSync(file, 'utf8'));
const names = new Map([...payload.games, ...(payload.undated_games || [])].map(row =>
  [Number(String(row.id).replace('igdb:', '')), row.display_name || row.name_zh_tw || row.name_en || '']));
const { games, pages } = consoleData(payload);
const shown = {};
function add(id, row, released) {
  const key = `${id}|${row.platform}`;
  if (shown[key]) return;
  const clock = releaseClock(row), evidence = releaseEvidence(row);
  shown[key] = { id, name: names.get(id) || '', platform: row.platform, date: row.date, time: clock?.time || '',
    label: evidence.label, title: evidence.title, source: row.source || '', region: row.region || '',
    official_date: row.official_date || '', japan_date: row.japan_date || '', released };
}
for (const game of games) {
  for (const row of game.releases || []) add(game.igdbId, row, false);
  for (const row of game.earlierReleases || []) add(game.igdbId, row, true);
}
for (const page of pages) for (const row of page.earlierReleases || []) add(page.igdbId, row, true);
process.stdout.write(JSON.stringify(shown));
