/**
 * Loaded before the production server (see docker/web.Dockerfile).
 *
 * Next.js passes a browser's own X-Forwarded-For header on to the API unchanged, so anyone could
 * claim any address. Like any reverse proxy, append the address the connection really came from;
 * the API reads the list from the right (backend/app/auth/client_address.py).
 */
const http = require("http");

const emit = http.Server.prototype.emit;

http.Server.prototype.emit = function (event, request, ...rest) {
  if (event === "request" || event === "upgrade") {
    const address = request.socket && request.socket.remoteAddress;
    const claimed = request.headers["x-forwarded-for"];
    request.headers["x-forwarded-for"] = [claimed, address || "unknown"].filter(Boolean).join(", ");
  }
  return emit.call(this, event, request, ...rest);
};
