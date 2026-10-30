from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids import device
from app.asteroids.archive import ArchiveError
from app.asteroids.history import history
from app.rubin.storage import atomic_json, read_json, file_hash
from test_asteroid_device import prepared
from test_asteroid_shared import account


def test_history_is_personal_compact_and_keeps_decision_revisions(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    device.commit(m,path,identity,submission)
    m.review(owner,job,'c'*20,'artifact',observer_code='FIRST',reviewer_id=owner)
    m.review(owner,job,'c'*20,'unsure',observer_code='FIRST',reviewer_id=owner)
    before=(path/'job.json').read_bytes()
    result=history(m,owner)
    assert len(result['reviews'])==1 and result['reviews'][0]['review']['decision']=='unsure'
    assert result['reviews'][0]['review']['history'][0]['observer_code']=='FIRST'
    assert result['fields'][0]['status']=='1 candidate' and result['fields'][0]['packet_id'] is None
    assert (path/'job.json').read_bytes()==before
    assert history(m,account(m)[0])=={'reviews':[],'fields':[]}
    assert 'source_files' not in str(result) and 'observations' not in str(result)


def test_completed_or_skipped_images_can_be_reopened_but_missing_bytes_cannot_be_downloaded(tmp_path,monkeypatch):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    work=read_json(path/'device-work.json');claim=m.shared.adopt(path,work)
    source=path/'cached.fits.gz';source.write_bytes(b'original public bytes')
    saved={'kind':'image','stored_path':source.name,'stored_sha256':file_hash(source),'bytes':source.stat().st_size}
    work.update(shared_claim=claim,lazy_sources=True,files=[{'kind':'image','archive_url':'one'},{'kind':'image','archive_url':'two'}],prepared_at='2026-10-29T00:00:00Z')
    atomic_json(path/'device'/identity/'packet.json',work);atomic_json(path/'device-work.json',work)
    for i in range(2):atomic_json(path/'device'/identity/f'file-{i}.json',saved)
    m.action(owner,job,'next')
    monkeypatch.setattr(device.fields,'fetch',lambda *a,**k:pytest.fail('History downloaded new data'))
    assert device.source(m,path,identity,0)==saved
    result=history(m,owner)
    assert result['fields'][0]['status']=='Viewed only' and result['fields'][0]['packet_id']==identity
    assert m.get(owner,job)['survey']['cursor']==1 and m.get(owner,job)['survey']['searched']==0
    (path/'device'/identity/'file-1.json').unlink()
    with pytest.raises(ArchiveError,match='expired'):device.source(m,path,identity,1)
    assert history(m,owner)['fields'][0]['packet_id'] is None


def test_catalog_uncertainty_is_not_presented_as_a_negative_classification(tmp_path):
    m,owner,job,path,identity,submission=prepared(tmp_path)
    for p in (path/'device'/identity).glob('known-*.json'):p.unlink()
    device.commit(m,path,identity,submission)
    assert history(m,owner)['fields'][0]['status']=='Catalog checks incomplete'
    assert history(m,owner)['reviews']==[]
