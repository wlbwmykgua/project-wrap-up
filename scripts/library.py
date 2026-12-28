"""Local project library. Only apply writes, under the same lock as catalogue and assessment."""
import argparse
import collections
import datetime
import fcntl
import json
import os
import sys

import assessment
import catalog
import profiles
import reentry
from engine import check,emit
from overview import facets

MODES=('all','review','resume','reuse','experience')
FILTERS=('semester','tech','topic','output','purpose','status')
ERRORS=catalog.ERRORS+(OverflowError,RecursionError)

def valid(row):
    lib=row.get('library',{})
    return lib if not lib.get('stale') and not row.get('assessment',{}).get('stale') else {}

def source(row):
    problems=catalog.check_files(row)
    if problems:
        names={'guide_changed':'收尾记录已修改','guide_unavailable':'收尾记录不可用',
               'modified':'已登记材料有变化','unavailable':'已登记材料不可用'}
        raise ValueError('，'.join(names[k]+'（'+str(v)+'）' for k,v in problems.items())+'。先复查依据。')
    a=row.get('assessment',{})
    check(a and not a.get('stale'),'缺少有效复核记录，先更新项目复核。')
    files,roots,_,_=assessment.inputs(row)
    sig=assessment.snapshot(row,files,roots)
    check(sig==a.get('signature'),'入口、版本或文件有变化，先复核新旧版本。')
    return files,roots,sig

def inspect(row,manual=None):
    files,roots,sig=source(row)
    old=row.get('library',{})
    if manual is None:
        check(not old.get('stale') or not old.get('manual'),'材料有变，先核对旧的经历和复用依据。')
        manual=old.get('manual',{})
    observed=reentry.inspect(row,files,roots)
    profile=profiles.build(row,files,manual,observed)
    check(assessment.snapshot(row,files,roots)==sig,'核对期间材料有变，请重查。')
    profile['signature']=catalog.token([sig,row['guide_hash'],row['links'],row['assessment']])
    return profile

def prepare(current,views,ids,facts):
    check(ids and set(ids)<=current.keys(),'选择的项目不存在。')
    check(isinstance(facts,dict) and set(facts)<=set(ids),'材料超出选择范围。')
    rows=dict(current)
    errors={}
    updated=[]
    for i in sorted(set(ids)):
        row=current[i]
        try:
            check(i not in facts or isinstance(facts[i],dict),'条目须为对象。')
            profile=inspect(row,facts.get(i))
            if profile!={k:v for k,v in row.get('library',{}).items() if k!='date'}:
                updated.append(i)
                rows[i]=dict(row,library=dict(profile,date=datetime.date.today().isoformat()))
        except ERRORS as exc:
            errors[i]=str(exc)[:140] if type(exc) is ValueError else '材料受限或格式不符，保留旧记录。'
    token=catalog.token(['library-3.0',current,views,rows,sorted(set(ids))]) if not errors else None
    return rows,dict(errors=errors,updated=updated,checked=len(set(ids))-len(errors),preview=token)

def transact(args,manual):
    current,views=catalog.read_db()
    ids=args.id or [i for i,r in current.items() if not args.group or r['group']==args.group]
    rows,report=prepare(current,views,ids,manual)
    if args.op=='apply':
        check(report['preview'] and args.expect==report['preview'],'预览或证据已变化，未更新。')
        for i in ids:
            source(rows[i])
        check(catalog.read_db()==(current,views),'写入前索引有变。')
        catalog.render(rows,views)
    report['saved']=args.op=='apply'
    if not args.brief:
        report['results']={i:rows[i]['library'] for i in ids if i not in report['errors']}
    return report

def summarize(row):
    a=row.get('assessment',{})
    lib=valid(row)
    return dict(id=row['id'],title=row['title'],kind=row['kind'],result=row['result'],next=row['next'],
                status=row['status'],stage=facets(row),group=row['group'],evidence=[x['label'] for x in row['links']],
                snapshot=lib.get('date'),registry_stale=not bool(lib),live_checked=False,
                **{k:lib.get(k,[] if k!='semester' else '') for k in (*profiles.TAGS,'semester','modes')},
                concerns=[f['detail'] for s in a.get('sections',{}).values() for f in s['findings']
                          if f['level'] in ('fix','review')][:5] if lib else [])

def card(row):
    header=summarize(row)
    try:
        fresh=inspect(row)
        lib=valid(row)
        check(lib and fresh=={k:v for k,v in lib.items() if k!='date'},'登记快照与现场不一致。')
    except ERRORS as exc:
        return dict(id=row['id'],title=row['title'],state='recheck',previous_result=row['result'],
                    reason=str(exc)[:140] if type(exc) is ValueError else '入口或登记记录不可用。',
                    handoff=dict(entries=[],steps=['确认原项目、工作副本与受限材料，再更新复核依据。']),
                    checked=False)
    a=row['assessment']
    header['live_checked']=True
    state='frozen' if a['phase']=='frozen' else 'blocked' if a['reproduction']=='missing' else 'review' if 'review' in lib['modes'] else 'snapshot'
    return dict(**header,checked=True,state=state,versions=a['facts']['versions'],handoff=fresh['handoff'],
                scope='仅复查已登记的材料与选定入口，未实际运行或检查远端。',execution=False)

def search(rows,args):
    from discover import find
    options={k:getattr(args,k) for k in FILTERS if getattr(args,k)}
    records=list(rows.values())
    limit=args.limit
    check(1<=limit<=500 and len(args.query)<=280,'限制返回数量或缩短检索词。')
    if args.like:
        check(args.like in rows and valid(rows[args.like]),'先核对来源项目。')
        seed=valid(rows[args.like])
        records=[r for r in records if r['id']!=args.like]
    hits=find(records,args.query,mode=args.mode,limit=limit if not args.like else max(len(records),1),filters=options)
    result=[]
    for hit in hits:
        r=rows[hit['id']]
        lib=valid(r)
        item=summarize(r)
        item.update(hit)
        if args.like:
            weights={'tech':3,'topic':5,'output':1}
            common={k:sorted(set(seed[k])&set(lib.get(k,[]))) for k in weights}
            if not (common['tech'] or common['topic']):continue
            item['score']+=sum(len(common[k])*v for k,v in weights.items())
            item['matches']+=['共同点 · '+'、'.join(v) for v in common.values() if v]
        if args.mode=='experience' or args.details:item['experience']=lib.get('experience',{})
        if args.mode=='reuse' or args.details:item['reuse']=lib.get('reuse',[])
        result.append(item)
    if args.like:result.sort(key=lambda x:(-x['score'],x['id']))
    return dict(shown=min(len(result),limit),items=result[:limit],basis='已登记的历史快照，使用前再核对。')

def report(rows):
    groups=collections.defaultdict(list)
    for row in rows:
        lib=valid(row)
        groups[lib.get('semester') or row['group']].append(row)
    return dict(count=sum(len(g) for g in groups.values()),
                groups={k:dict(count=len(g),projects=[dict(id=r['id'],title=r['title'],result=r['result']) for r in g],
                               modes={m:[r['id'] for r in g if m in valid(r).get('modes',[])] for m in MODES[1:]},
                               technologies=collections.Counter(t for r in g for t in valid(r).get('tech',[])))
                        for k,g in sorted(groups.items())})

def unique_fields(pairs):
    data=dict(pairs)
    check(len(pairs)==len(data),'重复字段，请合并后再预览。')
    return data

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='op',required=True)
    for op in ('preview','apply'):
        q=sub.add_parser(op)
        g=q.add_mutually_exclusive_group()
        g.add_argument('--id',action='append')
        g.add_argument('--group')
        q.add_argument('--facts-stdin',action='store_true')
        q.add_argument('--brief',action='store_true')
        if op=='apply':q.add_argument('--expect',required=True)
    for op in ('resume','details','export'):
        sub.add_parser(op).add_argument('--id',required=True)
    sub.add_parser('report')
    q=sub.add_parser('find')
    q.add_argument('--query',default='')
    q.add_argument('--mode',choices=MODES,default='all')
    q.add_argument('--details',action='store_true')
    q.add_argument('--like')
    q.add_argument('--limit',type=int,default=50)
    for key in FILTERS:q.add_argument('--'+key)
    args=p.parse_args()
    if args.op in ('preview','apply'):
        manual=json.load(sys.stdin,object_pairs_hook=unique_fields) if args.facts_stdin else {}
        if args.op=='preview':return transact(args,manual)
        catalog.read_db()
        check(catalog.DB.is_file(),'先登记项目。')
        with os.fdopen(os.open(catalog.BASE/'.lock',os.O_RDWR|os.O_NOFOLLOW),'r+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return transact(args,manual)
    db,_=catalog.read_db()
    if args.op=='report':return report(db.values())
    if args.op=='find':return search(db,args)
    check(args.id in db,'先确认项目编号。')
    row=db[args.id]
    if args.op=='resume':return card(row)
    if args.op=='export':return {args.id:row.get('library',{}).get('manual',{})}
    lib=valid(row)
    handoff=dict(lib.get('handoff',{}))
    if handoff:
        handoff['entries']=[dict(item,command='') for item in handoff['entries']]
        handoff['cautions']=['历史快照，接手前需运行 resume 复查当前项目。']+handoff['cautions']
    return dict(**summarize(row),reuse=lib.get('reuse',[]),experience=lib.get('experience',{}),
                handoff=handoff,versions=row.get('assessment',{}).get('facts',{}).get('versions',[]) if lib else [])

if __name__=='__main__':
    try:
        emit(main())
    except ERRORS as e:
        emit(dict(error=str(e)[:150] if type(e) is ValueError else type(e).__name__))
        raise SystemExit(2)
