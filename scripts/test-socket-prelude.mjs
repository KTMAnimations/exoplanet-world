import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:net";
import { once } from "node:events";
import { readFileSync, writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

const prelude = readFileSync(new URL("./socket-prelude.cjs", import.meta.url), "utf8");
const app = `const http = require("node:http");
const server = http.createServer((request, response) => response.end("pid " + process.pid));
server.listen(Number(process.env.PORT || 0), "127.0.0.1", () => process.send(server.address()));`;

async function run(env) {
  const directory = mkdtempSync(path.join(tmpdir(), "socket-prelude-"));
  const file = path.join(directory, "server.js");
  writeFileSync(file, prelude + app);
  const holder = createServer();
  holder.listen(0, "127.0.0.1");
  await once(holder, "listening");
  const { port } = holder.address();
  // The held socket becomes the child's fd 3, as under systemd.
  const child = spawn(process.execPath, [file], { env: { ...process.env, PORT: "0", ...env }, stdio: ["ignore", "inherit", "inherit", holder._handle.fd, "ipc"] });
  holder.close();
  const [address] = await once(child, "message");
  const response = await fetch(`http://127.0.0.1:${address.port}/`);
  child.kill("SIGKILL");
  return { heldPort: port, boundPort: address.port, body: await response.text(), pid: child.pid };
}

test("with a systemd-passed socket the server answers on the held port instead of binding its own", async () => {
  const result = await run({ LISTEN_FDS: "1" });
  assert.equal(result.boundPort, result.heldPort);
  assert.equal(result.body, `pid ${result.pid}`);
});

test("without LISTEN_FDS the server binds its own port as before", async () => {
  const result = await run({});
  assert.notEqual(result.boundPort, result.heldPort);
  assert.equal(result.body, `pid ${result.pid}`);
});

test("a socket passed to a different process is ignored", async () => {
  const result = await run({ LISTEN_FDS: "1", LISTEN_PID: "1" });
  assert.notEqual(result.boundPort, result.heldPort);
});

test("SIGTERM closes idle keep-alive connections so the process exits quickly", async () => {
  const directory = mkdtempSync(path.join(tmpdir(), "socket-prelude-"));
  const file = path.join(directory, "server.js");
  // Mimic Next's production shutdown: server.close() then exit, with no idle-connection handling.
  writeFileSync(file, prelude + `const http = require("node:http");
const server = http.createServer((request, response) => response.end("ok"));
server.keepAliveTimeout = 60000;
server.listen(0, "127.0.0.1", () => process.send(server.address()));
process.on("SIGTERM", () => server.close(() => process.exit(143)));`);
  const child = spawn(process.execPath, [file], { stdio: ["ignore", "inherit", "inherit", "ipc"] });
  const [address] = await once(child, "message");
  const http = await import("node:http");
  const agent = new http.Agent({ keepAlive: true });
  await new Promise((resolve, reject) => { const request = http.get({ host: "127.0.0.1", port: address.port, agent }, (response) => { response.resume(); response.on("end", resolve); }); request.on("error", reject); });
  const started = Date.now();
  child.kill("SIGTERM");
  const [code] = await Promise.race([once(child, "exit"), new Promise((resolve) => setTimeout(() => resolve(["timeout"]), 8000))]);
  agent.destroy(); child.kill("SIGKILL");
  assert.equal(code, 143);
  assert.ok(Date.now() - started < 3000, `exit took ${Date.now() - started} ms`);
});

test("without another SIGTERM handler the prelude still lets the process exit", async () => {
  const directory = mkdtempSync(path.join(tmpdir(), "socket-prelude-"));
  const file = path.join(directory, "server.js");
  writeFileSync(file, prelude + `const http = require("node:http");
const server = http.createServer((request, response) => response.end("ok"));
server.listen(0, "127.0.0.1", () => process.send(server.address()));`);
  const child = spawn(process.execPath, [file], { stdio: ["ignore", "inherit", "inherit", "ipc"] });
  await once(child, "message");
  child.kill("SIGTERM");
  const [code] = await Promise.race([once(child, "exit"), new Promise((resolve) => setTimeout(() => resolve(["timeout"]), 8000))]);
  child.kill("SIGKILL");
  assert.equal(code, 143);
});
