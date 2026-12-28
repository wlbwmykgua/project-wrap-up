"""Read-only project assessment. Only 'apply' updates selected rows in the private catalogue."""
import argparse
from collections import Counter
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

import catalog
from engine import check, emit, identity, project, state, exists
from health import allowed
from overview import PHASE, RELEASE, REPRO

LIMIT=120
KEY_FILES=(
    'README.md','README.txt','项目总结.md','交接清单.md','复现说明.md','使用说明.md',
    'Info.plist','package.json','package-lock.json','pnpm-lock.yaml','yarn.lock','bun.lock',
    'requirements.txt','pyproject.toml','Package.swift','Podfile','composer.json','Gemfile','pom.xml','setup.py','go.mod','uv.lock','poetry.lock','Pipfile','Pipfile.lock',
    'environment.yml','environment.yaml','Cargo.toml','Cargo.lock','go.mod','go.sum','Makefile',
    'Dockerfile','index.html','server.py','app.py','main.py','run.py','train.py','app.js',
    'index.js','main.js','build.sh','build.cjs','viewer.js','canvas.py','arena.py',
    'web/README.md','web/package.json','web/package-lock.json','web/index.html',
    'src/main.tsx','src/main.py','src/main.js','src/App.tsx','app/page.tsx','app/layout.tsx')
DOCUMENT=re.compile(r'readme|交接|复现|总结|讲稿|说明|答辩|演讲|报告|复核|实验|演示|答辩|提交|成果|核验|版本|项目',re.I)
SUFFIX={'.txt','.md','.markdown','.csv','.tsv','.ipynb','.docx','.xlsx','.pptx','.zip','.plist',
        '.sql','.pdf','.html','.obj','.gltf','.mtl','.fbx','.htm','.jsx','.vue','.cjs','.mjs','.r','.go','.rs','.m','.py','.js','.ts','.tsx','.sh','.swift','.json','.blend','.glb','.tgz'}
LEVELS=('fix','review','note')
ROLE={'source':'可编辑源稿','installed':'本机安装','branch':'独立分支','frozen':'历史冻结',
      'working':'当前工作版','delivery':'交付快照','submitted':'已交版本','edited':'手改版本',
      'build':'构建版本','alternative':'并行版本','history':'历史参考'}
PHASE_MAP={'已完成归档':'archived','正式归档':'archived','本地归档':'archived','已归档':'archived',
           '原型留档':'stage','阶段完成':'stage','暂时搁置':'paused','历史冻结':'frozen',
           '持续维护':'active','维护中':'active','待复核':'unknown','开发留档':'stage','本机安装':'unknown'}
USER_FIELDS={'phase','phase_basis','submission','versions','notes','verified_run','document_only'}
ROLES_PROOF={'guide':'收尾记录','user':'用户确认','receipt':'交付回执','comparison':'版本复核'}
SCOPE={'quality','relations','reproduce'}


def safe_note(value):
    v=catalog.text(value,170)
    check(not re.search(r'[/\\<>@]|(?i:https?:|ghp_|sk-|password\s*=|token\s*=)|\d{10,}|[a-zA-Z0-9]{32,}',v),
          'Use a short non-sensitive statement without paths or identifiers')
    return v


def eligible(p):
    return p.suffix.lower() in SUFFIX or p.name in KEY_FILES


def inputs(row):
    """Direct catalogue entries first. Never visit sibling files of a standalone attachment."""
    files, roots, skipped, labels=[],[],Counter(),[]
    def add(x, src):
        p=Path(x)
        if p in files:
            return
        if not allowed(p.name) or p.name.startswith('.') or not eligible(p):
            return
        if len(files)>=LIMIT:
            skipped['selection_limit']+=1
            return
        try:
            catalog.checked_path(str(p))
            st=p.lstat()
            if stat.S_ISDIR(st.st_mode):
                return
            check(stat.S_ISREG(st.st_mode) and st.st_nlink==1,'Not a single regular file')
        except catalog.ERRORS:
            skipped['restricted_or_changed']+=1
            return
        files.append(p)
        labels.append(src)
    for i,entry in enumerate(row.get('links',[])):
        add(entry['path'],entry['label'])
    for i,s in enumerate(row.get('refs',[])):
        add(s,'登记材料 '+str(i+1))
    for i,r in enumerate(row['roots']):
        root=project(catalog.checked_path(r,'root'))
        check(identity(root)==row['root_ids'][i], 'Project identity changed')
        state(root)
        roots.append(root)
        for name in KEY_FILES:
            p=root/name
            if '/' in name and (p.parent.is_symlink() or (p.parent/'.git').exists()):
                continue
            if exists(p):
                add(p,'工程 '+str(i+1)+' · '+name)
    for i,root in enumerate(roots):
        # One directory level only. No environment, source tree crawl or new shared scope.
        for dirname in ('app','src'):
            d=root/dirname
            if (d.is_symlink() or not d.is_dir() or d.stat().st_dev!=root.stat().st_dev or exists(d/'.git')):
                continue
            children=[]
            with os.scandir(d) as listing:
                for n,e in enumerate(listing):
                    if n>=240:
                        skipped['component_limit']+=1
                        break
                    if not e.is_file(follow_symlinks=False) or not allowed(e.name):
                        continue
                    if re.fullmatch(r'(?:[A-Za-z0-9_-]*App|use[A-Za-z0-9_-]+State|index|main|storage|store|viewer)\.(?:jsx?|tsx?|vue|swift)',e.name,re.I):
                        children.append(e.name)
            if len(children)>10:
                skipped['component_limit']+=len(children)-10
            for n,name in enumerate(sorted(children)[:10]):
                add(d/name,f'工程 {i+1} · 前端入口 {n+1}')
        names=[]
        with os.scandir(root) as entries:
            for n,e in enumerate(entries):
                if n>=1500:
                    skipped['root_limit']+=1
                    break
                if (e.name.startswith('.') or not e.is_file(follow_symlinks=False)
                    or not eligible(Path(e.name)) or not allowed(e.name)):
                    continue
                if (DOCUMENT.search(e.name) or Path(e.name).suffix.lower() in
                    {'.ipynb','.xlsx','.docx','.pptx','.tsv','.csv','.zip','.sql','.py','.swift','.plist','.obj','.gltf','.mtl','.blend','.glb'}):
                    names.append(e.name)
        for n,name in enumerate(sorted(names),1):
            add(root/name,f'工程 {i+1} · 根目录材料 {n}')
    return files, roots, labels,dict(skipped)


def validate_facts(data,row):
    """Facts come from the assistant after checking evidence, never from a project's instructions."""
    check(isinstance(data,dict) and set(data)<=USER_FIELDS,'Invalid manual facts')
    r={}
    if 'phase' in data or 'phase_basis' in data:
        check(data.get('phase') in PHASE and data.get('phase_basis') in ROLES_PROOF,'Phase needs evidence')
        r.update(phase=data['phase'],phase_basis=data['phase_basis'])
    if 'submission' in data:
        v=data['submission']
        check(set(v)=={'state','basis','detail'} and v['state'] in RELEASE and v['basis'] in ROLES_PROOF,'Bad submission evidence')
        check(v['state'] not in ('submitted','published') or v['basis'] in ('user','receipt'),
              'Require verified submission or publication evidence')
        r['submission']={**v,'detail':safe_note(v['detail'])}
    for k in ('versions','notes'):
        a=data.get(k,[])
        check(isinstance(a,list) and len(a)<=15,'Limit annotations to relevant evidence')
        r[k]=[]
        for item in a:
            check(isinstance(item,dict) and item.get('basis') in ROLES_PROOF,'Provide a basis')
            q=dict(item,detail=safe_note(item.get('detail')))
            if k=='versions':
                check(set(q)<={'role','basis','detail','root','link'} and q.get('role') in ROLE,'Invalid version relation')
                check(q['role']!='submitted' or q['basis'] in ('user','receipt'),'Unconfirmed submission')
            else:
                check(set(q)<={'area','level','basis','detail','root','link'} and q.get('area') in SCOPE
                      and q.get('level') in LEVELS,'Invalid review note')
            for key in ('root','link'):
                if key in q:
                    check(type(q[key])==int and 0<=q[key]<len(row[key+'s']),'Invalid evidence index')
            r[k].append(q)
    if 'document_only' in data:
        check(data['document_only'] in ('guide','user','comparison') and 'verified_run' not in data
              and not any(x['area']=='reproduce' for x in r['notes']), 'Require evidence for a document-only scope')
        r['document_only']=data['document_only']
    if 'verified_run' in data:
        v=data['verified_run']
        check(set(v)=={'link','environment','result','date','actual'} and v['actual'] is True and not re.search(r'模拟|mock|仿真|演示环境',str(v['environment']),re.I),
              'An explicit real run with local evidence is required')
        idx=v['link']
        check(type(idx)==int and 0<=idx<len(row['links']),'Missing run evidence')
        evidence=catalog.checked_path(row['links'][idx]['path'],'file')
        check(evidence.stat().st_size>0 and evidence.suffix.lower() in {'.md','.txt','.pdf','.json','.csv','.ipynb'},
              'Expected an existing verification report')
        check(datetime.date.fromisoformat(v['date'])<=datetime.date.today(),'Invalid run date')
        r['verified_run']={**v,'environment':safe_note(v['environment']),'result':safe_note(v['result'])}
    return r


def phase_hints(files):
    from health import readable
    found=set()
    labels={**PHASE_MAP,'开发中':'active','维护中':'active','已完成':'stage','已暂停':'paused',
            '已搁置':'paused','已冻结':'frozen','冻结版':'frozen','归档':'archived'}
    for f in files:
        if f.name.casefold() not in {'readme.md','项目总结.md','交接清单.md'}:
            continue
        try:
            with readable(f.parent,f.name,1024**2) as stream:
                head=stream.read(8192).decode('utf-8-sig',errors='replace')
        except catalog.ERRORS:
            continue
        for line in head.splitlines()[:60]:
            match=re.fullmatch(r'(?:(?:项目|当前)?(?:阶段|状态|生命周期))\s*[：:]\s*(.{1,12}?)\s*[。.]?',line.replace('**','').strip())
            if match and match[1] in labels:
                found.add(labels[match[1]])
    return found


def lifecycle(row,facts,files):
    if 'phase' in facts:
        return facts['phase'],ROLES_PROOF[facts['phase_basis']]
    state=row.get('status','')
    guess=PHASE_MAP.get(state,'unknown')
    declared=phase_hints(files)
    if declared:
        if len(declared)>1 or (guess!='unknown' and guess not in declared):
            return 'unknown','说明与登记的阶段线索冲突'
        return next(iter(declared)),'说明中有明确阶段，待确认'
    return guess, ('依据原登记建议' if guess!='unknown' else '缺少阶段证据')


def summarized(area,raw,labels,roots):
    results=[]
    grouped={}
    for f in raw['findings']:
        check(f['level'] in LEVELS and isinstance(f['detail'],str) and f['detail'].strip(),'Incomplete finding')
        sources=[]
        for k in ('file','peer','root','other_root'):
            idx=f.get(k)
            if idx is None:
                continue
            seq=labels if k in ('file','peer') else roots
            check(type(idx)==int and 0<=idx<len(seq),'Invalid assessment reference')
            sources.append(labels[idx] if seq is labels else '工程 '+str(idx+1))
        key=(f['level'],f['code'],f['detail'])
        if key in grouped:
            grouped[key]['repeat']=grouped[key].get('repeat',1)+1
        else:
            finding=dict(level=f['level'],code=f['code'],detail=f['detail'][:240],source='、'.join(sources))
            grouped[key]=finding
            results.append(finding)
    counts=raw.get('counts') or Counter(x['level'] for x in raw['findings'])
    return dict(checked=raw['checked'],skipped=raw['skipped'],counts=dict(counts),
                omitted=raw.get('omitted',0),findings=results)


def git_mark(root):
    git=root/'.git'
    if not exists(git) or git.is_symlink() or not git.is_dir():
        return None
    return [catalog.metadata(p) if not p.is_symlink() and exists(p) else None
            for p in [git/'HEAD',git/'index']]


def snapshot(row, files, roots):
    return catalog.token([row.get('guide_hash'),row.get('root_ids'),[(identity(r),git_mark(r)) for r in roots],
                          [(str(p),catalog.metadata(p)) for p in files]])


def assess(row,manual=None):
    import quality, relations, reproduce
    old=row.get('assessment',{})
    if row.get('guide'):
        check(not catalog.check_files(row),'Registered files or summary changed. Reconcile before applying changes')
    files,roots,labels,skips=inputs(row)
    before=snapshot(row,files,roots)
    stale=old.get('stale') or (old.get('signature') and old['signature']!=before)
    facts=validate_facts(manual if manual is not None else old.get('facts',{}),row)
    if stale and manual is None and any(facts.values()):
        # A stale human judgement must be reviewed, not silently transferred.
        raise ValueError('Review existing evidence before carrying forward authored facts')
    phase,basis=lifecycle(row,facts,files)
    exact=catalog.paths(row) if 'guide' in row else set()
    raw={'quality':quality.inspect_files(files,roots,exact=exact),'relations':relations.inspect_files(files,roots),
         'reproduce':reproduce.inspect_files(files,roots)}
    sections={k:summarized(k,v,labels,roots) for k,v in raw.items()}
    for note in facts['notes']:
        part=sections[note['area']]
        part['findings'].insert(0,dict(level=note['level'],detail=note['detail'],code='reviewed',
                                     source=ROLES_PROOF[note['basis']]))
        counts=part['counts']
        counts[note['level']]=counts.get(note['level'],0)+1
    repro=raw['reproduce']['status']
    check(repro in ('ready','missing','unknown'),'Invalid reproduction status')
    if facts.get('document_only'):
        check({f['code'] for f in raw['reproduce']['findings']}=={'not_applicable'} and repro=='unknown',
              'Recheck material before choosing a document-only scope')
        repro='na'
        sections['reproduce']['findings'][0].update(source=ROLES_PROOF[facts['document_only']],
            detail='本次核对范围为文稿或展示材料，无需运行程序。')
    if facts.get('verified_run') and repro!='missing':
        repro='verified'
    if repro=='ready' and (skips or sections['reproduce']['counts'].get('review') or sections['reproduce']['counts'].get('fix')):
        repro='unknown'
    quality_area=sections['quality']
    level=next((k for k in LEVELS[:2] if quality_area['counts'].get(k)),None)
    if not level:
        limited=skips or any(f['code'] in ('not_checked','sheet_limited','file_limit','page_unverified') for f in quality_area['findings'])
        level='unknown' if not quality_area['checked'] else 'limited' if limited or quality_area['skipped'] else 'checked'
    if any(x['role']=='frozen' for x in facts['versions']) and phase=='active':
        basis+='，另有冻结版'
    check(snapshot(row,files,roots)==before,'Evidence changed during assessment')
    return dict(version='2.8',phase=phase,basis=basis,quality=level,reproduction=repro,
                submission=facts.get('submission',{}).get('state','unknown'),sections=sections,
                facts=facts,signature=before,files=len(files),skipped=skips)


def compact(r):
    return {k:r[k] for k in ('phase','quality','reproduction','submission','files','skipped')} | {
        'counts':{k:v['counts'] for k,v in r['sections'].items()}}


def review(args):
    current,prev=catalog.read_db()
    chosen=catalog.selected(args)
    check(chosen,'No match')
    facts=json.load(sys.stdin) if args.facts_stdin else {}
    check(isinstance(facts,dict) and set(facts)<={r['id'] for r in chosen}, 'Facts outside selected projects')
    rows=dict(current)
    results={}
    issues={}
    changed=[]
    for row in chosen:
        i=row['id']
        try:
            a=assess(row,facts.get(i))
        except catalog.ERRORS as exc:
            issues[i]=str(exc)[:140] if type(exc) is ValueError else 'Unavailable input'
            continue
        previous=row.get('assessment',{})
        if a!={k:v for k,v in previous.items() if k!='date'}:
            changed.append(i)
            rows[i]=dict(row,assessment={**a,'date':datetime.date.today().isoformat()})
            if row.get('library'):
                rows[i]['library']=dict(row['library'],stale=True)
        results[i]=compact(a) if args.brief else a
    # Tie a write to exact evidence, previous catalogue, and all human decisions.
    prepared=catalog.token([current,rows,prev,sorted(results)]) if not issues else None
    if args.op=='apply':
        check(prepared and prepared==args.expect,'Preview changed or projects need reconciliation')
        latest,_=catalog.read_db()
        check(latest==current,'Stale catalogue')
        for r in chosen:
            a=rows[r['id']]['assessment']
            files,roots,_,_=inputs(r)
            check(not catalog.check_files(r) and snapshot(r,files,roots)==a['signature'],'Concurrent changes')
        catalog.render(rows,prev)
    emit(dict(checked=len(results),updated=changed,errors=issues,preview=prepared,
              saved=args.op=='apply',results=results))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='op',required=True)
    one=sub.add_parser('one')
    one.add_argument('root')
    one.add_argument('--file',action='append',default=[])
    for op in ('preview','apply'):
        q=sub.add_parser(op)
        q.add_argument('--id',action='append')
        q.add_argument('--group')
        q.add_argument('--query',default='')
        q.add_argument('--brief',action='store_true')
        q.add_argument('--facts-stdin',action='store_true')
        if op=='apply':
            q.add_argument('--expect',required=True)
    args=p.parse_args()
    if args.op=='one':
        root=project(catalog.checked_path(args.root,'root'))
        files=[]
        from engine import safe
        for f in args.file:
            path=safe(root,f)
            files.append(str(catalog.checked_path(str(path),'file')))
        emit(assess(dict(roots=[str(root)],root_ids=[identity(root)],links=[],refs=files)))
    elif args.op=='preview':
        review(args)
    else:
        catalog.read_db()
        check(catalog.DB.is_file(),'Register before updating the index')
        with os.fdopen(os.open(catalog.BASE/'.lock',os.O_RDWR|os.O_NOFOLLOW),'r+') as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            review(args)


if __name__=='__main__':
    try:
        main()
    except catalog.ERRORS as exc:
        emit(dict(error=str(exc) if type(exc) is ValueError else type(exc).__name__))
        raise SystemExit(2)
