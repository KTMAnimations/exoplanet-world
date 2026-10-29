"""Plan/apply an authorised Exomoons generation reset, with a SQLite backup.

No result, observation, contributor credit or source photometry is deleted.
This operator command is deliberately absent from public HTTP routes.
"""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/worker'))
from app.moons.store import Store,identity


def snapshot(store):
    with store.connection() as db:
        rows=db.execute('''SELECT t.target,p.name,COUNT(*) AS accepted FROM results r
            JOIN tasks t ON t.id=r.task JOIN targets p ON p.id=t.target GROUP BY t.target ORDER BY t.target''').fetchall()
    return [{**dict(row),'generation':store.generation(row['target'])} for row in rows]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True,help='Existing Exomoons ledger directory, not the global work root.')
    parser.add_argument('--plan',type=Path,required=True)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--restore',action='store_true',help='Restore the plan’s prior generations; retain later accepted work.')
    args=parser.parse_args();os.umask(0o077)
    if not (args.root/'survey.sqlite3').is_file():raise ValueError('The existing Exomoons ledger is required.')
    store=Store(args.root)
    if args.apply and args.restore:raise ValueError('Choose apply or restore.')
    if not args.apply and not args.restore:
        plan={'ledger':str(store.path.resolve()),'created':store.clock(),'targets':snapshot(store),
              'reason':'User requested fresh Exomoons analyses with Kepler coverage and complementary searches.',
              'retention':'All accepted results and contributor credit retained; old unfinished tasks superseded.'}
        plan['id']=identity(plan)
        with args.plan.open('x') as stream:json.dump(plan,stream,indent=2)
        print(json.dumps(plan,indent=2));return
    plan=json.loads(args.plan.read_text());identifier=plan['id']
    if identity({key:value for key,value in plan.items() if key!='id'})!=identifier:raise ValueError('The reset plan has changed.')
    if plan['ledger']!=str(store.path.resolve()):raise ValueError('The plan belongs to a different ledger.')
    if args.restore:
        restored=store.restore_reset(identifier)
        from app.moons.manager import Manager
        manager=Manager(store)
        for row in plan['targets']:manager.reconcile(row['target'])
        print(json.dumps(restored,indent=2));return
    previous=store.get_meta('reset:'+identifier)
    if previous:print(json.dumps(previous,indent=2));return
    if snapshot(store)!=plan['targets']:raise ValueError('Accepted work changed after planning. Review a fresh plan.')
    directory=store.root/'reset-backups';directory.mkdir(exist_ok=True)
    backup=directory/(identifier+'.sqlite3')
    with backup.open('xb'):pass
    with store.connection() as source, sqlite3.connect(backup) as destination:source.backup(destination)
    if snapshot(store)!=plan['targets']:raise ValueError('Accepted work changed during backup. Review a fresh plan.')
    audit=store.reset_completed(expected_targets=[row['target'] for row in plan['targets']],reset_id=identifier,reason=plan['reason'])
    # The periodic coordinator also reconciles these durable requests after a restart.
    from app.moons.manager import Manager
    manager=Manager(store)
    for row in plan['targets']:manager.reconcile(row['target'])
    print(json.dumps({'audit':audit,'backup':str(backup),'queued':store.summary()['tasks']},indent=2))


if __name__=='__main__':main()
