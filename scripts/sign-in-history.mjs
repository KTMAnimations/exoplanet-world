import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { isIP } from "node:net";

const [mode, value, ...extra] = process.argv.slice(2);
const validCode = code => /^[A-Z0-9-]{2,16}$/.test(code);
const usage = () => {
  console.error("Usage: node scripts/sign-in-history.mjs OBSERVER_CODE | --all | --ip ADDRESS");
  process.exit(2);
};

if (mode === "--read") {
  // On the host. Observer codes arrive on stdin, which keeps them out of the remote
  // command line and the service environment. Only the requested accounts' rows cross SSH.
  const codes = readFileSync(0, "utf8").toUpperCase().split(/\s+/).filter(Boolean);
  if (value !== undefined || !codes.length || !codes.every(validCode)) usage();
  const { signInHistory } = await import("../src/lib/sign-in-audit.ts");
  for (const code of codes) {
    for (const { at, event, ip } of await signInHistory(code)) console.log([code, at, event, ip].join("\t"));
  }
} else {
  const single = mode && !mode.startsWith("--") ? mode.toUpperCase() : null;
  if (single ? value !== undefined || !validCode(single)
    : mode === "--all" ? value !== undefined
      : mode !== "--ip" || !isIP(value ?? "") || extra.length > 0) usage();

  const config = new URL("../runtime/native-release-operator.json", import.meta.url);
  const { host, identity } = JSON.parse(readFileSync(config, "utf8"));
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.@:-]*$/.test(host)) throw new Error("Invalid operator host.");
  const onHost = (command, input = "") => {
    const result = spawnSync("ssh", ["-i", identity, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
      "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=15", host, ...command,
    ], { input, encoding: "utf8", stdio: ["pipe", "pipe", "inherit"], timeout: 45_000 });
    if (result.error) throw result.error;
    if (result.status !== 0) process.exit(result.status ?? 1);
    return result.stdout.split("\n").filter(Boolean);
  };

  // Every account's code and AAVSO sign-in email, needed to read all accounts or to name the ones behind an address.
  const emails = new Map(single ? [] : onHost(["sudo -n -u postgres psql -X -At -d exorelay -c",
    "'SELECT a.observer_code, u.aavso_email FROM aavso_accounts a JOIN users u ON u.id = a.user_id ORDER BY 1'",
  ]).map(line => line.split("|")).filter(([code]) => validCode(code)));
  const codes = single ? [single] : [...emails.keys()];
  const rows = !codes.length ? [] : onHost([
    "sudo -n systemd-run --quiet --pipe --wait --collect --uid=exo-web --gid=exoplanet-world",
    "--working-directory=/opt/exoplanet-world-releases/current -p EnvironmentFile=/etc/exoplanet-world/web.env",
    "-p PrivateNetwork=yes -p NoNewPrivileges=yes -p ProtectSystem=strict",
    "/usr/local/bin/node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON scripts/sign-in-history.mjs --read",
  ], codes.join("\n")).map(line => line.split("\t")).map(([code, at, event, ip]) => ({ code, at, event, ip }))
    .filter(row => mode !== "--ip" || row.ip === value.toLowerCase())
    .sort((a, b) => b.at.localeCompare(a.at));

  const account = code => `${code}\t${emails.get(code) || "(no email recorded)"}`;
  if (!rows.length) console.log(mode === "--ip" ? "No account used this address in the last 30 days." : "No addresses recorded in the last 30 days.");
  for (const { code, at, event, ip } of rows) console.log(single ? [at, event, ip].join("\t") : [at, event, ip, account(code)].join("\t"));

  if (mode === "--all") {
    const accounts = new Map();
    for (const { code, ip } of rows) accounts.set(ip, (accounts.get(ip) ?? new Set()).add(code));
    const shared = [...accounts].filter(([, used]) => used.size > 1);
    if (shared.length) console.log("\nAddresses used by more than one account:");
    for (const [ip, used] of shared) console.log(`${ip}\t${[...used].sort().map(code => account(code).replace("\t", " ")).join(", ")}`);
  }
}
