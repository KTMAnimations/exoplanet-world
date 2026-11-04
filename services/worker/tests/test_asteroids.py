import csv
import io
import json
from pathlib import Path
import sys
from uuid import uuid4

import numpy as np
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.asteroids.archive import ArchiveError, normalize, prepare_images, query
from app.asteroids.linker import associate
from app.asteroids.manager import AsteroidManager
from app.asteroids.api import router
from app.rubin.storage import atomic_json


def moving(prefix="m", ra=359.9995, dec=60, times=None, rate=60):
    times = times or [0, 5, 10, 15, 20]
    return [{"id": f"{prefix}-{i}", "exposure": str(i), "mjd_utc": 60000 + minute / 1440,
             "ra": (ra + rate * minute / 60 / 3600 / np.cos(np.deg2rad(dec))) % 360, "dec": dec}
            for i, minute in enumerate(times)]


def test_blind_linker_recovers_motion_across_ra_wrap_and_ignores_stationary_sources():
    data = moving() + moving("star", ra=359.99, rate=0) + moving("other", ra=359.995, rate=50)
    result = associate(data)
    assert len(result["tracks"]) == 2
    assert all(len({identifier.split('-')[0] for identifier in t["detection_ids"]}) == 1 for t in result["tracks"])
    track = next(t for t in result["tracks"] if t["detection_ids"][0].startswith('m-'))
    assert track["rate_arcsec_hour"] == pytest.approx(60, rel=.0001)
    assert track["prediction_error_arcsec"] < .001
    assert associate(list(reversed(data)))["tracks"] == result["tracks"]


def test_missing_frame_is_recovered_but_inconsistent_final_position_is_not():
    data = moving()
    assert len(associate(data[:1] + data[2:])["tracks"]) == 1
    four = moving(times=[0, 5, 10, 15])
    four[-1]["dec"] += 10 / 3600
    assert not associate(four)["tracks"]
    assert not associate(four[:3])["tracks"]


def test_two_plausible_next_sightings_are_not_silently_resolved():
    data = moving(times=[0, 5, 10, 15])
    duplicate = {**data[2], "id": "competing", "dec": data[2]["dec"] + .3/3600}
    assert not associate(data + [duplicate])["tracks"]


def test_labels_bad_times_duplicate_ids_and_nonfinite_coordinates_are_rejected():
    for altered in [
        [{**d, "mpcid": "truth-leak"} for d in moving()],
        [{**d, "mjd_utc": 60000} for d in moving()],
        [{**d, "id": "same"} for d in moving()],
        [{**d, "ra": float("nan")} for d in moving()],
        moving(times=[0, 50, 100, 150]),
    ]:
        with pytest.raises(ValueError): associate(altered)


def test_midpoint_is_utc_and_conflicting_duplicate_labels_are_unresolved():
    row = {"ra_obs": "12.3", "dec_obs": "-5", "mjdobs": "60000", "exptime": "60",
           "dateobs": "2023-02-25 00:00:00", "expid": "1", "mpcid": "12345"}
    detections, labels, _ = normalize([row, {**row, "mpcid": "67890"}])
    assert len(detections) == 1 and not next(iter(labels.values()))
    assert detections[0]["mjd_utc"] == pytest.approx(60000 + 30/86400, abs=1e-10)
    assert set(detections[0]) == {"id", "exposure", "ra", "dec", "mjd_utc"}
    with pytest.raises(ArchiveError): normalize([{**row, "mjdobs": "60001"}])


def test_archive_cache_detects_changed_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr("app.asteroids.archive.download", lambda *a, **k: b"ra,dec\n1,2\n")
    rows, provenance = query("select ra,dec from example", tmp_path)
    assert rows == [{"ra":"1", "dec":"2"}]
    assert provenance["sha256"]
    next(tmp_path.glob('*.csv')).write_text('ra,dec\n3,4\n')
    with pytest.raises(ArchiveError, match="checksum"): query("select ra,dec from example", tmp_path)


def test_wrong_night_and_coadded_images_cannot_substitute_for_exposures(tmp_path, monkeypatch):
    from astropy.table import Table
    table = Table(rows=[['image','Stack','2023-02-25T00:00:00'], ['image','InstCal','2023-02-26T00:00:00']], names=['prodtype','proctype','date_obs'])
    monkeypatch.setattr("app.asteroids.archive.image_metadata", lambda *args: table)
    with pytest.raises(ArchiveError, match="unavailable"):
        prepare_images([{**moving()[0],"exptime":60}], tmp_path)
    assert not (tmp_path / 'frame-0.png').exists()


def fixture(tmp_path):
    owner, stranger, job = [str(uuid4()) for _ in range(3)]
    manager = AsteroidManager(root=tmp_path)
    path = manager.directory(owner, job)
    atomic_json(path/'job.json', {'id':job,'dataset':'DECam','state':'ready','created_at':'2026-01-01'})
    atomic_json(path/'result.json', {'tracks':[{'id':'a'*20,'observations':moving(),'images':{'state':'not_loaded'}}]})
    def authorize(authorization: str | None = Header(default=None)):
        if authorization != 'Bearer service-test': raise HTTPException(401)
    app = FastAPI(); app.include_router(router(manager,authorize))
    return manager, TestClient(app), owner, stranger, job


def test_owner_scoping_private_frames_exports_reviews_and_strict_requests(tmp_path):
    manager, client, owner, stranger, job = fixture(tmp_path)
    headers={'Authorization':'Bearer service-test'}
    prefix=f'/asteroids/{owner}/jobs/{job}'
    assert client.get(prefix).status_code == 401
    assert client.get(prefix,headers=headers).headers['cache-control']=='private, no-store'
    for suffix in ['', '/export', '/tracks/'+ 'a'*20+'/frames/0', '/tracks/'+ 'a'*20+'/frames/0/pixels']:
        assert client.get(f'/asteroids/{stranger}/jobs/{job}'+suffix,headers=headers).status_code==404
    review=prefix+'/tracks/'+'a'*20+'/review'
    assert client.post(review,json={'decision':'keep','owner':stranger},headers=headers).status_code==422
    assert client.post(review,json={'decision':'confirmed_discovery'},headers=headers).status_code==422
    assert client.post(review,json={'decision':'keep','observer_code':'TEST','reviewer_id':owner},headers=headers).status_code==200
    evidence=client.get(prefix+'/export',headers=headers).json()
    assert evidence['result']['tracks'][0]['review']['decision']=='keep'
    assert client.post(prefix+'/tracks/'+'b'*20+'/images',headers=headers).status_code==404
    assert client.get(prefix+'/tracks/'+'a'*20+'/frames/0',headers=headers).status_code==404
    assert client.delete(f'/asteroids/{stranger}/jobs/{job}',headers=headers).status_code==404
    assert manager.directory(owner,job).exists()


def test_single_queue_supervisor_and_interrupted_image_recovery(tmp_path):
    manager, _, owner, _, job = fixture(tmp_path)
    atomic_json(manager.directory(owner,job)/('a'*20)/'images.json',{'state':'loading'})
    manager.observations_busy=lambda:True
    second=AsteroidManager(root=tmp_path)
    try:
        manager.start(); second.start()
        assert manager.thread.is_alive() and second.thread is None
        assert manager.get(owner,job)['result']['tracks'][0]['images']['state']=='queued'
        with pytest.raises(ArchiveError, match="Wait"):
            manager.delete(owner,job)
    finally:
        second.stop(); manager.stop()


def test_a_clearly_better_track_keeps_a_sighting_a_short_chance_alignment_shares():
    times = [0, 5, 10, 15, 20, 25, 30, 35]
    real = moving(ra=10, dec=0, times=times)
    # Three unrelated detections line up, moving north, with the real object's last sighting.
    last = real[-1]
    junk = [{"id": f"j-{i}", "exposure": str(i), "mjd_utc": 60000 + times[i] / 1440,
             "ra": last["ra"], "dec": last["dec"] - 40 * (times[-1] - times[i]) / 60 / 3600} for i in range(3)]
    result = associate(real + junk)
    assert [len(t["detection_ids"]) for t in result["tracks"]] == [8] and result["ambiguous_tracks"] == 1
    assert all(i.startswith("m-") for i in result["tracks"][0]["detection_ids"])
    # A rival only one sighting shorter still withholds both.
    longer = [{**d, "id": f"k-{i}"} for i, d in enumerate(
        {"exposure": str(i), "mjd_utc": 60000 + times[i] / 1440, "ra": last["ra"],
         "dec": last["dec"] - 40 * (times[-1] - times[i]) / 60 / 3600} for i in range(6))]
    assert associate(real + longer)["tracks"] == []
