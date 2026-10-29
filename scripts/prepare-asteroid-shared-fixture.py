import sys,json,copy,shutil
from pathlib import Path
from uuid import uuid4
from unittest.mock import Mock
sys.path.insert(0,'services/worker')
from app.asteroids.manager import AsteroidManager
from app.rubin.storage import atomic_json,read_json
root=Path('runtime')/('asteroids-shared-ui-'+uuid4().hex[:10]);root.mkdir();m=AsteroidManager(root=root);m.thread=Mock()
# Existing real DECam images; unmatched is an explicit UI control, never discovery evidence.
for f in Path('runtime/asteroids-browser').glob('*/*/job.json'):
 j=read_json(f)
 if j.get('dataset')!='DEC16A_20160503_8b7587f-VR-120357S':continue
 for t in read_json(f.parent/'result.json',{}).get('tracks',[]):
  info=read_json(f.parent/t['id']/'images.json',{})
  if info.get('state')=='ready' and len(info.get('frames',[]))==len(t['observations']):
   source=f.parent/t['id'];track=copy.deepcopy(t);break
 else:continue
 break
else:raise RuntimeError('Real DECam UI source unavailable')
accounts=[]
for code in ['FIRST','SECOND']:
 owner=str(uuid4());j=m.create(owner,survey=True,execution='browser');p=m.directory(owner,j['id']);accounts.append({'owner':owner,'job':j['id'],'path':str(p),'code':code})
a=accounts[0];p=Path(a['path']);track['catalog_status']='unmatched';track.pop('review',None);track.pop('followup',None)
shutil.copytree(source,p/track['id'])
search={'date':track['observations'][0]['date_utc'][:10],'ra':track['observations'][0]['ra'],'dec':track['observations'][0]['dec']}
with m.shared.transaction() as state:state['imported']=True;state['inventory']={'fields':[search],'sources':[]}
result={'tracks':[track],'fields':[],'detections':len(track['observations']),'source':{},'coordinate_frame':'ICRS','time_scale':'UTC','observatory':{'mpc_code':'W84'},'scope':'Isolated review UI control; not a discovery or an analysis benchmark.'}
tracks=m.shared.publish(p,{'search':search},result,p);result['tracks']=tracks
atomic_json(p/'result.json',result);m._update(p,shared=True,state='ready')
Path('runtime/asteroids-shared-ui-fixture.json').write_text(json.dumps({'root':str(root),'accounts':accounts}))
print('Prepared two isolated accounts with real image frames')
print('Fixture root:',root)
