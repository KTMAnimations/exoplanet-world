#!/usr/bin/env python3
"""Isolated UI regression using cached public evidence from the reported 2020 field.

Requires runtime/asteroids-20201021-public-evidence, containing a retained packet,
source receipts and its public DECam fields. No account history is copied.
"""
import copy,json,os,shutil,sys
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4
sys.path.insert(0,'services/worker')
from app.asteroids.manager import AsteroidManager
from app.asteroids.device import source_hashes
from app.rubin.storage import read_json,atomic_json,digest,now
source=Path('runtime/asteroids-20201021-public-evidence');old=read_json(next(source.glob('device/*/packet.json')))
root=Path('runtime')/('asteroids-human-fixture-'+uuid4().hex[:10]);root.mkdir();m=AsteroidManager(root=root);m.thread=Mock()
owner=str(uuid4());job=m.create(owner,survey=True,execution='browser');path=m.directory(owner,job['id'])
shutil.copytree(source/'fields',path/'fields',copy_function=os.link)
work=copy.deepcopy(old);work['id']=uuid4().hex[:20];work['target']={'kind':'survey','index':0};work.pop('shared_claim',None);work.pop('sha256',None);work['prepared_at']=now()
# The device refuses a field prepared by other tool versions, so stamp the current ones.
work['implementation_sha256']=source_hashes();work['sha256']=digest(work)
packet_dir=path/'device'/work['id'];packet_dir.mkdir(parents=True)
for f in (source/'device'/old['id']).glob('*.json'):
 if f.name.startswith(('file-','known-')):shutil.copyfile(f,packet_dir/f.name)
atomic_json(packet_dir/'packet.json',work);atomic_json(path/'device-work.json',{**work,'committed':True})
original=read_json(source/'fields'/f"{old['target']['index']:04d}"/'result.json')
atomic_json(path/'fields'/'0000'/'result.json',original)
atomic_json(path/'search-plan.json',{'fields':[work['search']],'sources':[]})
atomic_json(path/'result.json',{'tracks':[],'fields':[{'index':0,'state':'ready'}],'detections':original['detections'],'source':{}})
m._update(path,state='failed',message='This field reservation expired. Load another field.',survey={**job['survey'],'cursor':1,'searched':1,'unchecked':2})
with m.shared.transaction() as state:state['imported']=True;state['inventory']={'fields':[]};m.shared._field(state,work['search'])['complete']=True
from astropy.wcs import WCS
from astropy.wcs.utils import skycoord_to_pixel
from astropy.coordinates import SkyCoord
import astropy.units as u
wcs=WCS(naxis=2);wcs.wcs.crpix=[384.5,384.5];wcs.wcs.cdelt=[-360/768/3600,360/768/3600];wcs.wcs.crval=[work['search']['ra'],work['search']['dec']];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
objects=[]
for track in original['tracks']:
 markers=[]
 for obs in (track['observations'][0],track['observations'][-1]):
  index=next(i for i,row in enumerate(work['rows']) if row['obs_id']==obs['exposure'])
  x,y=skycoord_to_pixel(SkyCoord(obs['ra']*u.deg,obs['dec']*u.deg),wcs)
  markers.append({'index':index,'x':(float(x)+.5)/768,'y':1-(float(y)+.5)/768})
 objects.append(markers)
Path('runtime/asteroids-human-fixture.json').write_text(json.dumps({'root':str(root),'path':str(path),'owner':owner,'job':job['id'],'packet':work['id'],'marks':objects[0],'objects':objects,'search':work['search']}))
print('Prepared isolated public field:',root)
