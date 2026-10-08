import test from "node:test";
import assert from "node:assert/strict";
import { apiErrorMessage, readApiPayload, readApiResponse } from "../src/lib/api-response.ts";

test("proxy HTML produces an actionable HTTP error", async () => {
  await assert.rejects(readApiResponse(new Response("<!DOCTYPE html><h1>Gateway Timeout</h1>", { status: 504 }), "Could not preview this frame"), /HTTP 504.*timed out/);
});
test("API JSON errors keep their explanation", async () => {
  await assert.rejects(readApiResponse(Response.json({ error: "Observation not found." }, { status: 404 }), "Could not load"), /Observation not found/);
});
test("valid JSON reaches the caller", async () => {
  assert.deepEqual(await readApiResponse(Response.json({ file: "corot.fits" }), "Could not load"), { file: "corot.fits" });
});

test("transport failures show the action without browser exception jargon", () => {
  assert.match(apiErrorMessage(new DOMException("signal timed out", "TimeoutError"), "Could not calibrate"), /Could not calibrate.*timed out.*Try again/);
  assert.match(apiErrorMessage(new TypeError("Load failed"), "Could not upload"), /Could not upload.*connection/);
  assert.doesNotMatch(apiErrorMessage(new SyntaxError("Unexpected token '<'"), "Could not connect"), /Unexpected token|</);
  assert.equal(apiErrorMessage(new Error("Select a target first."), "Could not suggest"), "Select a target first.");
});

test("submission payload parsing preserves the durable state even on an HTTP error", async () => {
  const payload = { job: { submission: { state: "uncertain" } }, error: "Receipt unavailable." };
  assert.deepEqual(await readApiPayload(Response.json(payload, { status: 502 }), "Could not submit"), payload);
  await assert.rejects(readApiResponse(Response.json(payload, { status: 502 }), "Could not submit"), /Receipt unavailable/);
});
