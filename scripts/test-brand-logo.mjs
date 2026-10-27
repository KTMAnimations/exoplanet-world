import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";

const logo = readFileSync(new URL("../public/brand/exoplanet-world.svg", import.meta.url), "utf8");
const component = readFileSync(new URL("../src/components/brand-logo.tsx", import.meta.url), "utf8");

test("the supplied C6 wordmark uses an asset-specific cache version", () => {
  const digest = createHash("sha256").update(logo).digest("hex").slice(0, 12);
  assert.ok(component.includes("/brand/exoplanet-world.svg?v=c6-" + digest));
});

test("the header keeps the reference artwork aspect ratio and accessible label", () => {
  assert.ok(logo.includes('viewBox="0 0 1758 258"'));
  assert.ok(component.includes("width={1758}"));
  assert.ok(component.includes("height={258}"));
  assert.ok(component.includes('alt="Exoplanet World"'));
  assert.ok(!logo.includes("<text"));
  assert.ok(!logo.includes("<image"));
});
