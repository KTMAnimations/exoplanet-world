import type { NextConfig } from "next";
import { realpathSync } from "node:fs";

const projectRoot = realpathSync(__dirname);

const nextConfig: NextConfig = {
  distDir: process.env.EXOPLANET_WORLD_NEXT_DIST_DIR ?? ".next",
  output: "standalone",
  outputFileTracingRoot: projectRoot,
  turbopack: { root: projectRoot },
  poweredByHeader: false,
  outputFileTracingExcludes: {
    "/*": ["./runtime/**/*", "./output/**/*", "./.local-build/**/*", "./.browser-build/**/*",
      "./.playwright-cli/**/*", "./.playwright-mcp/**/*", "./docs/reports/**/*", "./services/*/tests/**/*"],
  },
  redirects() {
    return [
      {
        source: "/discover",
        has: [{ type: "query", key: "source", value: "asteroids" }],
        destination: "/asteroids",
        permanent: true,
      },
      {
        source: "/investigations/:path*",
        destination: "/discover/investigations/:path*",
        permanent: true,
      },
      {
        source: "/:path*",
        has: [{ type: "host", value: "www\\.exoplanet\\.world" }],
        destination: "https://exoplanet.world/:path*",
        permanent: true,
      },
    ];
  },
  headers() {
    return [
      ...["index.html", "bootstrap.json", "discovery-bootstrap.json", "moons-bootstrap.json", "runtime.json", "worker.js", "workspace.js", "workspace.css", "python.zip", "discovery-python.zip", "moons-python.zip"].map((asset) => ({
        source: `/browser/${asset}`,
        headers: [{ key: "Cache-Control", value: "no-store" }],
      })),
      {
        source: "/:path*",
        headers: [
          { key: "Content-Security-Policy", value: "base-uri 'self'; form-action 'self'; frame-ancestors 'none'; object-src 'none'" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
        ],
      },
    ];
  },
};

export default nextConfig;
