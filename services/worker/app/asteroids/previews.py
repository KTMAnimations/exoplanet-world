"""Small cached display images. This never detects or classifies objects."""
import threading
from . import device
from .archive import ArchiveError
from ..rubin.storage import atomic_json, read_json


def positions(path,work,index):
    from astropy.wcs import WCS
    from astropy.coordinates import SkyCoord
    from astropy.wcs.utils import skycoord_to_pixel
    import astropy.units as u
    result=read_json(path/'result.json',{})
    wcs=WCS(naxis=2);wcs.wcs.crpix=[384.5,384.5];wcs.wcs.cdelt=[-360/768/3600,360/768/3600]
    wcs.wcs.crval=[work['search']['ra'],work['search']['dec']];wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    output=[]
    for track in result.get('tracks',[]):
        if not track.get('human_flag'):continue
        flag=read_json(path/'device'/work['id']/'findings'/f"{track['human_flag']}.json",{})
        if not flag or flag.get('decision')=='unreviewed':continue
        for obs in track['observations']:
            if obs['exposure']!=work['rows'][index]['obs_id']: continue
            x,y=skycoord_to_pixel(SkyCoord(obs['ra']*u.deg,obs['dec']*u.deg),wcs)
            output.append({'id':track['id'],'x':(float(x)+.5)/768,'y':1-(float(y)+.5)/768,'status':track['catalog_status']})
    return output

_slots = threading.BoundedSemaphore(3)
_locks = [threading.Lock() for _ in range(32)]


def frame(manager, path, identity, index):
    work = device.packet(path, identity)
    if not 0 <= index < len(work['rows']): raise ArchiveError('Frame not found')
    directory = path/'device'/identity/'previews'
    target = directory/f'{index}.json'
    with _slots, _locks[(int(identity[:8],16)+index)%len(_locks)]:
        cached = read_json(target)
        if cached and cached.get('packet_sha256') == work['sha256']: return {**cached,'markers':positions(path,work,index)}
        slot = next(i for i,f in enumerate(work['files']) if f['row']==index and f['kind']=='image')
        source = device.source(manager,path,identity,slot)
        from .browser_pixels import render_preview
        result = render_preview(work,index,path/source['stored_path'],source)
        result['packet_sha256'] = work['sha256']
        atomic_json(target,result)
        return {**result,'markers':positions(path,work,index)}
