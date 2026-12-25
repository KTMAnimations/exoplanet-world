//restarts queue connections instead of refusing
{
  // eslint-disable-next-line @typescript-eslint/no-require-imports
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
    //exit ourselves when no other handler will
    const alone = process.listenerCount("SIGTERM") === 1;
    const idle = setInterval(() => servers.forEach((server) => server.closeIdleConnections()), 200);
    idle.unref();
    setTimeout(() => { clearInterval(idle); servers.forEach((server) => server.closeAllConnections()); if (alone) process.exit(143); }, Number(process.env.SHUTDOWN_GRACE_MS || 5000)).unref();
    if (alone) { if (!servers.size) process.exit(143); servers.forEach((server) => server.close(() => process.exit(143))); }
  });
}
