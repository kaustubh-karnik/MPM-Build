/**
 * The browser only ever talks to this Next.js server (same origin), which proxies
 * API calls to the backend. That keeps the login cookie first-party and means a
 * single port/domain is enough for cloud installs.
 *
 * BACKEND_INTERNAL_URL: where the backend is reachable from the Next.js server.
 *   Docker: http://api:8000 (set at image build). Local dev: http://127.0.0.1:8000.
 */
const backendUrl = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.NEXT_PUBLIC_BACKEND_BASE_URL ||
  "http://127.0.0.1:8000"
).replace(/\/+$/, "");

const PROXIED_PATHS = ["/api/:path*", "/healthz", "/readyz"];

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  output: "standalone",
  // Compression would buffer streamed agent events; a front proxy (Caddy) compresses instead.
  compress: false,
  experimental: {
    // Long-running streamed requests (agent event streams) must not be cut off by the proxy.
    proxyTimeout: 60 * 60 * 1000,
  },
  async rewrites() {
    return PROXIED_PATHS.map((source) => ({
      source,
      destination: `${backendUrl}${source}`,
    }));
  },
};

export default nextConfig;
