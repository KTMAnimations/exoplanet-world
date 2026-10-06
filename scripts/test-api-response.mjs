import test from "node:test";
import assert from "node:assert/strict";
import { readApiResponse } from "../src/lib/api-response.ts";

test("proxy HTML produces an actionable HTTP error", async () => {
  await assert.rejects(readApiResponse(new Response("<!DOCTYPE html><h1>Gateway Timeout</h1>", { status: 504 }), "Could not preview this frame"), /HTTP 504.*timed out/);
});
test("API JSON errors keep their explanation", async () => {
  await assert.rejects(readApiResponse(Response.json({ error: "Observation not found." }, { status: 404 }), "Could not load"), /Observation not found/);
});
test("valid JSON reaches the caller", async () => {
  assert.deepEqual(await readApiResponse(Response.json({ file: "corot.fits" }), "Could not load"), { file: "corot.fits" });
});
