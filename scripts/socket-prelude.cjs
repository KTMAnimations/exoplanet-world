// Prepended to the standalone Next.js server when packaging a release.
// When systemd passes an already-listening socket (socket activation), the
// server accepts on it instead of binding its own port, so a restart during a
// release queues connections in the kernel instead of refusing them. On
// SIGTERM, idle keep-alive connections are closed so the old process exits in
// seconds; Next's own shutdown only waits for them, which left the queue
// waiting until systemd's stop timeout.
{
  // eslint-disable-next-line @typescript-eslint/no-require-imports -- Prepended to Next's CommonJS server before it loads.
  const http = require("node:http");
  const servers = new Set();
  const activated = process.env.LISTEN_FDS && (!process.env.LISTEN_PID || Number(process.env.LISTEN_PID) === process.pid);
  const listen = http.Server.prototype.listen;
  http.Server.prototype.listen = function (...args) {
    servers.add(this);
    if (!activated) return listen.apply(this, args);
    const callback = args.find((argument) => typeof argument === "function");
    return listen.call(this, { fd: 3 }, callback);
  };
  process.on("SIGTERM", () => {
    // Registering a handler cancels Node's default exit, so exit ourselves when no other handler (Next's cleanup) will.
    const alone = process.listenerCount("SIGTERM") === 1;
    const idle = setInterval(() => servers.forEach((server) => server.closeIdleConnections()), 200);
    idle.unref();
    setTimeout(() => { clearInterval(idle); servers.forEach((server) => server.closeAllConnections()); if (alone) process.exit(143); }, Number(process.env.SHUTDOWN_GRACE_MS || 5000)).unref();
    if (alone) { if (!servers.size) process.exit(143); servers.forEach((server) => server.close(() => process.exit(143))); }
  });
}
