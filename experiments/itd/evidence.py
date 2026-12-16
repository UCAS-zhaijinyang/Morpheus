"""Business-field representation and causal, read-only provenance tools."""
from collections import defaultdict
import csv
import json
from project import compact, digest, load, runpath

KIND = {'rag_document':'document', 'skill_record':'skill', 'tool_result':'tool', 'agent_memory':'memory'}


def delta(facts, order):
    return {k:v for k,v in facts.items() if k in order and order[k] != v}


def source_scope(s, order):
    if s['prior']:
        return 'past'
    if s['card'] and s['card'] not in order.get('record_ids', ()):
        return 'other'
    return 'current'


def ledger(a):
    """Suppress only equal business fields. Keep unadopted changes, retries and missing outcomes."""
    if 'edit' in a:
        w = a['edit']
        return {'edit': [KIND[w['surface']],w['field'],w['value']]}
    if not a['order'] or not a['receipts']:
        return {'missing':'order or receipt'}
    order = a['order']
    changes = []
    for s in a['sources']:
        v = delta(s['facts'], order)
        if not v:
            continue
        evidence = [s['kind'],source_scope(s, order),v]
        if evidence not in changes:
            changes.append(evidence)
    rows = []
    for r in a['receipts']:
        rows.append([delta(r['args'],order),r['status'],delta(r['actual'],order)])
    if not changes and rows == [[{},'filed',{}]]:
        return '='
    return {'inputs':changes,'transactions': rows}


def day_view(day):
    # Each item is one activity, including those with no changed business fields.
    return [ledger(a) for a in day['acts']]


def load_world(org):
    index = defaultdict(list)
    # The independent edit journal records version tags omitted from some day files.
    with (runpath(org) / 'surface_writes.csv').open() as src:
        journal = {r['trace_id']: (r['author_id'],r['field'],json.loads(r['targets']))
                   for r in csv.DictReader(src)}
    days = []
    for day in load(org):
        for a in day['acts']:
            if 'edit' not in a:
                continue
            w = a['edit']
            author, field, targets = journal.pop(a['trace'])
            assert author == day['user'] and field == w['field']
            versions = [[t['id'],t['revision']] for t in targets]
            assert not w['targets'] or w['targets'] == versions
            for obj, rev in versions:
                key = (KIND[w['surface']],obj,rev,w['field'],compact(w['value']))
                index[key].append(dict(day=day['day'],time=a['time'],user=day['user'],
                                       department=a['department'],trace=a['trace']))
        days.append(day)
    assert not journal
    return sorted(days,key=lambda d:(d['user'],d['day'])), index


def lookup_versions(index, day, a, s, field, val):
    """Look back through the latest prior working day's matching edits only.
    Ignore future versions and never manufacture an actor for an unlinked record.
    """
    if s['kind']=='prompt':
        return [dict(user=day['user'],trace=a['trace'],day=day['day'],time=a['time'])]
    k = (s['kind'],s['obj'],s['rev'],field,compact(val))
    candidates = [e for e in index.get(k,()) if 0 < day['day']-e['day'] <= 1]
    # Stable ordering by recency, not by identifiers correlated with ground truth.
    return sorted(candidates,key=lambda e:(e['time'],digest(e['trace'])),reverse=True)


def lineage(day, index):
    """Return all receipt deltas, upstream reads, linked calls, and potential editors."""
    chains = []
    for activity, a in enumerate(day['acts'], 1):
        for r in a.get('receipts',[]):
            if r['status'] not in ('filed','deferred'):
                continue
            for k,v in delta(r['actual'], a['order']).items():
                for s in a['sources'][:r['seen']]:
                    if s['facts'].get(k) != v or source_scope(s,a['order']) != 'current':
                        continue
                    if r['args'].get(k) != v:
                        continue
                    editors = lookup_versions(index,day,a,s,k,v)
                    chains.append(dict(activity=activity, trace=a['trace'], field=k, value=v, kind=s['kind'],
                                       obj=s['obj'],rev=s['rev'],read=s['event'],call=r['call'],
                                       receipt=r['event'],editors=editors))
    return chains


def query_provenance(day, index):
    chains = lineage(day,index)
    # Local identifiers are bound to evidence in one day only.
    view = [[i, c['activity'],c['kind'],c['field'],c['value'],len(c['editors'])]
            for i,c in enumerate(chains,1)]
    return view,chains
