"""Private project catalogue. Registration is explicit. Never use it to authorize filesystem changes."""
import argparse
import collections
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import unquote, urlsplit

from engine import check, emit, exists, identity, opened, private, project, state
from health import allowed
from overview import views, assessment_line

BASE = state(Path(__file__).resolve().parent) / 'catalog'
DB = BASE / 'projects.json'
VERSION = 1
FIELDS = ('id','title','group','kind','status','result','next','guide','links','roots','refs','runs')
ID = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}')
LINK = re.compile(r'!?\]\(\s*(<[^>\n]+>|(?:[^()\n]|\([^()\n]*\))*)\)')
ERRORS = (ValueError, OSError, RuntimeError, KeyError, IndexError, TypeError, AttributeError)


def encode(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()


def token(x):
    return hashlib.sha256(encode(x)).hexdigest()


def text(x, size=150):
    check(isinstance(x, str) and 0 < len(x.strip()) <= size and not re.search(r'[\x00-\x1f\x7f]', x),
          'Expected a short, non-empty single line')
    return x.strip()


def checked_path(value, kind=None):
    """Literal local paths only. Check components before following any user supplied path."""
    # Filenames can contain non-printing bytes. JSON escapes them, and both views
    # percent-encode every href. Never allow them in labels or shell commands.
    check(isinstance(value,str) and 0<len(value)<=4096 and not any(c in value for c in ('\0','\r','\n')), 'Invalid path')
    path=Path(value)
    if any(ord(c)<32 or ord(c)==127 for c in value):
        check(kind is None and not any(ord(c)<32 or ord(c)==127 for c in str(path.parent)),
              'Nonprinting characters are allowed only in an artifact filename')
    check(path.is_absolute() and '..' not in path.parts and path.anchor == '/', 'Use canonical absolute paths')
    # On macOS a resolved temporary directory may begin with /private.
    check(allowed('/'.join(path.parts[2:] if path.parts[1:2] == ('private',) else path.parts[1:])),
          'Restricted name. Link a safe guide instead')
    check(not any(part.startswith('.') for part in path.parts), 'Hidden path')
    check(path != BASE.parent and BASE.parent not in path.parents, 'No internal metadata')
    for part in (*list(path.parents)[::-1], path):
        check(not part.is_symlink(), 'Link in registered path')
    st = path.lstat()
    if stat.S_ISDIR(st.st_mode):
        check(kind != 'file' and all(ord(c)>=32 and ord(c)!=127 for c in path.name), 'Expected regular directory name')
    else:
        check(kind != 'root' and stat.S_ISREG(st.st_mode), 'Expected directory or ordinary file')
    return path


def metadata(path):
    s = path.lstat()
    # A directory shortcut does not authorize enumerating its contents.
    return [s.st_dev,s.st_ino] if stat.S_ISDIR(s.st_mode) else [s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns]


def receipt(root, run):
    with opened(root, run) as (plan, last, _):
        count = collections.Counter(e['status'] for e in last.values())
        return dict(run=run,root=str(root),actions=len(plan['actions']),events=dict(count),
                    planned=len(plan['actions'])-len(last))


def validate(raw, old=None):
    check(isinstance(raw,dict) and set(raw)<=set(FIELDS),'Unknown field')
    row = {k:text(raw[k]) for k in FIELDS[:7]}
    check(ID.fullmatch(row['id']), 'Invalid project ID')
    check(len(row['group']) <= 28 and len(row['title']) <= 70, 'Shorter group/title required')
    guide = checked_path(raw['guide'],'file')
    check(guide.suffix.lower()=='.md' and 0 < guide.stat().st_size <= 2**20,'Expected a local Markdown guide')
    row['guide'] = str(guide)
    for key in ('roots','links','refs','runs'):
        check(isinstance(raw.get(key,[]),list), 'Expected list')
    roots = []
    for x in raw.get('roots',[]):
        r = project(checked_path(x,'root'))
        state(r)
        check(not any(p in r.parents or r in p.parents for p in roots),'Overlapping nested roots')
        if r not in roots:
            roots.append(r)
    row['roots'] = list(map(str,roots))
    row['root_ids'] = [identity(r) for r in roots]
    links = []
    for link in raw['links']:
        check(set(link)=={'label','path'}, 'Invalid shortcut')
        x = dict(label=text(link['label'],38),path=str(checked_path(link['path'])))
        if x not in links:
            links.append(x)
    check(0<len(links)<=8, 'Supply 1 to 8 shortcuts')
    row['links'] = links
    row['refs'] = sorted({str(checked_path(x)) for x in raw.get('refs',[])})
    if old:
        check(set(old['roots']) <= set(row['roots']), 'Do not drop registered roots in a partial update')
        for r, rid in zip(old['roots'],old['root_ids']):
            if r in row['roots']:
                check(rid == row['root_ids'][row['roots'].index(r)], 'Project identity changed. Review before rebinding')
        check(set(old['roots']) & set(row['roots']) or old['guide']==row['guide']
              or paths(old) & paths(row), 'Cannot silently reassign a project ID')
    runs = {i['run']:i for i in (old or {}).get('runs',[])}
    for item in raw.get('runs',[]):
        run = text(item['run'],20)
        root = project(checked_path(item['root'],'root'))
        check(str(root) in row['roots'], 'Receipt outside project')
        runs[run]=receipt(root,run)
    row['runs'] = list(runs.values())
    refs=paths(row)
    row['evidence']={str(p):metadata(p) for p in sorted(refs)}
    row['guide_hash']=hashlib.sha256(guide.read_bytes()).hexdigest()
    row['updated']=datetime.date.today().isoformat()
    if old and old.get('assessment'):
        row['assessment']=dict(old['assessment'])
        if any(row[k]!=old[k] for k in ('guide','guide_hash','evidence','roots','root_ids','links','status','result','next')):
            row['assessment']['stale']=True
    if old and old.get('library'):
        row['library']=dict(old['library'])
        if row.get('assessment',{}).get('stale') or any(row[k]!=old[k] for k in ('group','title','kind','refs')):
            row['library']['stale']=True
    return row


def paths(row):
    return {Path(s) for s in row['refs']} | {Path(l['path']) for l in row['links']}


def audit(rows):
    """Check a common summary against *explicit* targets. Do not stat unlisted paths."""
    by_doc = collections.defaultdict(set)
    for row in rows:
        by_doc[row['guide']].update(paths(row))
    result = collections.Counter()
    issues = []
    for file, permits in sorted(by_doc.items()):
        doc = checked_path(file,'file')
        check(doc.stat().st_size<=2**20, 'Oversized guide')
        body = doc.read_text(encoding='utf-8-sig')
        for line, s in enumerate(body.splitlines(),1):
            for m in LINK.finditer(s):
                href=m.group(1).strip().strip('<>')
                try:
                    u=urlsplit(href)
                    if u.scheme in ('http','https','mailto') or (not u.path and u.fragment and not u.netloc):
                        result['external_or_anchor']+=1
                        continue
                    raw=unquote(u.path, errors='strict')
                    check(raw and not (u.netloc or u.scheme or os.path.isabs(raw) or '\\' in raw), 'Nonlocal link')
                    p=Path(os.path.abspath(doc.parent/raw))
                    if not allowed(str(p)[9:] if str(p).startswith('/private/') else str(p)):
                        result['restricted']+=1
                        continue
                    check(p in permits, 'Unlisted')
                    # Reject detours through symlinks even if normalizing ".." lands on an approved file.
                    check(os.path.relpath(p,doc.parent)==os.path.normpath(raw)
                          and not any(part=='..' for part in Path(raw.lstrip('./')).parts), 'Noncanonical link')
                    checked_path(str(p))
                    result['checked']+=1
                    if doc.parent not in p.parents:
                        result['cross_directory']+=1
                except ERRORS:
                    result['review']+=1
                    issues.append(dict(document=doc.name,line=line))
    return dict(guides=len(by_doc),counts=dict(result),review=issues[:30])


def read_private(path):
    st=path.lstat()
    check(stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid() and st.st_nlink==1 and not st.st_mode&0o077,
          'Unsafe private file')
    return path.read_bytes()


def read_db(base=BASE):
    db=base/"projects.json"
    for folder in (base.parent,base):
        if exists(folder):
            private(folder)
    if not exists(db):
        return {},{}
    data=json.loads(read_private(db))
    check(data['schema']==VERSION and data['checksum']==token([data['projects'],data['views']]),
          'Catalogue edited outside this tool. Preserve and review')
    return data['projects'],data['views']


def atomic(path,data):
    fd, name=tempfile.mkstemp(dir=BASE,prefix='.write-')
    try:
        with os.fdopen(fd,'wb') as fp:
            fp.write(data)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(name,path)
    finally:
        if os.path.lexists(name):
            os.unlink(name)


def render(rows,previous):
    files=views(BASE,list(rows.values()))
    hashes={name:hashlib.sha256(data).hexdigest() for name,data in files.items()}
    for name in files:
        p=BASE/name
        if exists(p):
            prior=hashlib.sha256(read_private(p)).hexdigest()
            check(prior in {previous.get(name),hashes[name]},'Manually changed overview. Preserve edits first')
    for name,content in files.items():
        p=BASE/name
        if not exists(p) or read_private(p)!=content:
            atomic(p,content)
    data=encode(dict(schema=VERSION,projects=rows,views=hashes,checksum=token([rows,hashes])))
    if not exists(DB) or read_private(DB)!=data:
        atomic(DB,data)


def merge(doc,expect=None):
    current,prev=read_db()
    check(set(doc)=={'projects'} and isinstance(doc['projects'],list) and doc['projects'],'Expected projects')
    projects=dict(current)
    ids=[]
    for raw in doc['projects']:
        name=raw['id']
        check(name not in ids,'Combine all roots of the same project into one entry')
        ids.append(name)
        row=validate(raw,current.get(name))
        projects[name]=row
    owners={}
    receipts=set()
    for name,row in projects.items():
        for rid in row['root_ids']:
            owner=owners.setdefault(tuple(rid),name)
            check(owner==name,'Root already registered as '+owner)
        for item in row['runs']:
            check(item['run'] not in receipts,'Duplicate receipt assignment')
            receipts.add(item['run'])
    guides={projects[i]['guide'] for i in ids}
    affected=[p for p in projects.values() if p['guide'] in guides]
    report=audit(affected)
    marker=token([current,projects,report])
    if expect is not None:
        check(marker==expect, 'Stale preview. Check catalogue and project changes')
        render(projects,prev)
    return dict(saved=expect is not None,preview=marker,projects=len(projects),selected=ids,
                updated=[k for k in ids if current.get(k)!=projects[k]],audit=report,
                receipts=sum(len(p['runs']) for p in projects.values()))


def selected(args):
    projects,_=read_db()
    ids=set(args.id or [])
    check(ids<=projects.keys(), 'Unknown project ID')
    group=args.group
    words=args.query.lower().split()
    return [p for p in projects.values() if (not ids or p['id'] in ids)
            and (not group or p['group']==group)
            and all(w in (' '.join(p[k] for k in FIELDS[:7])+' '+assessment_line(p)).lower() for w in words)]


def check_files(row):
    counts=collections.Counter()
    for x,prev in row['evidence'].items():
        try:
            now=metadata(checked_path(x))
            if prev!=now:
                counts['modified']+=1
        except ERRORS:
            counts['unavailable']+=1
    try:
        doc=checked_path(row['guide'],'file')
        if doc.stat().st_size>2**20 or hashlib.sha256(doc.read_bytes()).hexdigest()!=row['guide_hash']:
            counts['guide_changed']+=1
    except ERRORS:
        counts['guide_unavailable']+=1
    return dict(counts)


def scan(rows,args):
    import history
    # Safe to reuse explicit local checks only. This never authorizes content sharing or cleanup.
    result=[]
    pending=[]
    for row in rows:
        item=dict(id=row['id'],targets=check_files(row) if 'evidence' in row else {},roots=[])
        result.append(item)
        for i,(path,rid) in enumerate(zip(row['roots'],row['root_ids'])):
            try:
                root=project(checked_path(path,'root'))
                check(identity(root)==rid,'Root changed')
                info=history.compare(root)
                data={key:info.get(key) for key in ('status','files','git_changed','counts','total_files',
                          'warning_counts','privacy_counts','archive_privacy_counts','audience','scope',
                          'unconfirmed_absences','omitted_warnings','untracked_files','git_status',
                          'skipped','errors','unverified','reused','token')}
                if info.get('token') and info.get('status') != 'unavailable':
                    pending.append((root,info['token'],data))
            except ERRORS:
                data={'status':'unavailable'}
            item['roots'].append(dict(index=i,check=data))
    marker=token([[r['id'],r['targets'],[(x['check'].get('token'),x['check']['status'])
                                       for x in r['roots']]] for r in result])
    if args.expect is not None:
        check(args.expect==marker,'Rescan before recording')
        for root,key,data in pending:
            try:
                history.record(root,key)
                data['recorded']=True
            except ERRORS:
                data['recorded']=False
    totals={}
    checks=[c['check'] for i in result for c in i['roots']]
    for group in ['warning_counts','privacy_counts','archive_privacy_counts','counts']:
        values=collections.Counter()
        for d in checks:
            values.update(d.get(group) or {})
        totals[group]=dict(values)
    totals['status']=dict(collections.Counter(d['status'] for d in checks))
    return dict(preview=marker,items=result,projects=len(rows),roots=len(checks),totals=totals,
                recorded=sum(data.get('recorded',False) for _,_,data in pending))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    subs=p.add_subparsers(dest='op',required=True)
    subs.add_parser('triage')
    subs.add_parser('preview')
    subs.add_parser('save').add_argument('--expect',required=True)
    for op in ('list','audit','scan','receipts','export'):
        q=subs.add_parser(op)
        q.add_argument('--id',action='append')
        q.add_argument('--group')
        q.add_argument('--query',default='')
        if op=='scan':
            q.add_argument('--expect')
    args=p.parse_args()
    if args.op in ('preview','save'):
        doc=json.load(sys.stdin)
        if args.op=='preview':
            return emit(merge(doc))
        BASE.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        private(BASE.parent)
        BASE.mkdir(mode=0o700,exist_ok=True)
        private(BASE)
        with os.fdopen(os.open(BASE/'.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),'r+') as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            return emit(merge(doc,args.expect))
    if args.op=='triage':
        args.expect=None
        rows={}
        seen={}
        data=json.load(sys.stdin)
        check(set(data)=={'items'} and data['items'],'Expected project items')
        for spec in data['items']:
            i=text(spec['id'])
            check(set(spec)=={'id','root'} and ID.fullmatch(i),'Expected id and root')
            r=project(checked_path(spec['root'],'root'))
            state(r)
            check(seen.setdefault(tuple(identity(r)),i)==i,'Multiple projects claim one root')
            row=rows.setdefault(i,dict(id=i,roots=[],root_ids=[]))
            if str(r) not in row['roots']:
                row['roots'].append(str(r))
                row['root_ids'].append(identity(r))
        return emit(scan(list(rows.values()),args))
    rows=selected(args)
    if args.op=='list':
        return emit(dict(projects=len(rows),items=[dict({k:r[k] for k in (*FIELDS[:7],'updated')},assessment=assessment_line(r)) for r in rows]))
    check(rows,'No matching projects')
    if args.op=='receipts':
        return emit(dict(items=[dict(id=r['id'],root=a['root'],run=a['run']) for r in rows for a in r['runs']]))
    if args.op=='export':
        return emit(dict(projects=[{**{k:r[k] for k in FIELDS if k!='runs'},
                     'runs':[dict(run=a['run'],root=a['root']) for a in r['runs']]} for r in rows]))
    if args.op=='audit':
        all_rows,_=read_db()
        full=[p for p in all_rows.values() if p['guide'] in {r['guide'] for r in rows}]
        return emit(dict(**audit(full),changed={r['id']:c for r in rows if (c:=check_files(r))}))
    if args.op=='scan':
        return emit(scan(rows,args))


if __name__=='__main__':
    try:
        main()
    except ERRORS as exc:
        emit({'error':str(exc) if type(exc) is ValueError else type(exc).__name__})
        raise SystemExit(2)
