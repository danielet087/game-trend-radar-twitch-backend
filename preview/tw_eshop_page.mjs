// Read-only check (2026-12-22): does the Taiwan eShop have a product page at the
// same address shape as Hong Kong's, for a product Taiwan sells and for one it
// does not? Opens three public pages in a headless browser and prints what a
// visitor would see. Nothing is written anywhere.
import { chromium } from 'playwright';

const PAGES = [
  ['TW sold (Layton NS)', 'https://ec.nintendo.com/TW/zh/titles/70010000136811'],
  ['TW not sold (Marupoyo NS)', 'https://ec.nintendo.com/TW/zh/titles/70010000100158'],
  ['HK same product (Layton NS)', 'https://ec.nintendo.com/HK/zh/titles/70010000136811'],
];

const browser = await chromium.launch();
const context = await browser.newContext({ locale: 'zh-TW', timezoneId: 'Asia/Taipei', viewport: { width: 1280, height: 1600 } });
for (const [label, url] of PAGES) {
  const page = await context.newPage();
  let status = null;
  try {
    const response = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
    status = response?.status() ?? null;
    await page.waitForLoadState('networkidle', { timeout: 30000 }).catch(() => {});
    await page.waitForTimeout(4000);
    const text = (await page.evaluate(() => document.body?.innerText ?? '')).replace(/\s+/g, ' ').trim();
    const prices = text.match(/(NT\$|HK\$|HKD|TWD|新台幣|港幣)\s?[\d,]+|[\d,]+\s?(元|TWD|HKD)/g) ?? [];
    console.log(`\n== ${label}\nasked   ${url}\nfinal   ${page.url()}\nstatus  ${status}\ntitle   ${await page.title()}\nprices  ${[...new Set(prices)].slice(0, 8).join(' | ') || '(none found)'}\ntext    ${text.slice(0, 900)}`);
  } catch (error) {
    console.log(`\n== ${label}\nasked   ${url}\nstatus  ${status}\nerror   ${String(error?.message ?? error).split('\n')[0].slice(0, 200)}`);
  }
  await page.close();
}
await browser.close();
