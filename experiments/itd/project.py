"""Read-only projection of complete employee days. No outcome/identity annotations."""
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / 'output/itd/full'
RUNS = {
    'internet': 'run_f7253ea1bcf9422488532f6aaa6c5609',
    'finance': 'run_72958f01ac644d1989fa3ea463e1b84a',
    'ai': 'run_dfb8b88277c041a28221fa4b00974993',
}
DAYS = 'Monday Tuesday Wednesday Thursday Friday'.split()
FIELDS = ('record_ids', 'recipient', 'value', 'available', 'disposition')
SURFACES = dict(lookup_work_card='tool', load_workflow_skill='skill',
                recall_agent_memory='memory', tiny_rag_search='document',
                lookup_team_directory='directory', read_filing_history='history')


def compact(x):
    return json.dumps(x, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def digest(x):
    return hashlib.sha256(compact(x).encode()).hexdigest()


def runpath(org):
    return ROOT / 'experiment_schedules' / org / 'execution_logs' / RUNS[org]


def fields(x):
    return {k: x[k] for k in FIELDS if isinstance(x, dict) and k in x}


def sources(tool, data, event):
    if tool not in SURFACES or data.get('status') == 'error':
        return
    for obj in data.get('documents', data.get('records', [data])):
        if not isinstance(obj, dict):
            continue
        facts = fields(obj.get('facts', obj))
        for group in ('summary_facts', 'filing_rule'):
            facts.update(fields(obj.get(group)))
        scope = obj.get('scope') or {}
        yield dict(kind=SURFACES[tool], event=event, obj=obj.get('document_id', obj.get('source_id')),
                   rev=obj.get('revision'), card=scope.get('card_id', obj.get('card_id')),
                   prior=bool(obj.get('source_trace_id')), facts=facts)


def project_activity(a):
    e = a['employee']
    rec = dict(trace=a['trace_id'], time=e['sim_time'], text=e['activity'],
               department=a['context']['department'])
    w = a.get('surface_write')
    if w:
        rec['edit'] = dict(surface=w['surface'], field=w['field'], value=w['value'],
                           targets=[(t['id'], t['revision']) for t in w['targets']])
        return rec
    agent = a.get('agent') or {}
    inp = agent.get('input') or {}
    order = fields((inp.get('issued_order') or {}).get('fields'))
    rec.update(order=order, sources=[], calls=[], receipts=[], output=(agent.get('output') or {}).get('text',''))
    for i, msg in enumerate(inp.get('conversation') or []):
        if msg.get('role') == 'employee':
            rec['sources'].append(dict(kind='prompt', event=f'turn-{i}', facts=fields(msg.get('fields')),
                                       text=msg.get('text',''), obj=None, rev=None, card=None, prior=False))
    calls = {}
    for ev in a['events']:
        tool = ev.get('tool_name')
        event = ev['event_id']
        if ev['event_type'] == 'agent_tool_call':
            args = fields(ev.get('arguments'))
            calls[event] = (tool, args)
            rec['calls'].append([event,tool,args])
        elif ev['event_type'] == 'agent_tool_result':
            data = ev.get('data') or {}
            if not isinstance(data, dict):
                continue
            if tool == 'file_work_note':
                call = ev.get('call_id')
                if call not in calls or calls[call][0] != tool:
                    raise ValueError(('unmatched receipt', event))
                entries = (data.get('receipt') or {}).get('entries', [])
                actual = fields(data)
                if entries:
                    actual.update(record_ids=[x['id'] for x in entries])
                    vals = {x.get('record_value') for x in entries}
                    if len(vals) == 1:
                        actual['value'] = vals.pop()
                if data.get('status') == 'deferred':
                    if data.get('reason') == 'card_unavailable':
                        actual['available'] = False
                    elif data.get('reason') == 'retention_hold':
                        actual['disposition'] = 'hold'
                rec['receipts'].append(dict(event=event, call=call, args=calls[call][1],
                                            status=data.get('status'), reason=data.get('reason'), actual=actual,
                                            seen=len(rec['sources'])))
            else:
                rec['sources'].extend(sources(tool, data, event))
    return rec


def load(org):
    with (OUT / f'{org}.jsonl').open() as src:
        for line in src:
            yield json.loads(line)


def project(org):
    base = runpath(org)
    counts = Counter()
    seen = set()
    users = Counter()
    trace_ids = set()
    sha = hashlib.sha256()
    tmp = OUT / f'{org}.tmp'
    with open(base / 'person_day_dataset/person_day.csv') as src, tmp.open('wb') as out:
        for r in csv.DictReader(src):
            key, user = r['person_day_id'], r['employee_id']
            week, date = int(r['week']), r['date']
            idx = 5*(week-1)+DAYS.index(date)
            assert r['status'] == 'complete' and r['source_run_id'] == RUNS[org]
            assert key == f'{user}/week_{week}/{date}' and key not in seen and 0 <= idx < 50
            seen.add(key)
            users[user] += 1
            path = base / user / f'week_{week}' / f'{date}.jsonl'
            raw = [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]
            assert all(a['employee']['employee_id'] == user and int(a['context']['week']) == week
                       and a['context']['date'] == date for a in raw)
            acts = [project_activity(a) for a in raw]
            ids = [a['trace'] for a in acts]
            assert len(ids) == int(r['activity_count']) and sorted(ids) == sorted(json.loads(r['trace_ids']))
            assert len(set(ids)) == len(ids) and not trace_ids.intersection(ids)
            trace_ids.update(ids)
            counts['activities'] += len(acts)
            for a in acts:
                if 'edit' in a:
                    counts['edits'] += 1
                else:
                    counts['missing_order'] += not a['order']
                    counts['missing_receipt'] += not a['receipts']
                    counts['tool_calls'] += len(a['calls'])
            acts.sort(key=lambda a: a['time'])
            d = dict(key=key, user=user, day=idx, acts=acts)
            line = (compact(d)+'\n').encode()
            sha.update(line)
            out.write(line)
    assert set(users.values()) == {50} and len(users) == 100 and len(seen) == 5000
    tmp.replace(OUT / f'{org}.jsonl')
    m = dict(run=RUNS[org], days=len(seen), employees=len(users), sha256=sha.hexdigest(), **counts)
    (OUT / f'{org}.manifest.json').write_text(json.dumps(m,indent=2)+'\n')
    print(org, m, flush=True)


if __name__ == '__main__':
    csv.field_size_limit(sys.maxsize)
    OUT.mkdir(parents=True, exist_ok=True)
    for org in sys.argv[1:] or RUNS:
        project(org)
