import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';
import { Miniflare, convertV4MiniflareOptions } from 'miniflare';

const sourcePath = process.env.WORKER_SOURCE || new URL('../../src/worker.mjs', import.meta.url);
const source = await readFile(sourcePath, 'utf8');
// Execute the production helper with real workerd Request/fetch semantics.
// Only the test entry point is replaced; ALL outbound requests are intercepted.
const testSource = source.replace('export default {', 'const scheduledWorker = {') + `
export default {
  async fetch(request, env) {
    try {
      return Response.json(await checkAndDispatch(env, { now: Date.parse('2026-09-30T02:25:00Z') }));
    } catch (error) {
      return Response.json({ name: error.name, code: error.code, message: error.message });
    }
  },
};
`;

async function withRuntime(receiptStatus, callback, dispatchAnswer = () => new Response(null, { status: 204 }), extra = {}) {
  const requests = [];
  const runtime = new Miniflare(convertV4MiniflareOptions({
    modules: true,
    script: testSource,
    compatibilityDate: '2026-09-29',
    bindings: { GITHUB_ACTIONS_TOKEN: 'runtime-test-token-not-a-real-secret', ...extra.bindings },
    ...(extra.serviceBindings ? { serviceBindings: extra.serviceBindings } : {}),
    outboundService: async (request) => {
      const url = new URL(request.url);
      const record = { method: request.method, url: request.url, authorization: request.headers.get('Authorization') };
      if (request.method === 'POST') record.body = await request.json();
      requests.push(record);
      if (url.hostname === 'danielet087.github.io' && url.pathname.endsWith('/data/twitch_collection_status.json')) {
        return new Response(null, { status: receiptStatus, ...(receiptStatus === 302 ? { headers: { Location: 'https://fixture.invalid/redirect-target' } } : {}) });
      }
      if (url.hostname === 'api.github.com' && url.pathname === '/repos/danielet087/game-trend-radar-twitch-backend/actions/workflows/369223512/runs') {
        return Response.json({ total_count: 0, workflow_runs: [] });
      }
      if (url.hostname === 'api.github.com' && url.pathname === '/repos/danielet087/game-trend-radar-twitch-backend/actions/workflows/369223512/dispatches' && request.method === 'POST') {
        return dispatchAnswer();
      }
      // Do not delegate to global fetch: these tests must never contact GitHub.
      return new Response('unexpected fixture request', { status: 500 });
    },
  }));
  try { await callback(runtime, requests); }
  finally { await runtime.dispose(); }
}

test('production helper dispatches through workerd after a missing receipt', async () => {
  await withRuntime(404, async (runtime, requests) => {
    const result = await (await runtime.dispatchFetch('http://fixture.local/check')).json();
    assert.equal(result.action, 'dispatch');
    assert.equal(result.target_slot, '2026-09-30T02:00:00Z');
    assert.equal(requests.length, 8); // receipt, 5 active statuses, recent runs, dispatch
    assert.equal(requests[0].authorization, null);
    const posts = requests.filter((request) => request.method === 'POST');
    assert.equal(posts.length, 1);
    assert.equal(new URL(posts[0].url).hostname, 'api.github.com');
    assert.deepEqual(posts[0].body, {
      ref: 'main',
      inputs: { target_slot: '2026-09-30T02:00:00Z', trigger_source: 'cloudflare', force: 'false' },
      return_run_details: true,
    });
  });
});

test('production helper rejects a receipt redirect without following it or dispatching', async () => {
  await withRuntime(302, async (runtime, requests) => {
    const result = await (await runtime.dispatchFetch('http://fixture.local/check')).json();
    assert.equal(result.code, 'receipt_redirect_rejected');
    assert.equal(requests.length, 1);
    assert.equal(new URL(requests[0].url).hostname, 'danielet087.github.io');
    assert.equal(requests[0].authorization, null);
  });
});

test('production helper records the run GitHub reports for a dispatch through workerd', async () => {
  await withRuntime(404, async (runtime, requests) => {
    const result = await (await runtime.dispatchFetch('http://fixture.local/check')).json();
    assert.equal(result.action, 'dispatch');
    assert.equal(result.run_id, 987654321);
    assert.equal(requests.filter((request) => request.method === 'POST').length, 1);
  }, () => Response.json({ workflow_run_id: 987654321, run_url: 'https://api.github.com/x', html_url: 'https://github.com/x' }));
});

test('RECEIPT_SOURCE=site reads the receipt through the SITE Service Binding in workerd', async () => {
  const site = [];
  const serviceBindings = { SITE: async (request) => {
    site.push({ url: request.url, authorization: request.headers.get('Authorization') });
    return new Response('not found', { status: 404 });
  } };
  await withRuntime(404, async (runtime, requests) => {
    const result = await (await runtime.dispatchFetch('http://fixture.local/check')).json();
    assert.equal(result.action, 'dispatch');
    assert.equal(site.length, 1);
    assert.equal(new URL(site[0].url).pathname, '/game-trend-radar/data/twitch_collection_status.json');
    assert.equal(site[0].authorization, null);
    // github.io is not asked; GitHub API calls still go out as before.
    assert.ok(!requests.some((request) => new URL(request.url).hostname === 'danielet087.github.io'));
    assert.equal(requests.filter((request) => request.method === 'POST').length, 1);
  }, undefined, { bindings: { RECEIPT_SOURCE: 'site' }, serviceBindings });
});

test('a redirect from the site binding is refused in workerd', async () => {
  const serviceBindings = { SITE: async () => new Response(null, { status: 302, headers: { Location: 'https://fixture.invalid/x' } }) };
  await withRuntime(404, async (runtime, requests) => {
    const result = await (await runtime.dispatchFetch('http://fixture.local/check')).json();
    assert.equal(result.code, 'receipt_redirect_rejected');
    assert.equal(requests.length, 0);
  }, undefined, { bindings: { RECEIPT_SOURCE: 'site' }, serviceBindings });
});
