# Site activity

Double-click `scripts/refresh-activity.command` on the operator Mac to refresh and open the private dashboard. From a terminal, `node scripts/site-activity.mjs --open` does the same. Omit `--open` to write just `runtime/site-activity.html`. The snapshot is local. Refreshing the browser tab reopens the same snapshot.

## Reading the report

Today, 7 days and 30 days use UTC calendar days, including today. The overview shows all accounts and the progress of new accounts. Saved reductions are grouped by creation date and show their current status, including later submissions. Deleted jobs and work never saved to the server are missing from this history.

Visitor steps count distinct browsers that reached consecutive milestones in the selected period. A three-second allowance covers events delivered out of order. The same browser can work across visits and reductions. Individual actions also count returning visitors who skip earlier steps. Idle means at least 24 hours since the last measured activity without reaching the next step. An idle visitor might be waiting for a dataset. An issue counts once per browser. Advanced means the browser reached the relevant next milestone after encountering the issue. The browser must still be open to observe a job's outcome. Refreshing a tab can interrupt that observation.

Submissions include recorded attempts and receipt checks made during the period, regardless of when the job was created. Later confirmed counts distinct jobs with a subsequent successful attempt. An uncertain result is not proof of rejection. The same job can appear in multiple rows.

## Data handling

The same-origin POST endpoint accepts a random browser token and a fixed event name. Requests omit cookies and send only the origin as referrer. The client skips reporting when storage is unavailable or privacy controls disable it. The server skips common crawlers, Do Not Track and Global Privacy Control. Browser measurements are estimates and can miss activity or include automated traffic. Use the database figures for confirmed work.

Files in `site-activity` under the private runtime data root contain a server timestamp, a one-way digest of the random token and a fixed event label. IP logs and accounts remain separate. The client rotates its token after 30 days. The server retains 30 UTC calendar days and prunes at startup and hourly. Per-minute caps are 90 events per token and 3,000 total per web process. The daily file limit is 8 MiB. Logging failures leave reductions and submissions unaffected.

The report command uses the existing operator connection. The web service user reads the activity files and runs read-only aggregate queries on the host. Only aggregates are returned to the operator. There is no public reporting endpoint.
