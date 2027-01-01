import { createHash } from "node:crypto";

//verified science frames before exotic
const counts = new Map<string, { frames: number; sha256: string }>([
  //lco 4287364 sq31 v 0118–0450
  ["18973", { frames: 333, sha256: "ba98b7d1fb742ceaa3aa3d45bd12ff87940e07dd515d8292f4b949b4182df42a" }],
  //lco 4365533 sq45 v 0134–0383
  ["18974", { frames: 250, sha256: "a4cc45a224be993a8228a67898e2e68380150a26c77f58455a75ec194c2122a3" }],
  //lco 4411602 sq33 rp 0135–0248
  ["18987", { frames: 114, sha256: "8437569aa07f64bad2f1e23f414519960cb1f99ca6b2a55a52071edcabdd8314" }],
  //matching saved microobservatory reduction
  ["20933", { frames: 92, sha256: "479497dfc5aceda3efb9f638804e10f695f8a2559fd9bc472cc807e412dde84e" }],
  //lco 3714180 ep05 z_narrow 0068–1663
  ["21689", { frames: 1596, sha256: "059df73f4f03d41c9db5d4cab476a5c9e9ee735e733fc35bc2c59c749755b99e" }],
]);

const digest = (report: Buffer) => createHash("sha256").update(report).digest("hex");

//match receipt service encoding rules
export function reportHashes(report: Buffer) {
  const bom = Buffer.from([0xef, 0xbb, 0xbf]);
  const content = report.subarray(0, 3).equals(bom) ? report.subarray(3) : report;
  const lf = content.toString("latin1").replaceAll("\r\n", "\n");
  const hashes = new Set([digest(report)]);
  for (const text of [lf, lf.replaceAll("\n", "\r\n")]) {
    const bytes = Buffer.from(text, "latin1");
    hashes.add(digest(bytes));
    hashes.add(digest(Buffer.concat([bom, bytes])));
  }
  return hashes;
}

export function archivedFrameCount(record: string, report: Buffer) {
  const entry = counts.get(record);
  if (!entry || digest(report) !== entry.sha256) return null;
  return entry.frames;
}

export function stagedFrameCount(selection: Buffer) {
  const frames = JSON.parse(selection.toString("utf8"))?.staged_frames;
  if (!Array.isArray(frames) || !frames.length) return null;
  const sources = new Set<string>(), inputs = new Set<string>();
  for (const frame of frames) {
    if (typeof frame?.source !== "string" || !frame.source.trim() || sources.has(frame.source)
      || typeof frame.input !== "string" || !frame.input.trim() || inputs.has(frame.input)) return null;
    sources.add(frame.source);
    inputs.add(frame.input);
  }
  return frames.length;
}
