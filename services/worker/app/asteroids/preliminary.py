"""Unconfirmed display suggestions; never a vote or a completed survey field."""
import math
import time
from . import device
from .archive import ArchiveError
from ..rubin.storage import atomic_json,read_json,now


def get(path,packet):
    work=device.packet(path,packet)
    saved=read_json(path/'device'/packet/'preliminary.json')
    if saved and saved.get('implementation_sha256')==device.source_hashes() and saved.get('packet_sha256')==work['sha256']:return saved
    return {'state':'not_checked','tracks':[]}


def start(path,packet):
    device.packet(path,packet)
    atomic_json(path/'device'/packet/'preliminary-request.json',{'expires':time.time()+3600})
    return get(path,packet)


def pending(path,packet):return read_json(path/'device'/packet/'preliminary-request.json',{}).get('expires',0)>time.time()


def save(path,packet,value):
    work=device.packet(path,packet)
    if value.get('packet_sha256')!=work['sha256'] or value.get('implementation_sha256')!=device.source_hashes():raise ArchiveError('Preliminary tools changed; retry this check')
    tracks=value.get('tracks',[])
    if not isinstance(tracks,list) or len(tracks)>100:raise ArchiveError('Too many motion suggestions')
    clean=[]
    for n,track in enumerate(tracks):
        marks=track.get('marks',[])
        if not 4<=len(marks)<=len(work['rows']) or len({m['index'] for m in marks})!=len(marks):raise ArchiveError('Invalid preliminary positions')
        if any(not isinstance(m['index'],int) or not 0<=m['index']<len(work['rows']) or not all(isinstance(m[k],(int,float)) and math.isfinite(m[k]) and 0<=m[k]<=1 for k in ('x','y')) for m in marks):raise ArchiveError('Preliminary position outside image')
        clean.append({'id':str(n+1),'marks':sorted([{k:m[k] for k in ('index','x','y')} for m in marks],key=lambda m:m['index'])})
    result={'state':'ready','tracks':clean,'packet_sha256':work['sha256'],'implementation_sha256':device.source_hashes(),'updated_at':now()}
    atomic_json(path/'device'/packet/'preliminary.json',result)
    return result
