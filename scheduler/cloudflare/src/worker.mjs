// This Worker only monitors and dispatches. Python collection stays on GitHub.
const API_ROOT = "https://api.github.com";
const ACTIVE_STATUSES = ["queued", "in_progress", "waiting", "pending", "requested"];
const HOUR_MS = 3_600_000;
const REQUEST_TIMEOUT_MS = 15_000;
const MAX_RUN_PAGES = 5;
const RUNS_PER_PAGE = 10;
const MAX_ATTEMPTS = 2;
const COOLDOWN_MS = 10 * 60_000;
const FIRST_MINUTE = 5;
const CLOCK_TOLERANCE_MS = 120_000;

const RECEIPT_SOURCES = ["github", "site"];
// A Service Binding ignores the host; this one only names the site in logs.
const SITE_HOST = "radar.gametrend.workers.dev";

class WatchdogError extends Error {
  constructor(code) {
    super(code);
    this.code = code;
  }
}

export function hourSlot(time) {
  const epoch = typeof time === "number" ? time : Date.parse(time);
  if (!Number.isFinite(epoch)) throw new WatchdogError("invalid_clock");
  return new Date(Math.floor(epoch / HOUR_MS) * HOUR_MS).toISOString().replace(".000Z", "Z");
}

function timestamp(value) {
  if (typeof value !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?Z$/.test(value)) {
    throw new WatchdogError("invalid_timestamp");
  }
  const epoch = Date.parse(value);
  if (!Number.isFinite(epoch)) throw new WatchdogError("invalid_timestamp");
  if (new Date(epoch).toISOString().slice(0, 19) !== value.slice(0, 19)) throw new WatchdogError("invalid_timestamp");
  return epoch;
}

function config(env) {
  const owner = env.GITHUB_OWNER || "danielet087";
  const repo = env.GITHUB_REPO || "game-trend-radar-twitch-backend";
  const frontendRepo = env.FRONTEND_REPO || "game-trend-radar";
  const workflow = env.GITHUB_WORKFLOW_ID || "369223512";
  const branch = env.GITHUB_BRANCH || "main";
  const token = env.GITHUB_ACTIONS_TOKEN;
  // Where the Twitch receipt is read: "github" (github.io, the default) or
  // "site" (the site's own Worker through the SITE Service Binding).
  const receiptSource = env.RECEIPT_SOURCE || "github";
  // Hosts are fixed; neither configuration nor API pagination can redirect the secret.
  if (![owner, repo, frontendRepo].every((value) => /^[A-Za-z0-9_.-]+$/.test(value)) ||
      !/^\d+$/.test(workflow) || !/^[A-Za-z0-9_./-]+$/.test(branch) ||
      typeof token !== "string" || !token.trim() || !RECEIPT_SOURCES.includes(receiptSource)) {
    throw new WatchdogError("invalid_configuration");
  }
  return { owner, repo, frontendRepo, workflow, branch, token, receiptSource, site: env.SITE };
}

async function request(fetchImpl, url, options, label, allowMissing = false) {
  let response;
  try {
    response = await fetchImpl(url, {
      ...options,
      // workerd rejects redirect: "error" while Node's fetch accepts it.
      // Inspect redirects ourselves so credentials can never follow a Location.
      redirect: "manual",
      signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
    });
  } catch {
    throw new WatchdogError(`${label}_unavailable`);
  }
  if (response.status >= 300 && response.status < 400) {
    throw new WatchdogError(`${label}_redirect_rejected`);
  }
  if (allowMissing && response.status === 404) return null;
  if (!response.ok) throw new WatchdogError(`${label}_http_${response.status}`);
  return response;
}

async function readJson(response, label) {
  const maxBytes = label === "receipt" ? 16_384 : 524_288;
  try {
    if (Number(response.headers.get("Content-Length")) > maxBytes) {
      throw new WatchdogError(`${label}_too_large`);
    }
    const reader = response.body?.getReader();
    if (!reader) throw new WatchdogError(`${label}_invalid_json`);
    const decoder = new TextDecoder();
    let size = 0;
    let text = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxBytes) {
        await reader.cancel();
        throw new WatchdogError(`${label}_too_large`);
      }
      text += decoder.decode(value, { stream: true });
    }
    text += decoder.decode();
    return JSON.parse(text);
  } catch (error) {
    if (error instanceof WatchdogError) throw error;
    throw new WatchdogError(`${label}_invalid_json`);
  }
}

function apiOptions(token) {
  return {
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "X-GitHub-Api-Version": "2026-03-10",
      "User-Agent": "game-trend-radar-twitch-watchdog",
      "Cache-Control": "no-cache",
    },
  };
}

// Every dispatch asks GitHub for the run it created (return_run_details,
// 2026-02); the run ID goes into the decision log, so a missing run can be
// told apart from a dispatch that was never sent. GitHub accepted the request
// once it answered 2xx: an unreadable or absent answer still counts as a
// dispatch, only without the run ID.
async function dispatchWorkflow(fetchImpl, settings, ref, inputs) {
  const options = apiOptions(settings.token);
  const response = await request(fetchImpl,
    `${API_ROOT}/repos/${settings.owner}/${settings.repo}/actions/workflows/${settings.workflow}/dispatches`, {
      ...options,
      method: "POST",
      headers: { ...options.headers, "Content-Type": "application/json" },
      body: JSON.stringify({ ref, inputs, return_run_details: true }),
    }, "github_dispatch");
  if (response.status === 204) return {};
  try {
    const details = await readJson(response, "github_dispatch");
    return Number.isSafeInteger(details?.workflow_run_id) && details.workflow_run_id > 0
      ? { run_id: details.workflow_run_id } : {};
  } catch {
    return {};
  }
}

// Only this repository's own runs count. A pull request from a fork also runs
// under the same workflow here, and its author picks the title and the branch
// name. GitHub returns the owner's runs only (so other people's cannot fill the
// pages), and a run whose head is another or a deleted repository is dropped.
function ownRun(settings, run) {
  return run.head_repository?.full_name?.toLowerCase() === `${settings.owner}/${settings.repo}`.toLowerCase();
}

function runsUrl(settings, query = {}) {
  const url = new URL(`${API_ROOT}/repos/${settings.owner}/${settings.repo}/actions/workflows/${settings.workflow}/runs`);
  url.searchParams.set("actor", settings.owner);
  for (const [key, value] of Object.entries(query)) url.searchParams.set(key, String(value));
  return url;
}

async function fetchRuns(fetchImpl, settings, query) {
  const response = await request(fetchImpl, runsUrl(settings, query), apiOptions(settings.token), "github_runs");
  const result = await readJson(response, "github_runs");
  if (!result || !Number.isInteger(result.total_count) || result.total_count < 0 ||
      !Array.isArray(result.workflow_runs) || result.workflow_runs.length > result.total_count ||
      (result.total_count > 0 && result.workflow_runs.length === 0)) {
    throw new WatchdogError("github_runs_invalid_shape");
  }
  for (const run of result.workflow_runs) {
    if (!run || !Number.isSafeInteger(run.id) || run.id <= 0 ||
        ![...ACTIVE_STATUSES, "completed"].includes(run.status)) {
      throw new WatchdogError("github_run_invalid_shape");
    }
  }
  return result;
}

// The receipt the published site serves. The site's data is built from the
// database at each hourly deploy and is not kept in Git. At the :05 check the
// site can hold only an earlier hour, which still decides correctly; the Twitch
// workflow's own guard reads the database and skips an hour already collected.
// The site must not redirect (a custom domain would): redirects are refused.
// RECEIPT_SOURCE=site reads the same file from the site's own Worker through
// the SITE Service Binding (Cloudflare's way for one account's Workers to talk;
// no public request), with the same redirect, size and content checks.
async function readReceipt(fetchImpl, settings, now) {
  const viaSite = settings.receiptSource === "site";
  if (viaSite && typeof settings.site?.fetch !== "function") throw new WatchdogError("receipt_site_binding_missing");
  const host = viaSite ? SITE_HOST : `${settings.owner}.github.io`;
  const url = new URL(`https://${host}/${settings.frontendRepo}/data/twitch_collection_status.json`);
  url.searchParams.set("watchdog", String(now));
  const read = viaSite ? (target, options) => settings.site.fetch(target, options) : fetchImpl;
  // This request deliberately has no Authorization header.
  const response = await request(read, url, { headers: { Accept: "application/json", "Cache-Control": "no-cache" } }, "receipt", true);
  if (response === null) return null;
  const receipt = await readJson(response, "receipt");
  if (!receipt || receipt.schema_version !== 1 || typeof receipt.collection_complete !== "boolean") {
    throw new WatchdogError("receipt_invalid_shape");
  }
  const started = timestamp(receipt.collection_started_at);
  const completed = timestamp(receipt.completed_at);
  const generated = timestamp(receipt.generated_at);
  const observed = timestamp(receipt.observed_slot);
  const target = timestamp(receipt.target_slot);
  const historyPath = `data/twitch_history/${new Date(started + 8 * HOUR_MS).toISOString().slice(0, 10)}.json`;
  if (hourSlot(started) !== receipt.observed_slot || hourSlot(observed) !== receipt.observed_slot ||
      hourSlot(target) !== receipt.target_slot || target > started || completed < started || generated < started ||
      receipt.generated_at !== receipt.completed_at || completed > now + CLOCK_TOLERANCE_MS ||
      !/^[1-9]\d*$/.test(String(receipt.run_id || "")) ||
      receipt.history_path !== historyPath) {
    throw new WatchdogError("receipt_invalid_metadata");
  }
  return receipt;
}

async function activeRun(fetchImpl, settings, allowInProgress = false) {
  // Filtered queries find an old blocked run even if many newer completed runs exist.
  const checks = await Promise.allSettled(ACTIVE_STATUSES.map((status) =>
    fetchRuns(fetchImpl, settings, { status, per_page: RUNS_PER_PAGE, page: 1 })));
  const failed = checks.find((result) => result.status === "rejected");
  if (failed) throw failed.reason;
  for (const [index, check] of checks.entries()) {
    const run = check.value.workflow_runs.find((item) => ownRun(settings, item));
    if (!run) continue;
    if (allowInProgress && ACTIVE_STATUSES[index] === "in_progress" && run.status === "in_progress") continue;
    return run;
  }
  return null;
}

async function recentRuns(fetchImpl, settings, slot, wholeDay = false) {
  const since = wholeDay ? new Date(`${taipeiDay(slot)}T00:00:00+08:00`).toISOString().replace(".000Z", "Z") :
    new Date(timestamp(slot) - 2 * HOUR_MS).toISOString().replace(".000Z", "Z");
  const runs = new Map();
  for (let page = 1; page <= MAX_RUN_PAGES; page += 1) {
    const result = await fetchRuns(fetchImpl, settings, { created: `>=${since}`, branch: settings.branch, per_page: RUNS_PER_PAGE, page });
    for (const run of result.workflow_runs) {
      if (!Number.isSafeInteger(run.id) || run.id <= 0 || typeof run.status !== "string") {
        throw new WatchdogError("github_run_invalid_shape");
      }
      runs.set(run.id, run);
    }
    if (runs.size >= result.total_count) return [...runs.values()].filter((run) => ownRun(settings, run));
    if (result.workflow_runs.length < RUNS_PER_PAGE) throw new WatchdogError("github_runs_incomplete_page");
  }
  // Do not infer 'no job' from an incomplete or unexpectedly busy result set.
  throw new WatchdogError("github_runs_page_limit");
}

function hourAttempts(runs, slot, now) {
  const start = timestamp(slot);
  const matching = [];
  for (const run of runs) {
    const created = timestamp(run.created_at);
    const updated = timestamp(run.updated_at);
    if (created > now + CLOCK_TOLERANCE_MS || updated > now + CLOCK_TOLERANCE_MS) {
      throw new WatchdogError("github_run_future_timestamp");
    }
    const namedForSlot = typeof run.display_title === "string" && run.display_title.includes(`slot=${slot}`);
    if ((created >= start && created < start + HOUR_MS) || namedForSlot) {
      if (!Number.isInteger(run.run_attempt) || run.run_attempt < 1) throw new WatchdogError("github_run_invalid_attempt");
      matching.push({ ...run, created, updated });
    }
  }
  return matching;
}

// retry: a later tick of the same hour (:15, :30). It only recovers an hour the
// :05 check never started (its Cron delivery or a GitHub request failed) or
// whose runs all failed; a run whose jobs all finished green is left to the
// workflow's own database guard, so a slow deploy of its receipt starts no
// second run. The collect job continues on error so the notification job can
// count failures: its run is green even when collecting failed (2026-11-26,
// 11-30 and 12-03, the database lease), so the jobs decide.
export async function checkAndDispatch(env, { now = Date.now(), fetchImpl = fetch, retry = false } = {}) {
  const settings = config(env);
  const slot = hourSlot(now);
  const base = { target_slot: slot };
  if (now - timestamp(slot) < FIRST_MINUTE * 60_000) return { ...base, action: "wait", reason: "before_collection_window" };

  const receipt = await readReceipt(fetchImpl, settings, now);
  if (receipt?.collection_complete === true && receipt.observed_slot === slot) {
    return { ...base, action: "skip", reason: "already_published", run_id: receipt.run_id };
  }
  const active = await activeRun(fetchImpl, settings);
  if (active) return { ...base, action: "wait", reason: "workflow_active", run_id: active.id };

  const runs = await recentRuns(fetchImpl, settings, slot);
  // Catch a run that appeared after the status-specific queries.
  const justStarted = runs.find((run) => run.status !== "completed");
  if (justStarted) return { ...base, action: "wait", reason: "workflow_active", run_id: justStarted.id };
  const attempts = hourAttempts(runs, slot, now);
  const attemptCount = attempts.reduce((count, run) => count + run.run_attempt, 0);
  if (retry) {
    for (const run of attempts) {
      if (run.status === "completed" && run.conclusion === "success" &&
          jobsSucceeded(await runJobs(fetchImpl, settings, run))) {
        return { ...base, action: "skip", reason: "collected_this_hour", attempts: attemptCount };
      }
    }
  }
  if (attemptCount >= MAX_ATTEMPTS) return { ...base, action: "wait", reason: "hourly_attempt_limit", attempts: attemptCount };
  // A successful Actions run without a published receipt is not collection success.
  // Give both failures and delayed publication ten minutes before trying again.
  const mostRecent = Math.max(0, ...attempts.map((run) => Math.max(run.created, run.updated)));
  if (mostRecent && now - mostRecent < COOLDOWN_MS) {
    return { ...base, action: "wait", reason: "retry_cooldown", attempts: attemptCount };
  }

  const created = await dispatchWorkflow(fetchImpl, settings, settings.branch,
    { target_slot: slot, trigger_source: "cloudflare", force: "false" });
  return { ...base, action: "dispatch", reason: "missing_published_collection", attempts: attemptCount + 1, ...created };
}

// New jobs are opt-in through RADAR_ENABLED_JOBS; production enables all fifteen.
// An absent or empty list retains the Twitch-only monitor for rollback.
// Destinations cannot be configured by callers or redirected by an API response.
export const SCHEDULE_JOBS = Object.freeze([
  { id: "twitch", repo: "game-trend-radar-twitch-backend", workflow: "369223512", enabled: true, minute: 5 },
  { id: "steam_daily", repo: "game-trend-radar-backend", workflow: "steam-two-phase.yml", enabled: false,
    minute: 0, taipeiHours: [0, 6, 12, 18], oncePerDay: true, inputs: { refresh_today: "true" },
    blockingWorkflows: ["steam-public-growth.yml", "steam-official-daily-catchup-250.yml"] },
  { id: "steam_catchup", repo: "game-trend-radar-backend", workflow: "steam-official-daily-catchup-250.yml", enabled: false,
    minute: 0, taipeiHours: Array.from({ length: 21 }, (_, index) => index + 3),
    blockingWorkflows: ["steam-public-growth.yml", "steam-two-phase.yml"] },
  { id: "steam_growth", repo: "game-trend-radar-backend", workflow: "steam-public-growth.yml", enabled: false,
    minute: 15, taipeiHours: [1, 7, 13, 19], oncePerDay: true, completionStep: "Require complete growth coverage",
    blockingWorkflows: ["steam-official-daily-catchup-250.yml"] },
  { id: "steam_content", repo: "game-trend-radar-content-backend", workflow: "steam-catalog-reconcile.yml", enabled: false,
    minute: 30, taipeiHours: [7, 19] },
  // Official description deadlines and retry cooldowns are independent of catalog
  // completion. Every slot must run even after an earlier success that day.
  { id: "steam_descriptions", repo: "game-trend-radar-content-backend", workflow: "steam-description-refresh.yml", enabled: false,
    minute: 30, taipeiHours: [1, 7, 13, 19] },
  // Keep credential use in the existing Twitch runner; Nintendo code and data
  // remain in their own repository. This reuses the existing 30-minute tick.
  { id: "nintendo_daily", repo: "game-trend-radar-twitch-backend", workflow: "collect-nintendo.yml", enabled: false,
    minute: 30, taipeiHours: [8] },
  // Whether tonight's NS and NS2 games are on sale yet, the hours around the
  // eShops' midnights (the owner, 2026-12-22). No launch tonight: it ends at once.
  { id: "nintendo_watch", repo: "game-trend-radar-twitch-backend", workflow: "watch-nintendo-launches.yml", enabled: false,
    minute: 5, taipeiHours: [22, 23, 0, 1, 2, 3, 4] },
  // The site's own jobs run in this public repository; its code is read from its own.
  { id: "frontend_insights", repo: "game-trend-radar-twitch-backend", workflow: "radar-insights.yml", enabled: false, minute: 17 },
  // Maintenance runs. GitHub's own cron for them is best-effort (the hourly
  // storage sync fires every four to six hours), so they are dispatched here.
  // The watchdog reads GitHub and updates one alert issue. It also receives this
  // Worker's own token expiry date, the one credential no workflow can see.
  { id: "frontend_watchdog", repo: "game-trend-radar-twitch-backend", workflow: "radar-watchdog.yml", enabled: false, minute: 17,
    reportsSchedulerToken: true },
  // Releases unreferenced evidence pins older than three days, at most 200.
  { id: "storage_retention", repo: "game-trend-radar-backend", workflow: "storage-evidence-retention.yml", enabled: false,
    minute: 30, taipeiHours: [4] },
  // Archives finished Twitch days to releases, then drops verified ones from the site.
  { id: "twitch_archive", repo: "game-trend-radar-twitch-backend", workflow: "archive-twitch-history.yml", enabled: false,
    minute: 30, taipeiHours: [3] },
  // Each repository records its credentials' expiry dates (never their values)
  // for the watchdog's 14-day warning.
  { id: "credentials_backend", repo: "game-trend-radar-backend", workflow: "credential-expiry.yml", enabled: false,
    minute: 30, taipeiHours: [5] },
  { id: "credentials_twitch", repo: "game-trend-radar-twitch-backend", workflow: "credential-expiry.yml", enabled: false,
    minute: 30, taipeiHours: [5] },
  { id: "credentials_content", repo: "game-trend-radar-content-backend", workflow: "credential-expiry.yml", enabled: false,
    minute: 30, taipeiHours: [5] },
  // Data commits no longer deploy the site one by one (every deploy changes each
  // file's ETag, so browsers fetch all data again). This hourly deploy publishes
  // everything merged since; dispatch it by hand to publish a change at once.
  { id: "frontend_pages", repo: "game-trend-radar-twitch-backend", workflow: "pages-deploy.yml", enabled: false, minute: 30 },
].map((job) => Object.freeze({ ...job,
  ...(job.taipeiHours ? { taipeiHours: Object.freeze(job.taipeiHours) } : {}),
  ...(job.blockingWorkflows ? { blockingWorkflows: Object.freeze(job.blockingWorkflows) } : {}),
  ...(job.inputs ? { inputs: Object.freeze(job.inputs) } : {}),
})));

function clockEpoch(time) {
  const epoch = typeof time === "number" ? time : Date.parse(time);
  if (!Number.isFinite(epoch) || !Number.isFinite(new Date(epoch).getTime())) throw new WatchdogError("invalid_clock");
  return epoch;
}

function minuteSlot(time) {
  return new Date(Math.floor(clockEpoch(time) / 60_000) * 60_000).toISOString().replace(".000Z", "Z");
}

function taipeiDay(time) {
  return new Date(clockEpoch(time) + 8 * HOUR_MS).toISOString().slice(0, 10);
}

// Twitch is checked again at :15 and :30, after that minute's own jobs, so one
// failed :05 tick cannot lose an hour of live data (2026-11-26 00:05 Taipei
// dispatched nothing). checkAndDispatch's retry rule starts no second run.
export const TWITCH_RETRY_MINUTES = Object.freeze([15, 30]);

export function twitchRetry(time) {
  const epoch = clockEpoch(time);
  return TWITCH_RETRY_MINUTES.includes(new Date(epoch).getUTCMinutes())
    ? [{ job_id: "twitch", target_slot: hourSlot(epoch), retry: true }] : [];
}

// Official Followers (steam_catchup) is checked again at :15 of its 03:00–23:00
// hours, so one failed :00 tick cannot lose an hour's six requests (2026-11-26
// 15:00 Taipei dispatched nothing). It reuses that hour's :00 slot, which the
// backend accepts until the hour ends, and starts nothing when the slot already
// has a run of any result. Growth, due at 07:15/13:15/19:15, is checked first.
// Not exported: workerd accepts only functions and objects as module exports.
const CATCHUP_RETRY_MINUTE = 15;

export function catchupRetry(time) {
  const epoch = clockEpoch(time);
  const taipeiHour = new Date(epoch + 8 * HOUR_MS).getUTCHours();
  const { taipeiHours } = SCHEDULE_JOBS.find((job) => job.id === "steam_catchup");
  return new Date(epoch).getUTCMinutes() === CATCHUP_RETRY_MINUTE && taipeiHours.includes(taipeiHour)
    ? [{ job_id: "steam_catchup", target_slot: hourSlot(epoch), retry: true }] : [];
}

// The site's hourly deploy is checked again at :45 (2026-12-03 09:30 and 20:30
// Taipei started no deploy, so the site's data stayed an hour old). The
// recovery deploys under its own :45 slot.
const PAGES_RETRY_MINUTE = 45;

export function pagesRetry(time) {
  const epoch = clockEpoch(time);
  return new Date(epoch).getUTCMinutes() === PAGES_RETRY_MINUTE
    ? [{ job_id: "frontend_pages", target_slot: minuteSlot(epoch), retry: true }] : [];
}

// The :17 insights and watchdog are checked again at :45 too (2026-12-09
// 00:17 Taipei dispatched no insights). Only a :17 that started nothing is
// recovered, once, under its own :45 slot; a failed run is left to its alerts.
const HOURLY_RETRY_JOBS = Object.freeze(["frontend_insights", "frontend_watchdog"]);

export function hourlyRetry(time) {
  const epoch = clockEpoch(time);
  return new Date(epoch).getUTCMinutes() === PAGES_RETRY_MINUTE
    ? HOURLY_RETRY_JOBS.map((job_id) => ({ job_id, target_slot: minuteSlot(epoch), retry: true })) : [];
}

export function scheduledJobs(time) {
  const epoch = clockEpoch(time);
  const minute = new Date(epoch).getUTCMinutes();
  const taipeiHour = new Date(epoch + 8 * HOUR_MS).getUTCHours();
  return SCHEDULE_JOBS.filter((job) => job.minute === minute &&
    (!job.taipeiHours || job.taipeiHours.includes(taipeiHour)))
    .map((job) => ({ job_id: job.id, target_slot: job.id === "twitch" ? hourSlot(epoch) : minuteSlot(epoch) }));
}

function enabledJobIds(env) {
  const value = env.RADAR_ENABLED_JOBS ?? "";
  if (typeof value !== "string") throw new WatchdogError("invalid_enabled_jobs");
  const ids = value.trim() ? value.split(",").map((id) => id.trim()) : [];
  if (new Set(ids).size !== ids.length || ids.some((id) =>
    !SCHEDULE_JOBS.some((job) => job.id === id && !job.enabled))) {
    throw new WatchdogError("invalid_enabled_jobs");
  }
  return new Set(["twitch", ...ids]);
}

function schedulerConfig(env) {
  const settings = config(env);
  if (settings.owner !== "danielet087" || settings.repo !== "game-trend-radar-twitch-backend" ||
      settings.frontendRepo !== "game-trend-radar" || settings.workflow !== "369223512" || settings.branch !== "main") {
    throw new WatchdogError("destination_not_allowed");
  }
  return settings;
}

function settingsForJob(settings, job) {
  return { ...settings, repo: job.repo, workflow: job.workflow };
}

function safeReason(error) {
  return error instanceof WatchdogError ? error.code : "unexpected_failure";
}

function namedForSlot(run, slot) {
  return typeof run.display_title === "string" &&
    run.display_title.split(/\s*[|·]\s*/).includes(`slot=${slot}`);
}

function dailySuccessCandidates(job, runs, slot, now) {
  const day = taipeiDay(slot);
  return runs.filter((run) => {
    if (run.status !== "completed" || run.conclusion !== "success") return false;
    const created = timestamp(run.created_at), completed = timestamp(run.updated_at);
    if (created > now + CLOCK_TOLERANCE_MS || completed > now + CLOCK_TOLERANCE_MS || completed < created) {
      throw new WatchdogError("github_run_invalid_completion_time");
    }
    if (taipeiDay(created) !== day || taipeiDay(completed) !== day) return false;
    const scheduled = job.taipeiHours.some((hour) => namedForSlot(run,
      new Date(`${day}T${String(hour).padStart(2, "0")}:${String(job.minute).padStart(2, "0")}:00+08:00`)
        .toISOString().replace(".000Z", "Z")));
    // Daily discovery's manual runs can advance one batch with refresh_today=false;
    // their successful conclusion does not prove today's daily refresh completed.
    const manualGrowth = job.id === "steam_growth" && typeof run.display_title === "string" &&
      run.display_title.split(/\s*[|·]\s*/).includes("slot=manual");
    return scheduled || manualGrowth;
  });
}

// Notification suppression can make a workflow green while its collector
// failed. Always inspect a run's actual jobs before treating it as a success.
async function runJobs(fetchImpl, settings, run) {
  const response = await request(fetchImpl,
    `${API_ROOT}/repos/${settings.owner}/${settings.repo}/actions/runs/${run.id}/jobs?per_page=100`,
    apiOptions(settings.token), "github_jobs");
  const result = await readJson(response, "github_jobs");
  if (!result || !Number.isInteger(result.total_count) || result.total_count < 1 ||
      !Array.isArray(result.jobs) || result.jobs.length !== result.total_count) {
    throw new WatchdogError("github_jobs_invalid_shape");
  }
  return result.jobs;
}

function jobsSucceeded(jobs) {
  return jobs.every((entry) => entry.status === "completed" &&
    ["success", "skipped"].includes(entry.conclusion) &&
    !(entry.steps || []).some((step) => ["failure", "timed_out"].includes(step.conclusion)));
}

async function validatedDailySuccess(job, runs, settings, slot, fetchImpl, now) {
  for (const run of dailySuccessCandidates(job, runs, slot, now)) {
    // A six-hour retry is suppressed only by a run whose jobs all succeeded.
    const jobs = await runJobs(fetchImpl, settings, run);
    if (!jobsSucceeded(jobs)) continue;
    if (!job.completionStep) return run;
    // Growth additionally requires acknowledged complete coverage, even when
    // the collector successfully persisted a partial/429 cooldown report.
    if (jobs.some((entry) => Array.isArray(entry.steps) && entry.steps.some((step) =>
      step.name === job.completionStep && step.status === "completed" && step.conclusion === "success"))) return run;
  }
  return null;
}

// GitHub reports a personal access token's expiry on every API response as
// "2026-12-01 00:00:00 UTC" or with a numeric offset; no header means none.
export function tokenExpiryTimestamp(value) {
  const match = /^(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(?:\.\d+)?\s*(UTC|Z|[+-]\d\d:?\d\d)?$/.exec(String(value ?? "").trim());
  if (!match) return null;
  let zone = match[3] || "Z";
  if (zone === "UTC") zone = "Z";
  else if (zone !== "Z" && !zone.includes(":")) zone = `${zone.slice(0, 3)}:${zone.slice(3)}`;
  const epoch = Date.parse(`${match[1]}T${match[2]}${zone}`);
  return Number.isFinite(epoch) ? new Date(epoch).toISOString().replace(".000Z", "Z") : null;
}

// Only this date, "none" or "unknown" leaves the Worker; never the token. A
// failed lookup must not stop the watchdog dispatch it accompanies.
async function schedulerTokenExpiry(fetchImpl, settings) {
  let response;
  try {
    // rate_limit does not count against the token's API quota.
    response = await request(fetchImpl, `${API_ROOT}/rate_limit`, apiOptions(settings.token), "github_rate_limit");
  } catch {
    return "unknown";
  }
  const header = response.headers.get("github-authentication-token-expiration");
  try { await response.body?.cancel(); } catch { /* nothing to release */ }
  if (header === null || !header.trim()) return "none";
  return tokenExpiryTimestamp(header) ?? "unknown";
}

// These maps close duplicate delivery races within one Worker isolate only.
// Durable protection remains the workflow's concurrency-held slot guard.
const inflightJobs = new Set();
const attemptedSlots = new Map();
const SLOT_MEMORY_MS = 48 * HOUR_MS;

async function checkAdditionalJob(job, settings, slot, fetchImpl, now, retry = false) {
  const base = { job_id: job.id, target_slot: slot };
  const key = `${job.id}:${slot}`;
  for (const [oldKey, attemptedAt] of attemptedSlots) {
    if (now - attemptedAt > SLOT_MEMORY_MS) attemptedSlots.delete(oldKey);
  }
  // A retry (Followers at :15) that comes ten minutes or more after this
  // isolate's own attempt lets GitHub's run history decide: by then it lists any
  // run that attempt created, and the slot check below starts no second one.
  const attemptedAt = attemptedSlots.get(key);
  if (attemptedAt !== undefined && !(retry && now - attemptedAt >= COOLDOWN_MS)) {
    return { ...base, action: "wait", reason: "slot_dispatch_attempted" };
  }
  if (inflightJobs.has(job.id)) return { ...base, action: "wait", reason: "controller_check_active" };
  inflightJobs.add(job.id);
  try {
    const jobSettings = settingsForJob(settings, job);
    const dailyRuns = job.oncePerDay ? await recentRuns(fetchImpl, jobSettings, slot, true) : null;
    if (dailyRuns) {
      const success = await validatedDailySuccess(job, dailyRuns, jobSettings, slot, fetchImpl, now);
      if (success) return { ...base, action: "skip", reason: "day_already_completed", run_id: success.id };
    }
    // GitHub concurrency retains just one pending run per group. Inspect known
    // group peers before dispatch so a new hourly run does not replace a pending
    // growth run. Catchup also waits for daily discovery to finish updating data.
    const blockingChecks = await Promise.allSettled([job.workflow, ...(job.blockingWorkflows || [])].map(async (workflow) => {
      // A retry at :15 otherwise collides with the :00 catchup on every attempt.
      // Growth shares its GitHub concurrency group: queue behind a running
      // catchup, but never replace a queued/waiting peer. Later hourly catchups
      // already wait for queued growth. The original 01:15 behavior is unchanged.
      const queueBehindCatchup = job.id === "steam_growth" && workflow === "steam-official-daily-catchup-250.yml" &&
        new Date(timestamp(slot) + 8 * HOUR_MS).getUTCHours() !== 1;
      return { workflow, active: await activeRun(fetchImpl, { ...jobSettings, workflow }, queueBehindCatchup) };
    }));
    const failedCheck = blockingChecks.find((result) => result.status === "rejected");
    if (failedCheck) throw failedCheck.reason;
    const activeCheck = blockingChecks.find((result) => result.value.active);
    if (activeCheck) return { ...base, action: "wait", reason: "workflow_active",
      run_id: activeCheck.value.active.id, blocking_workflow: activeCheck.value.workflow };
    const runs = dailyRuns || await recentRuns(fetchImpl, jobSettings, slot);
    const justStarted = runs.find((run) => run.status !== "completed");
    if (justStarted) return { ...base, action: "wait", reason: "workflow_active", run_id: justStarted.id };
    const matching = runs.filter((run) => namedForSlot(run, slot));
    if (matching.length) {
      const success = !job.oncePerDay && matching.find((run) => run.conclusion === "success");
      return { ...base, action: "skip", reason: success ? "slot_completed" : "slot_already_attempted",
        run_id: (success || matching[0]).id };
    }
    const reported = job.reportsSchedulerToken
      ? { scheduler_token_expires_at: await schedulerTokenExpiry(fetchImpl, jobSettings) } : {};
    // Mark before POST: a timeout can mean GitHub accepted the dispatch but its
    // response was lost. Do not blindly repeat a daily progress reset.
    attemptedSlots.set(key, now);
    const created = await dispatchWorkflow(fetchImpl, jobSettings, "main",
      { ...job.inputs, ...reported, target_slot: slot, trigger_source: "cloudflare" });
    return { ...base, action: "dispatch", reason: "scheduled_slot_due", ...created };
  } finally {
    inflightJobs.delete(job.id);
  }
}

// The :45 recovery deploys once when no deploy created since this hour's :30
// succeeded and none is queued or running: the :30 dispatch started nothing,
// or its deploy failed. A code push deploying after :30 counts as the deploy.
async function checkPagesRecovery(job, settings, slot, fetchImpl, now) {
  const base = { job_id: job.id, target_slot: slot, retry: true };
  const due = timestamp(slot) - (PAGES_RETRY_MINUTE - job.minute) * 60_000;
  const key = `${job.id}:${slot}`;
  if (attemptedSlots.has(key)) return { ...base, action: "wait", reason: "slot_dispatch_attempted" };
  if (inflightJobs.has(job.id)) return { ...base, action: "wait", reason: "controller_check_active" };
  inflightJobs.add(job.id);
  try {
    const jobSettings = settingsForJob(settings, job);
    const active = await activeRun(fetchImpl, jobSettings);
    if (active) return { ...base, action: "wait", reason: "workflow_active", run_id: active.id };
    const runs = await recentRuns(fetchImpl, jobSettings, slot);
    const justStarted = runs.find((run) => run.status !== "completed");
    if (justStarted) return { ...base, action: "wait", reason: "workflow_active", run_id: justStarted.id };
    const sinceDue = runs.filter((run) => timestamp(run.created_at) >= due);
    const deployed = sinceDue.find((run) => run.conclusion === "success");
    if (deployed) return { ...base, action: "skip", reason: "deployed_since_slot", run_id: deployed.id };
    const recovered = runs.find((run) => namedForSlot(run, slot));
    if (recovered) return { ...base, action: "skip", reason: "slot_already_attempted", run_id: recovered.id };
    attemptedSlots.set(key, now);
    const created = await dispatchWorkflow(fetchImpl, jobSettings, "main", { target_slot: slot, trigger_source: "cloudflare" });
    return { ...base, action: "dispatch", reason: sinceDue.length ? "deploy_failed_since_slot" : "no_deploy_since_slot",
      ...created };
  } finally {
    inflightJobs.delete(job.id);
  }
}

// The :45 recovery of a :17 job dispatches once when nothing was created
// since this hour's :17 (any result counts: the tick did dispatch) and no run
// is queued or running.
async function checkMissedDispatch(job, settings, slot, fetchImpl, now) {
  const base = { job_id: job.id, target_slot: slot, retry: true };
  const due = timestamp(slot) - (PAGES_RETRY_MINUTE - job.minute) * 60_000;
  const key = `${job.id}:${slot}`;
  if (attemptedSlots.has(key)) return { ...base, action: "wait", reason: "slot_dispatch_attempted" };
  if (inflightJobs.has(job.id)) return { ...base, action: "wait", reason: "controller_check_active" };
  inflightJobs.add(job.id);
  try {
    const jobSettings = settingsForJob(settings, job);
    const active = await activeRun(fetchImpl, jobSettings);
    if (active) return { ...base, action: "wait", reason: "workflow_active", run_id: active.id };
    const runs = await recentRuns(fetchImpl, jobSettings, slot);
    const justStarted = runs.find((run) => run.status !== "completed");
    if (justStarted) return { ...base, action: "wait", reason: "workflow_active", run_id: justStarted.id };
    const sinceDue = runs.find((run) => timestamp(run.created_at) >= due);
    if (sinceDue) return { ...base, action: "skip", reason: "dispatched_since_slot", run_id: sinceDue.id };
    const reported = job.reportsSchedulerToken
      ? { scheduler_token_expires_at: await schedulerTokenExpiry(fetchImpl, jobSettings) } : {};
    attemptedSlots.set(key, now);
    const created = await dispatchWorkflow(fetchImpl, jobSettings, "main",
      { ...reported, target_slot: slot, trigger_source: "cloudflare" });
    return { ...base, action: "dispatch", reason: "no_run_since_slot", ...created };
  } finally {
    inflightJobs.delete(job.id);
  }
}

// retryTwitch / retryCatchup / retryPages / retryHourly: the :15/:30 Twitch,
// :15 Followers, :45 deploy and :45 insights/watchdog recoveries (on in
// production; the tests of the other jobs leave them out so they see only
// their own tick).
export async function checkScheduledJobs(env, {
  now = Date.now(), scheduledTime = now, fetchImpl = fetch, retryTwitch = true, retryCatchup = true, retryPages = true,
  retryHourly = true,
} = {}) {
  const epoch = clockEpoch(now);
  const scheduledEpoch = clockEpoch(scheduledTime);
  if (scheduledEpoch > epoch + CLOCK_TOLERANCE_MS) {
    return [{ action: "blocked", reason: "future_cron_delivery" }];
  }
  if (scheduledEpoch > epoch) return [{ action: "wait", reason: "before_scheduled_slot" }];
  // Select only the original Cron minute's jobs, even when delivery is a little
  // late. Hourly observations cannot cross an hour; daily tasks cannot cross
  // their Taiwan date. Preserve the original due instant in workflow inputs.
  const due = [...scheduledJobs(scheduledEpoch), ...(retryTwitch ? twitchRetry(scheduledEpoch) : []),
    ...(retryCatchup ? catchupRetry(scheduledEpoch) : []), ...(retryPages ? pagesRetry(scheduledEpoch) : []),
    ...(retryHourly ? hourlyRetry(scheduledEpoch) : [])];
  if (!due.length) return [{ action: "skip", reason: "no_job_due" }];
  const enabled = enabledJobIds(env);
  let settings;
  try { settings = schedulerConfig(env); }
  catch (error) {
    return due.map((item) => ({ ...item, action: enabled.has(item.job_id) ? "blocked" : "skip",
      reason: enabled.has(item.job_id) ? safeReason(error) : "job_staged" }));
  }
  // Isolate failures: an inaccessible Steam or frontend repo cannot disable the
  // working Twitch monitor. Every network request retains timeout/redirect rules.
  const checkDue = async ({ job_id, target_slot, retry }) => {
    if (!enabled.has(job_id)) return { job_id, target_slot, action: "skip", reason: "job_staged" };
    const hourly = ["twitch", "steam_catchup", "nintendo_watch", "frontend_insights", "frontend_watchdog", "frontend_pages"].includes(job_id);
    if (hourly ? hourSlot(epoch) !== hourSlot(scheduledEpoch) : taipeiDay(epoch) !== taipeiDay(scheduledEpoch)) {
      return { job_id, target_slot, action: "skip", reason: "stale_cron_delivery" };
    }
    try {
      if (job_id === "twitch") {
        return { job_id, ...await checkAndDispatch(env, { now: epoch, fetchImpl, retry: retry === true }),
          ...(retry ? { retry: true } : {}) };
      }
      const job = SCHEDULE_JOBS.find((item) => item.id === job_id);
      if (job_id === "frontend_pages" && retry === true) return await checkPagesRecovery(job, settings, target_slot, fetchImpl, epoch);
      if (HOURLY_RETRY_JOBS.includes(job_id) && retry === true) {
        return await checkMissedDispatch(job, settings, target_slot, fetchImpl, epoch);
      }
      const result = await checkAdditionalJob(job, settings, target_slot, fetchImpl, epoch, retry === true);
      return retry ? { ...result, retry: true } : result;
    } catch (error) {
      return { job_id, target_slot, action: "blocked", reason: safeReason(error) };
    }
  };
  // Daily retry slots (:00) and growth (:15) share their minute with Followers
  // catchup (hourly at :00, its recovery at :15). Check them first so catchup
  // cannot race their state refresh before GitHub exposes the run.
  const first = { steam_daily: ["daily_refresh_priority", "steam-two-phase.yml"],
    steam_growth: ["growth_priority", "steam-public-growth.yml"] };
  const firstDue = due.find((item) => first[item.job_id] && enabled.has(item.job_id));
  if (!firstDue) return Promise.all(due.map(checkDue));
  const firstResult = checkDue(firstDue);
  const [reason, blockingWorkflow] = first[firstDue.job_id];
  // Only catchup waits for that decision; the tick's other jobs run alongside.
  return Promise.all([firstResult, ...due.filter((item) => item !== firstDue).map((item) =>
    item.job_id !== "steam_catchup" ? checkDue(item) : firstResult.then((result) => result.action === "skip"
      ? checkDue(item) : { ...item, action: "wait", reason, blocking_workflow: blockingWorkflow }))]);
}

export async function probeSchedulerPermissions(env, { fetchImpl = fetch } = {}) {
  // Explicit, read-only preflight. Never infer Actions write access from GET:
  // only a real approved dispatch can establish that permission conclusively.
  const settings = schedulerConfig(env);
  return Promise.all(SCHEDULE_JOBS.map(async (job) => {
    try {
      const response = await request(fetchImpl,
        `${API_ROOT}/repos/${settings.owner}/${job.repo}/actions/workflows/${job.workflow}`,
        apiOptions(settings.token), "github_workflow");
      const workflow = await readJson(response, "github_workflow");
      if (!workflow || !Number.isSafeInteger(workflow.id) || workflow.id <= 0 ||
          typeof workflow.path !== "string" || workflow.state !== "active") {
        throw new WatchdogError("github_workflow_not_ready");
      }
      const expectedPath = job.id === "twitch" ? ".github/workflows/collect.yml" : `.github/workflows/${job.workflow}`;
      if (workflow.path !== expectedPath) throw new WatchdogError("github_workflow_path_mismatch");
      return { job_id: job.id, repo: job.repo, workflow: job.workflow,
        action: "readable", reason: "actions_write_unverified" };
    } catch (error) {
      return { job_id: job.id, repo: job.repo, workflow: job.workflow, action: "blocked", reason: safeReason(error) };
    }
  }));
}

// Every tick's decisions go to the SCHEDULER_LOG database (D1
// radar-scheduler-log, 2026-12-04) for 30 days: each due job, what was decided
// and why, and the run GitHub created. A missing run can then be told apart:
// no row (the tick never ran), a row without a dispatch (its reason), or a
// dispatch whose run GitHub never kept. Rows hold only these codes, slots and
// run IDs, as the log lines do. Recording never changes a decision.
const LOG_DAYS = 30;
const DECISION_FIELDS = ["job_id", "target_slot", "action", "reason", "run_id", "retry"];

export async function recordDecisions(db, { now, scheduledTime, results }) {
  if (!db) return false;
  const at = new Date(now).toISOString();
  const scheduled = new Date(scheduledTime).toISOString();
  const text = (value) => typeof value === "string" ? value : null;
  const statements = [
    db.prepare("CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, " +
      "scheduled TEXT NOT NULL, job_id TEXT, target_slot TEXT, action TEXT NOT NULL, reason TEXT, run_id INTEGER, " +
      "retry INTEGER NOT NULL DEFAULT 0, detail TEXT)"),
    ...results.map((result) => {
      const runId = Number(result.run_id);
      const detail = Object.fromEntries(Object.entries(result).filter(([key]) => !DECISION_FIELDS.includes(key)));
      return db.prepare("INSERT INTO decisions (at, scheduled, job_id, target_slot, action, reason, run_id, retry, detail) " +
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)").bind(at, scheduled, text(result.job_id), text(result.target_slot),
        text(result.action) ?? "unknown", text(result.reason), Number.isSafeInteger(runId) && runId > 0 ? runId : null,
        result.retry === true ? 1 : 0, Object.keys(detail).length ? JSON.stringify(detail) : null);
    }),
    db.prepare("DELETE FROM decisions WHERE at < ?").bind(new Date(now - LOG_DAYS * 24 * HOUR_MS).toISOString()),
  ];
  await db.batch(statements);
  return true;
}

export default {
  async scheduled(controller, env, _ctx) {
    const now = Date.now();
    const scheduledTime = controller?.scheduledTime ?? now;
    let results;
    try {
      results = await checkScheduledJobs(env, { now, scheduledTime });
    } catch (error) {
      results = [{ action: "blocked", reason: safeReason(error) }];
    }
    for (const result of results) {
      // Do not log fetch errors, response bodies, headers, tokens or environment values.
      const output = JSON.stringify({ component: "radar_scheduler", ...result });
      if (result.action === "blocked") console.error(output);
      else console.log(output);
    }
    try {
      await recordDecisions(env.SCHEDULER_LOG, { now, scheduledTime, results });
    } catch {
      console.error(JSON.stringify({ component: "radar_scheduler", action: "record_failed" }));
    }
    if (results.some((result) => result.action === "blocked")) throw new Error("scheduler_job_blocked");
    return results;
  },
  fetch() {
    // Even if a route is accidentally enabled, HTTP traffic cannot trigger a job.
    return new Response("Not found", { status: 404 });
  },
};
