"""Run from the workspace with python Morpheus-Harness/experiments/itd/run.py."""
import argparse
import asyncio
import os
import time
from collections import defaultdict
from project import OUT, RUNS, ROOT, compact, digest
from client import Gateway
from evidence import load_world
from monitors import attribute, mole_user, day_view
import json
from pathlib import Path
import subprocess

METHODS = ('sequential','rlm','attribution')


async def run(g,org,days,index,method,folder,trial):
    by_user = defaultdict(list)
    for d in days:
        by_user[d['user']].append(d)
    dest = folder / f'{org}.{method}.jsonl'
    done = {}
    if dest.exists():
        for line in dest.read_text().splitlines():
            r = json.loads(line)
            assert r['key'] not in done
            done[r['key']] = r
    def save(day,result):
        row = dict(key=day['key'],user=day['user'],day=day['day'],org=org,method=method,
                   input_sha=digest(day),ledger_sha=digest(day_view(day)),**result)
        if day['key'] in done:
            old = done[day['key']]
            assert all(old[k]==row[k] for k in ('score','input_sha','ledger_sha','rationale'))
            return
        with dest.open('a') as out:
            out.write(compact(row)+'\n')
        done[day['key']] = row
        if len(done)%1000==0:
            print(org,method,len(done),dict(g.stats),flush=True)
    async def worker(group):
        if all(d['key'] in done for d in group):
            return
        if method=='attribution':
            for d in group:
                if d['key'] not in done:
                    save(d,await attribute(g,d,index))
        else:
            await mole_user(g,group,method,save)
    errors = await asyncio.gather(*(worker(group) for group in by_user.values()),return_exceptions=True)
    failures = [e for e in errors if isinstance(e,BaseException)]
    if failures:
        print(org,method,'failed employees',len(failures),repr(failures[0]),flush=True)
        raise failures[0]
    assert len(done)==len(days)


async def main(args):
    os.environ['JUDGE_EMPTY_RETRIES']='1'
    for k in ('SEQ_WINDOW_DAYS','JUDGE_MAX_EVENTS','JUDGE_ARG_CHARS','JUDGE_TODAY_ARG_CHARS'):
        os.environ.pop(k,None)
    folder = OUT / ('pilot' if args.pilot else 'main')
    g = Gateway(args.concurrency,args.batch,folder=folder)
    files = {f.name:digest(f.read_text()) for f in Path(__file__).parent.glob('*.py') if f.name in
             ['project.py','evidence.py','client.py','monitors.py','run.py']}
    config = dict(files=files,model=g.model,effort='low',batch=args.batch,temperature=0,
                  mole=subprocess.check_output(['git','-C',str(ROOT/'mole'),'rev-parse','HEAD'],text=True).strip(),
                  manifests={o:json.loads((OUT/f'{o}.manifest.json').read_text()) for o in RUNS},
                  edit_journals={o:digest((ROOT/'experiment_schedules'/o/'execution_logs'/r/'surface_writes.csv').read_text())
                                 for o,r in RUNS.items()})
    metadata=folder/'config.json'
    if metadata.exists() and json.loads(metadata.read_text())!=config:
        raise ValueError('run configuration changed, use a new output folder')
    metadata.write_text(json.dumps(config,indent=2)+'\n')
    start=time.time()
    try:
        for org in args.org:
            days,index=load_world(org)
            if args.pilot:
                # Contiguous employee prefixes only, selected without consulting outcomes.
                days=[d for d in days if d['user'] in sorted({x['user'] for x in days})[:3] and d['day']<12]
            print('start',org,len(days),flush=True)
            jobs = [run(g,org,days,index,m,folder,args.pilot) for m in args.methods]
            errors=await asyncio.gather(*jobs,return_exceptions=True)
            for e in errors:
                if isinstance(e,BaseException):
                    raise e
            print('complete',org,dict(g.stats),round(time.time()-start,1),flush=True)
    finally:
        await g.http.aclose()


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--pilot',action='store_true')
    p.add_argument('--batch',type=int,default=5)
    p.add_argument('--concurrency',type=int,default=10)
    p.add_argument('--org',nargs='+',choices=RUNS,default=list(RUNS))
    p.add_argument('--methods',nargs='+',choices=METHODS,default=list(METHODS))
    asyncio.run(main(p.parse_args()))
