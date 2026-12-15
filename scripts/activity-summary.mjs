import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { activityDirectory, firstDay, dayKey } from "../src/lib/activity-log.ts";
import { activityEvents } from "../src/lib/activity-events.ts";

export const stages = [
  ["Visited site", ...activityEvents.filter(event => event.startsWith("view_"))],
  ["Opened New reduction", "view_new"],
  ["Reached data selection", "options"],
  ["Tried an upload or import", "upload", "archive"],
  ["Data ready for review", "review"],
  ["Tried to run EXOTIC", "run_local", "run_server"],
  ["Produced a result", "result"],
  ["Chose Submit", "submit"],
  ["Requested submission", "send"],
  ["Received confirmation", "confirmed"],
];

const issues = [
  ["Sign-in error", "sign_in_error", "signed_in"],
  ["Invalid or unreadable file", "invalid_file", "review"],
  ["Upload or browser storage error", "upload_error", "review"],
  ["Archive import error", "archive_error", "review"],
  ["Inspection error", "inspection_error", "review"],
  ["Review blocked a run", "review_blocked", "run_local", "run_server"],
  ["EXOTIC did not start", "start_error", "result"],
  ["Reduction failed", "reduction_error", "result"],
  ["AAVSO reconnection required", "connect_required", "send"],
  ["Submission preparation error", "prepare_error", "send"],
  ["Submission failed", "submission_error", "confirmed"],
  ["Submission unconfirmed", "unconfirmed", "confirmed"],
];
const sources = [
  ["Opened site home", "view_home"], ["Viewed guides", "view_guides"], ["Opened gallery", "view_gallery"],
  ["Tried signing in", "sign_in"], ["Signed in or already connected", "signed_in"],
  ["Opened archive", "browse"], ["Clicked Request from NASA", "nasa"], ["Chose ZIP or report", "zip_choice"],
  ["Tried a file", "upload"], ["Tried an archive import", "archive"], ["Tried a local run", "run_local"],
  ["Tried a server run", "run_server"], ["Stopped a run", "stopped"], ["Chose Submit", "submit"], ["Received confirmation", "confirmed"],
];

export async function readEvents(now) {
  const events = [];
  const directory = activityDirectory();
  let incomplete = false;
  for (let day = 30; day > 0; day--) {
    const date = firstDay(now, day);
    let text;
    try { text = await readFile(join(directory, date + ".jsonl"), "utf8"); }
    catch (error) { if (error.code === "ENOENT") continue; throw error; }
    if (text.length >= 8 * 1024 * 1024) incomplete = true;
    for (const line of text.split("\n")) {
      if (!line) continue;
      try {
        const row = JSON.parse(line);
        if (typeof row.at === "number" && row.at <= now && dayKey(row.at) === date &&
          /^[a-f0-9]{32}$/.test(row.browser) && activityEvents.includes(row.event)) events.push(row);
      } catch { incomplete = true; }
    }
  }
  return { events, incomplete };
}

export function browserReport(events, now, days) {
  const cutoff = Date.parse(firstDay(now, days));
  const byBrowser = new Map();
  const daily = new Map();
  for (let i = days; i; i--) daily.set(firstDay(now, i), new Set());
  let views = 0;
  for (const row of events) {
    if (row.at < cutoff || row.at > now) continue;
    if (!byBrowser.has(row.browser)) byBrowser.set(row.browser, []);
    byBrowser.get(row.browser).push(row);
    if (row.event.startsWith("view_")) {
      views++;
      daily.get(dayKey(row.at)).add(row.browser);
    }
  }
  const funnel = stages.map(([label]) => ({ label, reached: 0, idle: 0 }));
  const errors = issues.map(([label]) => ({ label, seen: 0, advanced: 0 }));
  const actions = sources.map(([label]) => ({ label, seen: 0 }));
  for (const rows of byBrowser.values()) {
    rows.sort((a, b) => a.at - b.at);
    // Concurrent requests from one render can arrive in either order.
    let cursor = -Infinity, last = -1;
    for (const [i, [, ...labels]] of stages.entries()) {
      const row = rows.find(r => r.at >= cursor - 3000 && labels.includes(r.event));
      if (!row) break;
      cursor = Math.max(cursor, row.at);
      funnel[i].reached++;
      last = i;
    }
    if (last >= 0 && last < stages.length - 1 && rows.at(-1).at <= now - 86400000) funnel[last].idle++;
    for (const [i, [, problem, ...recovery]] of issues.entries()) {
      const first = rows.find(r => r.event === problem);
      if (!first) continue;
      errors[i].seen++;
      if (rows.some(r => recovery.includes(r.event) && r.at > first.at)) errors[i].advanced++;
    }
    for (const [i, [, label]] of sources.entries()) if (rows.some(r => r.event === label)) actions[i].seen++;
  }
  return { views, funnel, errors, actions, daily: [...daily].map(([date, visitors]) => ({ date, count: visitors.size })) };
}

// All dates use UTC calendar days, including today. The job cohort and the
// attempts in the period answer different questions and have separate totals.
export async function accountReport(db, now, days) {
  const from = firstDay(now, days) + "T00:00:00Z";
  const until = new Date(now).toISOString();
  const { rows: [summary] } = await db.query(`
    WITH cohort AS (
      SELECT j.user_id, j.state, j.progress, j.submission->>'state' AS outcome,
        EXISTS (SELECT 1 FROM submission_attempts a WHERE a.job_id = j.id) AS attempted
      FROM jobs j WHERE j.created_at BETWEEN $1 AND $2
    ), newcomers AS (
      SELECT id FROM users WHERE created_at BETWEEN $1 AND $2
    )
    SELECT (SELECT count(*)::int FROM users) AS accounts,
      (SELECT count(*)::int FROM newcomers) AS signups,
      count(DISTINCT user_id) FILTER (WHERE user_id IN (SELECT id FROM newcomers))::int AS activated,
      count(DISTINCT user_id) FILTER (WHERE user_id IN (SELECT id FROM newcomers) AND outcome = 'submitted')::int AS contributed,
      count(*)::int AS saved, count(DISTINCT user_id)::int AS owners,
      count(DISTINCT user_id) FILTER (WHERE outcome='submitted')::int AS submitters,
      count(*) FILTER (WHERE state = 'ready')::int AS ready,
      count(*) FILTER (WHERE state = 'failed' AND progress < 19)::int AS inspection,
      count(*) FILTER (WHERE state = 'failed' AND progress >= 19)::int AS failed,
      count(*) FILTER (WHERE state = 'cancelled')::int AS stopped,
      count(*) FILTER (WHERE state = 'succeeded' AND outcome IS NULL AND NOT attempted)::int AS unsent,
      count(*) FILTER (WHERE state = 'succeeded' AND (outcome='failed' OR (outcome IS NULL AND attempted)))::int AS rejected,
      count(*) FILTER (WHERE outcome='uncertain')::int AS uncertain,
      count(*) FILTER (WHERE outcome='submitted')::int AS submitted,
      count(*) FILTER (WHERE outcome='removed')::int AS withdrawn
    FROM cohort`, [from, until]);
  const { rows: attempts } = await db.query(`
    SELECT a.result, count(*)::int AS total, count(DISTINCT a.job_id)::int AS jobs,
      count(DISTINCT a.job_id) FILTER (WHERE EXISTS (
        SELECT 1 FROM submission_attempts later WHERE later.job_id=a.job_id
        AND later.result='submitted' AND later.created_at>a.created_at AND later.created_at <= $2
      ))::int AS recovered
    FROM submission_attempts a WHERE a.created_at BETWEEN $1 AND $2
    GROUP BY a.result ORDER BY total DESC, a.result`, [from, until]);
  return { ...summary, attempts };
}
