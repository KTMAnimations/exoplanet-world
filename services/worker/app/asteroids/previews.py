"""Cached display pixels. This never detects or classifies objects."""
import os
import tempfile
import threading
from pathlib import Path
from . import device
from .archive import ArchiveError
from ..rubin.storage import atomic_json, read_json


def measured_positions(work, observations):
    from astropy.wcs import WCS
    from astropy.coordinates import SkyCoord
    from astropy.wcs.utils import skycoord_to_pixel
    import astropy.units as u
    wcs=WCS(naxis=2);wcs.wcs.crpix=[384.5,384.5];wcs.wcs.cdelt=[-360/768/3600,360/768/3600]
    wcs.wcs.crval=[work['search']['ra'],work['search']['dec']];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    indices={row['obs_id']:i for i,row in enumerate(work['rows'])}
    output=[]
    for obs in observations:
        if obs['exposure'] not in indices:continue
        x,y=skycoord_to_pixel(SkyCoord(obs['ra']*u.deg,obs['dec']*u.deg),wcs)
        output.append({'index':indices[obs['exposure']],'x':(float(x)+.5)/768,'y':1-(float(y)+.5)/768})
    return output


def positions(path,work,index):
    output=[]
    for track in read_json(path/'result.json',{}).get('tracks',[]):
        if not track.get('human_flag'):continue
        flag=read_json(path/'device'/work['id']/'findings'/f"{track['human_flag']}.json",{})
        if not flag or flag.get('decision') in {'unreviewed','artifact'}:continue
        output.extend({**mark,'id':track['id'],'status':track['catalog_status']} for mark in measured_positions(work,track['observations']) if mark['index']==index)
    return output


def source_info(path,work,index):
    row=work['rows'][index];products={}
    for slot,item in enumerate(work['files']):
        if item.get('row')!=index:continue
        record=read_json(path/'device'/work['id']/f'file-{slot}.json',{}) if work.get('lazy_sources') else item
        receipt=record.get('receipt',{})
        products[item['kind']]={'url':receipt.get('url',item.get('archive_url')),'sha256':receipt.get('sha256'),'retrieved_at':receipt.get('retrieved_at')}
    return {'exposure':row['obs_id'],'exptime':float(row.get('exptime',0)),'filter':row.get('obs_bandpass',''),'products':products}


_slots = threading.BoundedSemaphore(3)
_locks = [threading.Lock() for _ in range(32)]


def frame(manager, path, identity, index):
    work = device.packet(path, identity)
    if not 0 <= index < len(work['rows']): raise ArchiveError('Frame not found')
    directory = path/'device'/identity/'previews'
    target = directory/f'{index}.json'
    with _slots, _locks[(int(identity[:8],16)+index)%len(_locks)]:
        cached = read_json(target)
        if cached and cached.get('packet_sha256') == work['sha256'] and 'auto_limits' in cached and (directory/f'{index}.u16.gz').exists():
            return {**cached,'markers':positions(path,work,index),'source':source_info(path,work,index)}
        slot = next(i for i,f in enumerate(work['files']) if f['row']==index and f['kind']=='image')
        source = device.source(manager,path,identity,slot)
        from .browser_pixels import render_preview
        result = render_preview(work,index,path/source['stored_path'],source)
        result['packet_sha256'] = work['sha256']
        # Pixels first: a saved description always has its pixels.
        directory.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd,name = tempfile.mkstemp(dir=directory,prefix='.write-')
        try:
            with os.fdopen(fd,'wb') as stream: stream.write(result.pop('values'))
            os.replace(name,directory/f'{index}.u16.gz')
        finally: Path(name).unlink(missing_ok=True)
        atomic_json(target,result)
        return {**result,'markers':positions(path,work,index),'source':source_info(path,work,index)}


def values(manager, path, identity, index):
    """Gzipped little-endian uint16 display steps, top row first."""
    frame(manager, path, identity, index)
    return (path/'device'/identity/'previews'/f'{index}.u16.gz').read_bytes()
