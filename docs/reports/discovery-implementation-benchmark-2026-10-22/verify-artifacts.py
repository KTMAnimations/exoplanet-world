from pathlib import Path
import json,gzip,hashlib,tarfile,io
D=Path(__file__).resolve().parent
def sha(data):return hashlib.sha256(data).hexdigest()
index=json.loads((D/'source-snapshots.json').read_text())
for key,item in index.items():
 raw=(D/item['file']).read_bytes();assert sha(raw)==item['sha256'],key
 with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as archive:
  for name,digest in item['files_sha256'].items():assert sha(archive.extractfile(name).read())==digest,(key,name)
checked=[]
for path in sorted(D.glob('*.json*')):
 if path.name.endswith('.json.gz'):
  raw=gzip.decompress(path.read_bytes())
 elif path.suffix=='.json':raw=path.read_bytes()
 else:continue
 data=json.loads(raw)
 if not isinstance(data,dict) or not isinstance(data.get('cases'),list) or 'source_sha256' not in data or 'workers' not in data:continue
 candidates=[name for name,item in index.items() if all(item['files_sha256'].get(k)==v for k,v in data['source_sha256'].items())]
 assert candidates,(path.name,'source snapshot missing')
 assert len({r['id'] for r in data['cases']})==len(data['cases']),path.name
 assert all(r['state']=='complete' for r in data['cases']),path.name
 checked.append({'file':path.name,'cases':len(data['cases']),'matched_source_snapshot':candidates})
manifest={str(p.relative_to(D)):{'sha256':sha(p.read_bytes()),'bytes':p.stat().st_size} for p in sorted(D.rglob('*')) if p.is_file() and p.name not in {'artifact-sha256.json','artifact-validation.json'}}
(D/'artifact-sha256.json').write_text(json.dumps(manifest,indent=2)+'\n')
validation={'status':'passed','source_archives_verified':len(index),'execution_reports_verified':checked,'manifest_files':len(manifest),'total_artifact_bytes':sum(v['bytes'] for v in manifest.values()),'checks':['Every source tarball SHA256 and each archived source file hash verified','Every preserved full execution report has unique case IDs and all cases complete','Every execution report source hash set matches a preserved source archive','Deterministic gzip reports decompress and parse as JSON','All artifact file hashes recorded; raw FITS intentionally excluded']}
(D/'artifact-validation.json').write_text(json.dumps(validation,indent=2)+'\n')
print(json.dumps(validation,indent=2))
