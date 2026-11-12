// Run after build:browser: node scripts/benchmark-comparison-checks.mjs BASELINE_SHA
// Uses the pinned browser scientific runtime and synthetic 24-frame/10-star inputs.
import { execFileSync } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { loadRuntime } from '../services/worker/app/exotic_runtime.mjs';

const baseline = process.argv[2];
if (!baseline || !/^[a-f0-9]{7,40}$/.test(baseline)) throw Error('Pass a baseline Git commit SHA');
const output = path.resolve('runtime/comparison-check-benchmark');
await mkdir(output, { recursive: true });
const { python } = await loadRuntime(path.resolve('public/browser'), path.join(output, 'cache'));
const files = { diagnostics: 'services/worker/app/comparison_diagnostics.py', alignment: 'services/worker/app/alignment_reference.py' };
for (const [name, file, old] of [
  ['before_source', files.diagnostics, true], ['after_source', files.diagnostics, false],
  ['oldalign_source', files.alignment, true], ['newalign_source', files.alignment, false],
]) python.globals.set(name, old ? execFileSync('git', ['show', `${baseline}:${file}`], { encoding: 'utf8' }) : await readFile(file, 'utf8'));
try {
  python.runPython(await readFile(new URL('./fixtures/comparison-check-parity.py', import.meta.url), 'utf8'));
  const samples = JSON.parse(python.globals.get('result_json'));
  const median = values => { values.sort((a, b) => a - b); return (values[Math.floor(values.length / 2)] + values[Math.ceil(values.length / 2) - 1]) / 2; };
  const times = Object.fromEntries(['before', 'after'].map(variant => [variant,
    median(samples.filter(item => !item.stage && item.variant === variant).map(item => item.seconds))]));
  const result = { baseline, runtime: 'Pyodide 0.26.4', fixture: 'Synthetic translated 512×512 field; 24 frames, 10 comparisons',
    exact: true, median_seconds: times, time_reduction_percent: 100 * (1 - times.after / times.before), samples };
  await writeFile(path.join(output, 'results.json'), JSON.stringify(result, null, 2) + '\n');
  console.log(JSON.stringify({ ...result, samples: undefined }, null, 2));
} catch (error) {
  console.error(String(error.message).slice(-5000)); process.exitCode = 1;
}
