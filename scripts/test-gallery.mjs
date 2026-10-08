import test from "node:test";
import assert from "node:assert/strict";
import { deflateRawSync } from "node:zlib";
import { aavsoRecordId, isPublicOutput, primaryReport, publicGraphs, publicOutputs, publicReport, reportMetadata } from "../src/lib/gallery.ts";
import { readArchive } from "../src/lib/aavso-archive.ts";

const artifact = (path, kind = "other") => ({ path, name: path.split("/").at(-1), kind, size: 100 });

test("four native graphs select the submitted series, not comparison-star or high-res variants", () => {
  const outputs = publicOutputs("job", [
    artifact("output/Diagnostics/comp1/FinalLightCurve_target_date.png"),
    artifact("output/FinalLightCurve_target_date_HighRes.png"),
    artifact("output/FinalLightCurve_target_date.png"),
    artifact("output/AAVSO_Files/FOV_target_LinearStretch_date.png"),
    artifact("output/AAVSO_Files/FinalTriangle_target_date_HighRes.png"),
    artifact("output/AAVSO_Files/FinalTriangle_target_date.png"),
    artifact("output/AAVSO_Files/KTMF_QC_target_date.png"),
    artifact("output/Diagnostics/PriorPosteriorComparison_target_date.pdf"),
  ]);
  const graphs = publicGraphs(outputs);
  assert.deepEqual(graphs.map((graph) => graph.key), ["lightcurve", "field", "corner", "quality"]);
  assert.ok(graphs.every((graph) => graph.url && graph.source === "exotic"));
  assert.ok(graphs.every((graph) => !graph.url.includes("HighRes") && !graph.url.includes("comp1")));
  assert.equal(outputs.length, 8, "Other scientific outputs remain downloadable");
});

test("legacy manifests still attribute the target report, not comparison diagnostics", () => {
  const diagnostic = artifact("output/Diagnostics/comp1/AAVSO_target.txt", "report");
  const target = artifact("output/AAVSO_target.txt", "report");
  assert.equal(primaryReport([diagnostic, target]), target);
  assert.equal(primaryReport([diagnostic]), null);
});

test("historic missing graphs are not invented; original AAVSO curve is explicitly different", () => {
  const files = [{ name: "0018518_FOV_target_SqrtStretch_date.png", path: "archive/field.png", url: "/field.png", size: 100 }];
  const graphs = publicGraphs(files, "https://apps.aavso.org/exosite/g/18518/");
  assert.equal(graphs[0].source, "aavso");
  assert.equal(graphs[1].url, "/field.png");
  assert.equal(graphs[2].url, null);
  assert.equal(graphs[3].url, null);
});

test("public downloads exclude credentials, input files, logs and traversal", () => {
  for (const path of ["dataset/raw.fits", "output/inits.json", "output/credentials.json", "output/run.log", "output/../secret.csv", "output//secret.csv", "output/MasterDark.fits", "output\\inits.png"]) {
    assert.equal(isPublicOutput(artifact(path)), false, path);
  }
  for (const path of ["output/FinalParams_target.json", "output/AAVSO_Files/AAVSO_target.txt", "output/working_artifacts/NormalizedFlux_target.txt", "output/Diagnostics/corner.pdf"]) {
    assert.equal(isPublicOutput(artifact(path)), true, path);
  }
});

test("only an actual AAVSO record URL counts as a receipt", () => {
  assert.equal(aavsoRecordId("https://app.aavso.org/exosite/g/18518/"), "18518");
  for (const url of ["https://apps.aavso.org/exosite/?search=true", "https://evil.test/exosite/g/18518/", "http://app.aavso.org/exosite/g/18518/", "https://user@app.aavso.org/exosite/g/18518/", "https://apps.aavso.org:444/exosite/g/18518/"]) assert.equal(aavsoRecordId(url), null);
});

test("attribution comes from the submitted report, without publishing personal details", () => {
  const metadata = reportMetadata("#OBSCODE=RVBA\r\n#SECONDARY_OBSCODES=MOBS\n#EXOPLANET_NAME=HATS-43 b\n#OBSERVER_NAME=Private name\n#EMAIL=private@example.test\n2458412.8,1,0.01,1,1\n2458412.9,1,0.01,1,1\n");
  assert.deepEqual(metadata, { observerCode: "RVBA", secondaryObserverCode: "MOBS", target: "HATS-43 b", pointCount: 2 });
  assert.equal(reportMetadata("#OBSCODE=private@example.test").observerCode, null);
});

test("public report downloads omit names, contact information and free text", () => {
  const original = "#OBSCODE=RVBA\n#EXOPLANET_NAME=HATS-43 b\n#OBSERVER_NAME=Private name\n#EMAIL=private@example.test\n#NOTES=Personal information\n2458412.8,1,0.01,1,1\n";
  const sanitized = publicReport(original);
  assert.ok(sanitized.includes("#OBSCODE=RVBA"));
  assert.ok(sanitized.includes("2458412.8,1,0.01,1,1"));
  for (const text of ["Private name", "private@example.test", "Personal information"]) assert.ok(!sanitized.includes(text));
});

function zip(entries, method = 0) {
  const locals = [], directory = [];
  let offset = 0;
  for (const [name, content] of entries) {
    const filename = Buffer.from(name), raw = Buffer.from(content);
    const data = method === 8 ? deflateRawSync(raw) : raw;
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50); local.writeUInt16LE(method, 8);
    local.writeUInt32LE(data.length, 18); local.writeUInt32LE(raw.length, 22); local.writeUInt16LE(filename.length, 26);
    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50); central.writeUInt16LE(method, 10);
    central.writeUInt32LE(data.length, 20); central.writeUInt32LE(raw.length, 24); central.writeUInt16LE(filename.length, 28); central.writeUInt32LE(offset, 42);
    locals.push(local, filename, data); directory.push(central, filename);
    offset += local.length + filename.length + data.length;
  }
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50); end.writeUInt16LE(entries.length, 8); end.writeUInt16LE(entries.length, 10);
  end.writeUInt32LE(Buffer.concat(directory).length, 12); end.writeUInt32LE(offset, 16);
  return Buffer.concat([...locals, ...directory, end]);
}

test("original attachment bytes survive stored and deflated ZIPs, including historic Windows paths", () => {
  for (const method of [0, 8]) {
    const entries = readArchive(zip([["folder\\report.txt", "original report\n"], ["folder/field.png", "original bytes"]], method));
    assert.equal(entries.get("folder/report.txt").toString(), "original report\n");
    assert.equal(entries.get("folder/field.png").toString(), "original bytes");
  }
});

test("archive reader rejects traversal, duplicates, malformed bounds and excessive expansion", () => {
  for (const name of ["../report.txt", "folder\\..\\report.txt", "/report.txt", "folder//report.txt", "folder/\0report.txt"]) assert.throws(() => readArchive(zip([[name, "x"]])));
  assert.throws(() => readArchive(zip([["report.txt", "x"], ["report.txt", "y"]])));
  assert.throws(() => readArchive(Buffer.from("not a ZIP")));
  const bomb = zip([["report.txt", "x"]]);
  bomb.writeUInt32LE(33 * 1024 * 1024, bomb.indexOf(Buffer.from([0x50, 0x4b, 0x01, 0x02])) + 24);
  assert.throws(() => readArchive(bomb));
});

test("EXOTIC temp Triangle output appears as the corner graph before submission", () => {
  const outputs = publicOutputs("job", [
    artifact("output/temp/Triangle_K2-31 b_2021-06-12.png"),
    artifact("output/Diagnostics/comp1/Triangle_K2-31 b_2021-06-12.png"),
    artifact("output/temp/Triangle_K2-31 b_2021-06-12_HighRes.png"),
  ]);
  const corner = publicGraphs(outputs).find(graph => graph.key === "corner");
  assert.equal(corner.url, outputs[0].url);
});
