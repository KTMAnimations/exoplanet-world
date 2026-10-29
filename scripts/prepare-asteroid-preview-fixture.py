#!/usr/bin/env python3
"""Prepare isolated cached DECam frames and a clearly labeled classification UI control."""
import copy,json,shutil,sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
sys.path.insert(0,'services/worker')
from app.asteroids.manager import AsteroidManager
from app.rubin.storage import atomic_json,read_json
root=Path('runtime')/('asteroids-preview-busy-'+uuid4().hex[:10]);root.mkdir()
m=AsteroidManager(root=root);m.thread=Mock();owner=str(uuid4())
search={'date':'2024-03-04','ra':150.158,'dec':2.36012}
j=m.create(owner,survey=True,execution='browser');path=m.directory(owner,j['id'])
source=Path('runtime/asteroids-feed-opposition-pilot/field-001')
for name in ['metadata','fields']:shutil.copytree(source/name,path/'fields'/'0000'/name)
second_source=source.with_name('field-002');second_search=read_json(second_source/'result.json')['search']
for name in ['metadata','fields']:shutil.copytree(second_source/name,path/'fields'/'0001'/name)
with m.shared.transaction() as state:
 state['imported']=True;state['inventory']={'fields':[search,second_search],'sources':[]}
 m.shared._field(state,search);m.shared._field(state,second_search)
m.action(owner,j['id'],'load',stream=True);m._run(path)
work=m.get(owner,j['id'])['device_work'];assert work
second_owner=str(uuid4());second_job=m.create(second_owner,survey=True,execution='browser')
for name in ['metadata','fields']:shutil.copytree(source/name,m.directory(second_owner,second_job['id'])/'fields'/'0000'/name)
# Known real-image sequence used only as a classification UI control, never a discovery.
for f in Path('runtime/asteroids-browser').glob('*/*/job.json'):
 if read_json(f).get('dataset')!='DEC16A_20160503_8b7587f-VR-120357S':continue
 for track in read_json(f.parent/'result.json',{}).get('tracks',[]):
  info=read_json(f.parent/track['id']/'images.json',{})
  if info.get('state')=='ready' and len(info.get('frames',[]))==len(track['observations']):
   images=f.parent/track['id'];track=copy.deepcopy(track);break
 else:continue
 break
else:raise RuntimeError('Real-image review fixture unavailable')
old=m.create(owner,search={'date':'2016-05-04','ra':float(track['observations'][0]['ra']),'dec':float(track['observations'][0]['dec'])},execution='browser')
oldpath=m.directory(owner,old['id']);shutil.copytree(images,oldpath/track['id'])
track.update(catalog_status='unmatched');track.pop('review',None);track.pop('followup',None)
atomic_json(oldpath/'result.json',{'tracks':[track],'source':{},'scope':'Isolated classification UI control, not a new discovery.'})
m.review(owner,old['id'],track['id'],'artifact',observer_code='TEST',reviewer_id=owner)
Path('runtime/asteroids-preview-busy-fixture.json').write_text(json.dumps({'root':str(root),'owner':owner,'job':j['id'],'path':str(path),'packet':work,'review_job':old['id'],'track':track['id'],'second_owner':second_owner,'second_job':second_job['id']}))
print('Prepared real frames; fixture root:',root)
