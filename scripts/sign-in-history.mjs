import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";

// Keep the observer code out of the remote command line and the service
// environment on the host. Only the requested account's rows cross SSH.
const onHost = process.argv[2] === "--read";
const code = (onHost ? readFileSync(0, "utf8") : process.argv[2] ?? "").trim().toUpperCase();
if (process.argv.length !== 3 || !/^[A-Z0-9-]{2,16}$/.test(code)) {
  console.error("Usage: node scripts/sign-in-history.mjs OBSERVER_CODE");
  process.exit(2);
}

if (onHost) {
  const { signInHistory } = await import("../src/lib/sign-in-audit.ts");
  const history = await signInHistory(code);
  if (!history.length) console.log("No sign-ins recorded in the last 30 days.");
  for (const { at, event, ip } of history) console.log([at, event, ip].join("\t"));
} else {
  const config = new URL("../runtime/native-release-operator.json", import.meta.url);
  const { host, identity } = JSON.parse(readFileSync(config, "utf8"));
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.@:-]*$/.test(host)) throw new Error("Invalid operator host.");
  const result = spawnSync("ssh", ["-i", identity, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15", host,
    "sudo -n systemd-run --quiet --pipe --wait --collect --uid=exo-web --gid=exoplanet-world",
    "--working-directory=/opt/exoplanet-world-releases/current -p EnvironmentFile=/etc/exoplanet-world/web.env",
    "-p PrivateNetwork=yes -p NoNewPrivileges=yes -p ProtectSystem=strict",
    "/usr/local/bin/node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON scripts/sign-in-history.mjs --read",
  ], { input: code, stdio: ["pipe", "inherit", "inherit"], timeout: 45_000 });
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 1;
}
