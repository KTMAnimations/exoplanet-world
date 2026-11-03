// Prepended to the standalone Next.js server when packaging a release.
// When systemd passes an already-listening socket (socket activation), the
// server accepts on it instead of binding its own port, so a restart during a
// release queues connections in the kernel instead of refusing them.
if (process.env.LISTEN_FDS && (!process.env.LISTEN_PID || Number(process.env.LISTEN_PID) === process.pid)) {
  const http = require("node:http");
  const listen = http.Server.prototype.listen;
  http.Server.prototype.listen = function (...args) {
    const callback = args.find((argument) => typeof argument === "function");
    return listen.call(this, { fd: 3 }, callback);
  };
}
