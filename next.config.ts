import type { NextConfig } from "next";
import { realpathSync } from "node:fs";

const projectRoot = realpathSync(__dirname);
//names build so open pages detect updates
process.env.EXOPLANET_WORLD_BUILD ||= Date.now().toString(36);

const nextConfig: NextConfig = {
  distDir: process.env.EXOPLANET_WORLD_NEXT_DIST_DIR ?? ".next",
  output: "standalone",
  outputFileTracingRoot: projectRoot,
  turbopack: { root: projectRoot },
  poweredByHeader: false,
  env: { EXOPLANET_WORLD_BUILD: process.env.EXOPLANET_WORLD_BUILD },
  outputFileTracingExcludes: {
    "/*": ["./runtime/**/*", "./output/**/*", "./.local-build/**/*", "./.browser-build/**/*",
      "./.playwright-cli/**/*", "./.playwright-mcp/**/*", "./docs/reports/**/*", "./services/*/tests/**/*"],
  },
  redirects() {
    return [
      {
        source: "/:path*",
        has: [{ type: "host", value: "www\\.exoplanet\\.world" }],
        destination: "https://exoplanet.world/:path*",
        permanent: true,
      },
      //film page removed so home plays it
      { source: "/watch/wasp-39b-transit", destination: "/", permanent: true },
    ];
  },
  headers() {
    return [
      ...["index.html", "bootstrap.json", "runtime.json", "worker.js", "workspace.js", "workspace.css", "python.zip"].map((asset) => ({
        source: `/browser/${asset}`,
        headers: [{ key: "Cache-Control", value: "no-store" }],
      })),
      //keep pinned workers across releases
      ...["worker.js", "runtime.json", "disk.mjs", "disk.wasm", "workspace.js", "workspace.css"].map((asset) => ({
        source: `/browser/${asset.replace(".", "-:digest([a-f0-9]{16}).")}`,
        headers: [{ key: "Cache-Control", value: "public, max-age=31536000, immutable" }],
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
