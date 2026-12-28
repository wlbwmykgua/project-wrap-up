"""Offline catalogue views. No project scripts, network requests or remote resources."""
from collections import Counter
from html import escape as h
import json
import os
from pathlib import Path
from urllib.parse import quote
import re


def url(folder, path):
    return quote(os.path.relpath(path, folder), safe="/._-")


def plain(s):
    return re.sub(r'([\\\[\]|`*~_])',r'\\\1',h(s,quote=False))


PHASE={'active':'持续维护','stage':'阶段完成','archived':'正式归档','paused':'暂时搁置','frozen':'历史冻结','unknown':'待确认'}
RELEASE={'unknown':'未核实','submitted':'已有提交凭据','published':'已有发布凭据','draft':'工作稿','local':'本地留档','na':'不适用'}
REPRO={'unknown':'复现尚未验证','na':'文稿无需运行','missing':'缺少必要条件','ready':'静态条件齐备','verified':'已实际复现'}
QUALITY={'fix':'影响使用','review':'复用前核对','checked':'所查项未见异常','unknown':'尚未验证','limited':'检查范围有限'}
SECTIONS={'quality':'成果检查','relations':'版本关系','reproduce':'复现条件'}
TIER={'fix':'影响使用','review':'复用前核对','note':'说明'}


def facets(r):
    a=r.get('assessment')
    if not a:
        return ['未评估']*3
    if a.get('stale'):
        return ['记录有变']*3
    return [PHASE[a['phase']],QUALITY[a['quality']],REPRO[a['reproduction']]]


def assessment_line(r):
    a=r.get('assessment')
    if not a:
        return ''
    if a.get('stale'):
        return '原记录已变化，需重新核对'
    return ' · '.join(facets(r))+' · 提交或发布'+RELEASE[a['submission']]


def review_text(r):
    a=r.get('assessment')
    if not a:
        return ''
    if a.get('stale'):
        return '<p class="caption">原记录有变，待重新检查。</p>'
    from assessment import ROLE, ROLES_PROOF
    facts=a['facts']
    meta='　'.join((h(a['date']),h(a['basis']),'提交或发布情况 · '+RELEASE[a['submission']],
                   '选取 '+str(a['files'])+' 份文件'))
    body=['<div class="review-info">'+meta+'</div>']
    if facts.get('submission'):
        body.append('<p>'+h(facts['submission']['detail'])+'</p>')
    if a['skipped']:
        body.append('<p>选择范围外或受限的文件共 '+str(sum(a['skipped'].values()))+' 项。</p>')
    run=facts.get('verified_run')
    if run:
        body.append('<p>上次实测 · '+h(run['date']+' · '+run['environment']+' · '+run['result'])+'</p>')
    body.append('<div class="sections">')
    for area,label in SECTIONS.items():
        section=a['sections'][area]
        body.append('<section><h3>'+label+'</h3>')
        if area=='relations':
            for v in facts['versions']:
                body.append('<p><strong>'+ROLE[v['role']]+'</strong>　'+h(v['detail'])+
                            '<span class="via"> · '+ROLES_PROOF[v['basis']]+'</span></p>')
        findings=sorted(section['findings'],key=lambda f:('fix','review','note').index(f['level']))
        for f in findings:
            source=(' · '+h(f['source'])) if f.get('source') else ''
            if f.get('repeat',1)>1:
                source+=' 等 '+str(f['repeat'])+' 处'
            body.append('<p><strong class="'+f['level']+'">'+TIER[f['level']]+'</strong>　'+h(f['detail'])+
                        '<span class="via">'+source+'</span></p>')
        if not findings and not (area=='relations' and facts['versions']):
            body.append('<p>'+('已检查的范围内未产生提醒。' if section['checked'] else '没有可核验的适用材料。')+'</p>')
        body.append('<div class="caption">检查 '+str(section['checked'])+' 项 · 跳过 '+str(section['skipped'])+' 项'+
                    (' · 另有 '+str(section['omitted'])+' 条未展开' if section['omitted'] else '')+'</div></section>')
    body.append('</div>')
    return '<div class="checks">'+''.join(body)+'</div>'


VIEWS={'':'全部项目','review':'待复核','resume':'可以继续','reuse':'可复用成果','experience':'项目经历'}
FIELDS={'background':'项目背景','problem':'核心问题','methods':'技术方法','metrics':'结果与证据',
        'personal':'本人贡献','team':'团队分工','ai':'AI 辅助','limits':'局限性'}


def current(r):
    lib=r.get('library') or {}
    if lib.get('stale') or r.get('assessment',{}).get('stale'):
        return {}
    return lib


def link(folder,path,label,cls=''):
    return '<a class="'+cls+'" href="'+url(folder,path)+'">'+h(label)+'</a>'


def material(folder,r,idx,number=False):
    if type(idx) is int and 0<=idx<len(r['links']):
        item=r['links'][idx]
        return link(folder,item['path'],(str(idx+1)+' · ' if number else '')+item['label'],'source')
    return link(folder,r['guide'],'收尾记录','source')


def bullets(items,numbered=False):
    tag='ol' if numbered else 'ul'
    return '<'+tag+'>'+''.join('<li>'+h(v)+'</li>' for v in items)+'</'+tag+'>' if items else ''


def library_text(folder,r,lib):
    if not lib:
        return '<p class="review-info">项目资料有变，接手前请重新复核。</p>' if r.get('library') else ''
    tags=[h(v) for k in ('tech','topic','output','purpose') for v in lib.get(k,[])]
    body=['<div class="topics">'+'　·　'.join(dict.fromkeys(tags))+'</div>'] if tags else []
    hand=lib.get('handoff',{})
    if hand and any(hand.values()):
        entries=[]
        for item in hand.get('entries',[]):
            parts=[]
            i=item.get('root')
            if type(i) is int and 0<=i<len(r['roots']):
                parts.append('工程 '+str(i+1))
            if item.get('location') not in ('',None,'.'):
                parts.append(h(item['location']))
            if item.get('command'):
                parts.append('<kbd>'+h(item['command'])+'</kbd>')
            if item.get('detail'):
                parts.append(h(item['detail']))
            if parts:
                entries.append('<p>'+'　'.join(parts)+'</p>')
        groups=[]
        for label,details in (('从哪里开始',''.join(entries)+bullets(hand.get('git'))),
                              ('接手前核对',bullets(hand.get('cautions'))),
                              ('建议下一步',bullets(hand.get('steps'),True))):
            if details:
                groups.append('<section><h4>'+label+'</h4>'+details+'</section>')
        if groups:
            body.append('<section class="feature resume"><h3>重新接手</h3><p class="caption">'+
                        h(lib.get('date',''))+' 登记时的快照，继续前需复查文件、版本和环境。</p>'+
                        '<div class="columns">'+''.join(groups)+'</div></section>')
    if lib.get('reuse'):
        body.append('<section class="feature reuse"><h3>可复用成果</h3><div class="assets">')
        for item in lib['reuse']:
            body.append('<div><h4>'+h(item['name'])+'</h4><p>'+h(item['scope'])+'</p>'+
                        '<p class="boundary">'+h(item['limit'])+'</p>'+material(folder,r,item.get('link'))+'</div>')
        body.append('</div><p class="caption">复制前核实授权、隐私、依赖及版本兼容性。</p></section>')
    exp=lib.get('experience')
    if exp:
        body.append('<section class="feature experience"><h3>项目经历</h3><dl>')
        for key,label in FIELDS.items():
            if exp.get(key):
                body.append('<dt>'+label+'</dt><dd>'+h(exp[key])+'</dd>')
        if exp.get('questions'):
            body.append('<dt>面试追问</dt><dd>'+bullets(exp['questions'])+'</dd>')
        evidence='　'.join(material(folder,r,i,number=True) for i in exp.get('links',[]) or [None])
        body.append('<dt>证据入口</dt><dd>'+evidence+'</dd></dl></section>')
    return ''.join(body)


def preview(r,lib):
    # Keep the overview short and change the visible excerpt with the active view.
    texts={'':r['next']}
    hand=lib.get('handoff',{})
    a=r.get('assessment',{})
    if lib and a:
        checks=a['sections']
        notes=[f['detail'] for area in ('quality','reproduce') for f in checks[area]['findings']
               if f['level']=='fix' or area=='quality' and f['level']=='review']
        if notes:
            texts['review']=notes[0]
    elif r.get('library'):
        texts['review']='项目材料已变，重新核对后再使用此前记录。'
    if hand.get('steps'):
        texts['resume']=hand['steps'][0]
    if lib.get('reuse'):
        texts['reuse']='、'.join(item['name'] for item in lib['reuse'])
    if lib.get('experience',{}).get('problem'):
        texts['experience']=lib['experience']['problem']
    return ''.join('<p data-preview="'+k+'"'+(' hidden' if k else '')+'>'+h(v)+'</p>' for k,v in texts.items())


def keywords(r,lib):
    # Index only values, excluding presentation labels and missing-evidence placeholders.
    words=[r[k] for k in ('id','title','kind','status','result','next')]
    # A multi-term group heading is not a claim that each item belongs to its last term.
    words.append(re.sub(r'[大研][一二三四五][上下]?[至到—-][大研][一二三四五][上下]?', '', r['group']))
    words.extend(x['label'] for x in r['links'])
    words.extend(facets(r))
    words.append(assessment_line(r))
    words.append(lib.get('semester',''))
    for k in ('tech','topic','output','purpose','aliases'):
        words.extend(lib.get(k,[]))
    words.extend(VIEWS[k] for k in lib.get('modes',[]) if k in VIEWS)
    hand=lib.get('handoff',{})
    for k in ('steps','cautions','git'):
        words.extend(hand.get(k,[]))
    words.extend(x[k] for x in hand.get('entries',[]) for k in ('detail','command') if x.get(k))
    for asset in lib.get('reuse',[]):
        words.extend(asset[k] for k in ('name','scope','limit'))
    exp=lib.get('experience',{})
    words.extend(exp[k] for k in FIELDS if exp.get(k) and not exp[k].startswith(('待核实','未核实','未确认')))
    words.extend(exp.get('questions',[]))
    a=r.get('assessment',{})
    if a and not a.get('stale'):
        words.extend(item['detail'] for item in a['facts']['versions'])
        words.extend(f['detail'] for section in a['sections'].values() for f in section['findings'])
    return ' '.join(dict.fromkeys(words))


def details(folder,r,lib,history):
    a=r.get('assessment',{})
    if not history and not r.get('library'):
        return ''
    label='项目详情' if lib else '查看复核'
    parts=' · '.join(facets(r)) if a else '接手前重新核对'
    return ('<details class="assessment"><summary><b>'+label+'</b>　'+h(parts)+'</summary>'+
            '<div class="report">'+history+library_text(folder,r,lib)+'</div></details>')


def views(folder,rows):
    rows=sorted(rows,key=lambda x: (x['group'],x['id']))
    groups=Counter(r['group'] for r in rows)
    num=sum(len(r['runs']) for r in rows)
    updated=max((max(r['updated'],current(r).get('date','')) for r in rows),default='—')
    intro=f"{len(rows)} 个项目 · {num} 份操作回执 · 最近登记于 {updated}"
    md=['# 个人项目总览','',intro,'','[打开可筛选的本机索引](index.html)','','复核为本地静态检查。只有历史实测记录可支持“已实际复现”。回执仅供追溯，恢复前须重新检查原件和废纸篓。请在项目总结中保存手记。']
    cards=[]
    active=None
    enabled=any(x.get('library') for x in rows)
    counts=Counter()
    for r in rows:
        cat=r['group']
        if cat!=active:
            md.extend(['','## '+plain(cat),'','| 项目 | 成果与入口 | 复用提示 | 回执 |','| --- | --- | --- | --- |'])
            active=cat
        links=r['links']
        lib=current(r)
        modes=lib.get('modes',[]) if lib else (['review'] if r.get('library') else [])
        counts.update(modes)
        semester=lib.get('semester','')
        tech=lib.get('tech',[])
        title=plain(r['id']+'　'+r['title'])
        mlinks=' · '.join('['+plain(l['label'])+']('+url(folder,l['path'])+')' for l in links)
        mreceipts=' '.join('`'+x['run']+'`' for x in r['runs']) or '—'
        history=review_text(r)
        more=[r['next']]
        if history:
            more.append(assessment_line(r))
        if lib.get('reuse'):
            more.append('可复用 · '+'、'.join(item['name'] for item in lib['reuse']))
        if r.get('library') and not lib:
            more.append('项目资料有变，接手前请重新复核。')
        taglist=' · '.join(v for v in [semester,*tech] if v)
        md.append('| ['+title+']('+url(folder,r['guide'])+')<br>'+plain(r['kind']+' · '+r['status'])+
                  ('<br>'+plain(taglist) if taglist else '')+' | '+plain(r['result'])+'<br>'+mlinks+
                  ' | '+'<br>'.join(plain(t) for t in more)+' | '+mreceipts+' |')
        m=''.join(link(folder,l['path'],l['label'],'entry') for l in links)
        g=link(folder,r['guide'],'收尾记录','guide')
        runs=' '.join('<code>'+h(x['run'])+'</code>' for x in r['runs'])
        if runs:
            runs='<details><summary>回执 × '+str(len(r['runs']))+'</summary>'+runs+'</details>'
        note=f'{len(r["roots"])} 个工程目录' if r['roots'] else '仅登记指定入口'
        phase,quality,repro=facets(r)
        subset=tech[:3]
        tags=' · '.join(h(t) for t in subset)
        if len(subset)<len(tech):
            tags+=' 等'
        if lib and semester and semester not in cat:
            note=h(semester)+'　·　'+note
        cards.append(f"""<article data-phase="{phase}" data-quality="{quality}" data-repro="{repro}" data-group="{h(cat)}" data-type="{h(r['kind'])}" data-status="{h(r['status'])}" data-modes="{h(' '.join(modes))}" data-semester="{h(semester)}" data-tech="{h(json.dumps(tech,ensure_ascii=False))}" data-search="{h(keywords(r,lib))}">
<div class="name"><div class="meta"><b>{h(r['id'])}</b>{h(cat)}　/　{h(r['kind'])}</div>
<h2>{h(r['title'])}</h2><div class="caption">{h(r['status'])}　·　{note}</div></div>
<div class="deliver"><p>{h(r['result'])}</p><div class="jump">{m}</div><div class="tags">{tags}</div></div>
<div class="follow">{preview(r,lib)}</div><div class="record">{g}{runs}</div>{details(folder,r,lib,history)}</article>""")
    def opts(labels):
        term_order=str.maketrans('一二三四五','12345')
        return ''.join(f'<option>{h(s)}</option>' for s in sorted(set(labels),key=lambda item:(item.translate(term_order),item)) if s)
    def selector(key,label,labels):
        return f'<select id="{key}" aria-label="筛选{label}"><option value="">全部{label}</option>'+opts(labels)+'</select>'
    tabs='<button aria-pressed="true" data-value="">全部 <span>'+str(len(rows))+'</span></button>'
    tabs+=''.join(f'<button aria-pressed="false" data-value="{h(cat)}">{h(cat)} <span>{n}</span></button>' for cat,n in groups.items())
    doc=Path(__file__).with_name('overview.html').read_text()
    extra=filters=views_bar=''
    if enabled:
        counts['']=len(rows)
        views_bar='<div id="views" role="group" aria-label="项目视图">'+''.join(
            '<button data-view="'+k+'" aria-pressed="'+('false' if k else 'true')+'">'+label+
            ' <span>'+str(counts[k])+'</span></button>' for k,label in VIEWS.items())+'</div>'
        filters=selector('semester','学期',(current(r).get('semester','') for r in rows))
        filters+=selector('tech','技术',(t for r in rows for t in current(r).get('tech',[])))
    if any(x.get('assessment') for x in rows):
        for i,(key,label) in enumerate((('phase','阶段'),('quality','成果检查'),('repro','复现状态'))):
            extra+=selector(key,label,(facets(r)[i] for r in rows))
    data=dict(extra=extra,intro=h(intro),filters=filters,views=views_bar,groups=tabs,
              kinds=opts(r['kind'] for r in rows),statuses=opts(r['status'] for r in rows),
              size=str(len(rows)),items='\n'.join(cards))
    doc=re.sub(r'@@(\w+)@@',lambda m:data[m[1]],doc)
    return {'个人项目总览.md': ('\n'.join(md)+'\n').encode(), 'index.html':doc.encode()}
