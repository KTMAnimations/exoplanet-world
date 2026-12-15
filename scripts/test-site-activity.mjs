import test from "node:test";
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { mkdtemp, readFile, readdir, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PGlite } from "@electric-sql/pglite";
import { track, followJob, observeJobs, setActivityEnabled } from "../src/lib/activity-client.ts";
import { pageEvent } from "../src/lib/activity-events.ts";
import { activityDirectory, appendActivity, dayKey, expireActivity, firstDay, parseActivity } from "../src/lib/activity-log.ts";
import { browserReport, readEvents, accountReport } from "./activity-summary.mjs";

const visitor = randomUUID();

test("activity allows fixed labels and hashes visitor tokens, without URLs or account data", () => {
  const valid = { event: "view_home", visitor };
  assert.equal(pageEvent("/observations/private-id"), "view_workspace");
  assert.equal(pageEvent("/observations/new/archive"), "view_new");
  assert.equal(pageEvent("/gallery/private-id"), "view_gallery");
  assert.equal(pageEvent("/unknown-path"), "view_other");
  assert.match(parseActivity(valid).browser, /^[a-f0-9]{32}$/);
  for (const invalid of [null, [], { ...valid, visitor: "192.0.2.4" }, { ...valid, id: visitor },
    { ...valid, event: "https://example.test" }, { ...valid, ip: "127.0.0.1" }, { ...valid, event: "constructor" }]) {
    assert.equal(parseActivity(invalid), null);
  }
});

test("private files stay bounded and only expired activity is removed", async t => {
  const root = await mkdtemp(join(tmpdir(), "activity-"));
  const env = process.env;
  process.env = { ...env, EXOPLANET_WORLD_DATA_ROOT: root };
  t.after(async () => { process.env = env; await rm(root, { recursive: true }); });
  const record = parseActivity({ event: "archive", visitor });
  const now = Date.now();
  t.mock.method(Date, "now", () => now);
  for (let i = 1; i <= 90; i++) assert.equal(await appendActivity(record), true);
  assert.equal(await appendActivity(record), false);
  const file = join(activityDirectory(), dayKey(now) + ".jsonl");
  assert.equal((await stat(file)).mode & 0o777, 0o600);
  assert.equal((await readFile(file, "utf8")).includes(visitor), false);
  await writeFile(join(activityDirectory(), firstDay(now, 31) + ".jsonl"), "expired");
  await writeFile(join(activityDirectory(), "unrelated"), "keep");
  await expireActivity();
  assert.deepEqual((await readdir(activityDirectory())).sort(), [dayKey(now) + ".jsonl", "unrelated"]);
  assert.equal((await readEvents(now)).events.length, 90);
});

test("browser events leave out cookies, respect privacy choices and ignore existing jobs and repeated status reads", t => {
  const sent = [], values = new Map();
  const browser = { globalPrivacyControl: true };
  for (const [key, value] of Object.entries({
    navigator: browser, fetch: async (_, options) => { sent.push(options); },
    localStorage: { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v), removeItem: k => values.delete(k) },
  })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { value, configurable: true });
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }
  track("view_home");
  browser.globalPrivacyControl = false;
  browser.doNotTrack = "1";
  track("view_home");
  browser.doNotTrack = "0";
  setActivityEnabled(false);
  track("view_home");
  setActivityEnabled(true);
  const job = { id: "private-job", state: "succeeded", submission: null };
  observeJobs([job]);
  assert.equal(sent.length, 0);
  track("view_new");
  followJob(job.id, "input");
  job.state = "ready";
  observeJobs([job]); observeJobs([job]);
  followJob(job.id, "run");
  job.state = "failed";
  observeJobs([job]); observeJobs([job]);
  followJob(job.id, "run");
  job.state = "succeeded";
  observeJobs([job]);
  followJob(job.id, "submission", "previous");
  job.submission = { state: "failed", attemptId: "previous" };
  observeJobs([job]);
  job.submission = { state: "uncertain", attemptId: "current" };
  observeJobs([job]); observeJobs([job]);
  job.submission.state = "submitted";
  observeJobs([job]); observeJobs([job]);
  assert.ok(sent.every(item => item.credentials === "omit" && !item.body.includes(job.id)));
  const events = sent.map(item => JSON.parse(item.body));
  assert.equal(new Set(events.map(item => item.visitor)).size, 1);
  assert.deepEqual(events.map(item => item.event), ["view_new", "review", "reduction_error", "result", "unconfirmed", "confirmed"]);
});

test("the ordered funnel separates inactivity, failures, recovery, repeat views, returning visitors and date ranges", () => {
  const now = Date.UTC(2026, 11, 15, 12);
  const rows = [];
  const add = (browser, age, ...events) => events.forEach((event, index) => rows.push({ browser, at: now - age * 3600000 + index * 5000, event }));
  add("one", 30, "view_home", "view_home", "view_new", "options", "archive", "archive_error", "archive", "review", "run_local", "result", "submit", "send", "confirmed");
  add("one", 1, "view_workspace");
  add("two", 25, "view_new", "options", "upload", "upload_error");
  add("three", 1, "view_home", "view_new");
  add("four", 2, "view_workspace", "submit", "confirmed");
  add("old", 200, "view_home");
  const d = browserReport(rows, now, 7);
  assert.equal(d.views, 8);
  assert.equal(d.daily.at(-1).count, 3);
  assert.deepEqual(d.funnel.map(s => s.reached), [4,3,2,2,1,1,1,1,1,1]);
  assert.equal(d.funnel[3].idle, 1);
  assert.equal(d.funnel[1].idle, 0);
  assert.equal(d.errors.find(s => s.label === "Archive import error").advanced, 1);
  assert.equal(d.errors.find(s => s.label === "Upload or browser storage error").advanced, 0);
  assert.equal(browserReport(rows, now, 1).funnel[0].reached, 3);
  assert.equal(browserReport([], now, 30).funnel[0].reached, 0);
  assert.equal(JSON.stringify(d).includes('"one"'), false);
});

test("saved work, new accounts and later confirmed retries use separate cohorts", async t => {
  const db = new PGlite();
  t.after(() => db.close());
  await db.exec(`CREATE TABLE users (id int, created_at timestamptz);
    CREATE TABLE jobs (id int, user_id int, state text, submission jsonb, progress int, created_at timestamptz);
    CREATE TABLE submission_attempts (job_id int, result text, created_at timestamptz);
    INSERT INTO users VALUES (1,now()), (2, now()-interval '60 days'), (3,now());
    INSERT INTO jobs VALUES (1,1,'succeeded','{"state":"submitted"}',100,now()),(2,2,'failed',null,5,now()),(3,2,'succeeded',null,100,now());
    INSERT INTO submission_attempts VALUES (1,'setup_mismatch',now()-interval '3 minutes'),(1,'submitted',now());`);
  const d = await accountReport(db, Date.now()+1000, 7);
  assert.deepEqual([d.accounts,d.signups,d.activated,d.contributed,d.saved,d.owners,d.submitted,d.inspection,d.unsent], [3,2,1,1,3,2,1,1,1]);
  assert.equal(d.attempts.find(r => r.result === "setup_mismatch").recovered, 1);
});
