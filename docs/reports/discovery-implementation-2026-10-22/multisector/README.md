# Multi-sector evidence

[Interpretation and limitations](../../discovery-multisector-smoke-2026-10-22.md) describe the native TOI-270 integration check, the separately declared residual injections and the live Gaia identity test. This is development evidence from one system, not an independent population evaluation.

- `inputs.json` contains official public S3 URLs and SHA-256 hashes for sectors 3, 4, 5 and 30. Raw FITS are reproducible downloads, not duplicated in Git.
- `run_smoke.py` and `run_weak.py` are the exact scripts executed. They intentionally retain original absolute paths; the reproduction preparation below substitutes only paths.
- `weak-injection-plan.json` was written before executing the 16 cases. `weak-cases.jsonl` retains every case and every primary candidate; both summaries retain full numerical details.
- `source-snapshot.zip` is the exact Discovery source snapshot captured by the native smoke. `source-reference.json` contains its aggregate identity and every module hash. The later ndarray serialization optimization changes no numerical search values.
- `job-evidence.zip` retains the full result, prediction, metadata and NPZ arrays. The enhanced NPZ was byte-identical to the main NPZ, so only that duplicate was omitted. Restore it by copying `curve-259377017.npz` to `curve-259377017-enhanced.npz` after extraction. Nineteen figures were generated; three examples are retained alongside this README.
- `known-reference-query.json` retains the NASA query and response used only for truth comparison and the explicitly known-masked residual experiment. Native search catalogs, including staged TCE, were blinded.
- `live-gaia-identity.json` and `live-gaia-neighbors.json` retain actual production-adapter responses, raw CSV, query text and hashes. They are source-identity evidence, not calibrated image attribution.
- `environment.json` records numerical package versions. `artifact-manifest.json` hashes evidence artifacts.

Run the following preparation from the repository root with a Python environment containing the science dependencies recorded in `environment.json`. It downloads only the four manifest inputs, verifies their hashes, extracts the frozen source and substitutes local scratch paths into copies of the original scripts. It does not change repository or production code.

```sh
python - <<'PY'
from pathlib import Path
import hashlib, json, shutil, urllib.request, zipfile

evidence = Path('docs/reports/discovery-implementation-2026-10-22/multisector').resolve()
scratch = Path('/tmp/exorelay-multisector-reproduction')
scratch.mkdir(exist_ok=True)
with zipfile.ZipFile(evidence / 'source-snapshot.zip') as archive:
    archive.extractall(scratch / 'source')
inputs = json.loads((evidence / 'inputs.json').read_text())
for item in inputs:
    destination = scratch / Path(item['path']).name
    if not destination.exists():
        with urllib.request.urlopen(item['url'], timeout=60) as response:
            destination.write_bytes(response.read())
    assert hashlib.sha256(destination.read_bytes()).hexdigest() == item['sha256']
    item['path'] = str(destination)
(scratch / 'inputs.json').write_text(json.dumps(inputs, indent=2))
for name in ('known-reference.json', 'weak-injection-plan.json'):
    shutil.copyfile(evidence / name, scratch / name)
for name in ('run_smoke.py', 'run_weak.py'):
    text = (evidence / name).read_text()
    text = text.replace('/tmp/exorelay-multisector-smoke', str(scratch))
    text = text.replace('/Users/samuelscheffler/exorelay/services/worker', str(scratch / 'source'))
    (scratch / name).write_text(text)
PY
python /tmp/exorelay-multisector-reproduction/run_smoke.py
python /tmp/exorelay-multisector-reproduction/run_weak.py
```

The scripts freeze the external adapters deliberately. They do not replay live product lookup, queue behavior, catalog ingestion or network performance. Ephemeris and light-curve values are reproducible; machine contention, first-use library work and local cache state affect elapsed time. The original scratch evidence remains at `/tmp/exorelay-multisector-smoke` for this session.
