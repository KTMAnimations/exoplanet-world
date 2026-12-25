# Site activity

`node scripts/site-activity.mjs` prints aggregate usage as JSON. Run it on the operator machine; it uses the operator SSH connection, and the web service user reads the files and runs read-only queries on the host. There is no public endpoint.

Ranges (today, 7 days, 30 days) use UTC days and include today. Each has total accounts and new-account progress. Saved reductions group by creation date with their current status. Deleted jobs and work never saved to the server are missing.

Visitor steps count distinct browsers reaching consecutive milestones, with a 3-second allowance for out-of-order events. Idle means 24 hours without activity and without reaching the next step. An issue counts once per browser. A browser must stay open to observe a job outcome. Submissions count attempts and receipt checks made in the period; later confirmed counts distinct jobs with a later successful attempt. Browser figures are estimates. Use the database for confirmed work.

## Data

A same-origin POST sends a random browser token and a fixed event name, without cookies. The client skips it when storage or privacy controls block it. The server skips crawlers, Do Not Track and Global Privacy Control.

Files in `site-activity` under the data root hold a server timestamp, a one-way digest of the token and the event label. The client rotates its token every 30 days. The server keeps 30 UTC days and prunes at startup and hourly. Limits: 90 events per token per minute, 3,000 per web process per minute, 8 MiB per daily file. Logging failures do not affect reductions or submissions.
