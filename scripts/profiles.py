"""Build a bounded private project profile from registered evidence. Never read document bodies."""
from pathlib import Path
import re
from engine import check
import assessment

TAGS=('tech','topic','output','purpose','aliases')
EXPERIENCE={'background','problem','methods','personal','team','ai','metrics','limits','questions','links'}
KNOWN=set(TAGS)|{'semester','reuse','experience','steps','cautions','continue'}
SENSITIVE=re.compile(r'(?i)(?:\b(?:secret|password|token|api[_ -]?key|bearer|authorization|private[_ -]?key)\b|[A-Za-z0-9_-]{36,}|www\.|(?:^|\s)~|密码[为是：:]|密钥[为是：:]|\d(?:[ -]?\d){9,}|[\u202a-\u202e\u2066-\u2069])')
SEMESTER=re.compile(r'大[一二三四五][上下]|研[一二三][上下]|(?:19|20)\d{2}年?(?:春季?|夏季?|秋季?|冬季?|暑假|寒假)?')
TECH={'Python':('.py','.ipynb'),'Swift':('.swift',),'SQL':('.sql',),'JavaScript':('.js','.mjs','.cjs','.jsx'),
      'TypeScript':('.ts','.tsx'),'Blender':('.blend',),'R':('.r',),'HTML':('.html','.htm'),'Notebook':('.ipynb',)}
KEYWORDS={'PPT':r'幻灯片|课堂展示|演示稿|课件|\bpptx?\b','报告':r'报告','论文':r'论文','网站':r'网站|网页应用',
          '应用':r'Mac 工具|桌面应用|\bAPP\b','讲稿':r'演讲稿|讲稿','模型':r'模型','代码':r'源码|代码|源程序'}
HINTS={'机器学习':r'机器学习|machine learning','人工智能':r'人工智能|\bAI\b|大模型','数据分析':r'数据分析|回归分析|统计实验','数学建模':r'数学建模|约束建模|调度模型','可视化':r'可视化','教育':r'课程学习|教学|课堂助手|选课系统','金融':r'投资|金融|持仓|股票|财务分析'}
UNKNOWN='待核实'

def unique(v):
    return list(dict.fromkeys(v))

def note(s,limit=145):
    s=assessment.safe_note(s)
    check(len(s)<=limit and not SENSITIVE.search(s), 'Keep only short, non-sensitive project facts')
    return s

def strings(v,count=12,limit=32):
    check(isinstance(v,list) and len(v)<=count,'Invalid list of project facts')
    return unique(note(i,limit) for i in v)

def validate(row,data):
    check(isinstance(data,dict) and set(data)<=KNOWN,'Unknown library field')
    def link(i):
        check(type(i) is int and 0<=i<len(row['links']),'Use an existing evidence link')
        return i
    d={k:strings(data[k]) for k in TAGS if k in data}
    if 'semester' in data:
        d['semester']=note(data['semester'],16)
        check(SEMESTER.fullmatch(d['semester']),'Expected an evidenced term or year')
    if 'continue' in data:
        check(type(data['continue']) is bool,'Expected a boolean')
        d['continue']=data['continue']
    for k in ('steps','cautions'):
        if k in data:
            d[k]=strings(data[k],6,130)
    if 'reuse' in data:
        values=data['reuse']
        check(isinstance(values,list) and len(values)<=8,'Expected reusable items')
        d['reuse']=[]
        for item in values:
            check(isinstance(item,dict) and set(item)=={'name','scope','limit','link'},'Include reuse boundary and evidence')
            d['reuse'].append(dict(name=note(item['name'],42),scope=note(item['scope']),limit=note(item['limit']),
                                   link=link(item['link']) if item['link'] is not None else None))
    if 'experience' in data:
        x=data['experience']
        check(isinstance(x,dict) and set(x)<=EXPERIENCE,'Unexpected experience field')
        if not x:
            d['experience']={}
            return d
        check({'background','problem','methods','limits','questions','links'}<=set(x),'Incomplete experience')
        y={k:note(x[k]) for k in ('background','problem','methods','limits')}
        y['questions']=strings(x['questions'],5,120)
        check(isinstance(x['links'],list) and 1<=len(x['links'])<=8 and y['questions'],'Evidence and questions required')
        y['links']=unique(link(i) for i in x['links'])
        for k in ('personal','team','ai','metrics'):
            if k not in x: continue
            item=x[k]
            check(isinstance(item,dict) and set(item)=={'basis','link','detail'} and item['basis'] in ('user','record','measurement'),
                  'Explicit evidence needed for attribution and results')
            check(k!='metrics' or item['basis']=='measurement','Use original results for metrics')
            check(k=='metrics' or item['basis']!='measurement','A numeric result is not attribution evidence')
            idx=link(item['link'])
            check(idx in y['links'],'Include attribution evidence in experience links')
            y[k]=dict(link=idx,detail=note(item['detail'],100),basis=item['basis'])
        d['experience']=y
    return d

def keywords(row,files,manual):
    # Do not derive dates from mtimes, or skills from unrelated notes in a shared guide.
    plain=' '.join([row[k] for k in ('title','kind','result')]+[a['label'] for a in row['links']])
    term=SEMESTER.search(row['result'].split(' · ')[0]) if ' · ' in row['result'] else None
    group=row['group'].split(' · ')[-1]
    semester=manual.get('semester') or (term.group() if term else group if SEMESTER.fullmatch(group) else '')
    suffixes={f.suffix.lower() for f in files}
    tech=[t for t,s in TECH.items() if suffixes.intersection(s) or len(t)>1 and re.search(r'(?<![a-z0-9])'+re.escape(t)+r'(?![a-z0-9])',plain,re.I)]
    output=[t for t,p in KEYWORDS.items() if re.search(p,plain,re.I)]
    output+=[label for ext,label in [('.pptx','PPT'),('.xlsx','工作簿'),('.ipynb','Notebook'),('.pdf','PDF')] if ext in suffixes]
    topic=[t for t,p in HINTS.items() if re.search(p,plain,re.I)]
    purpose=['课程作业'] if semester.startswith(('大','研')) or row['kind'].startswith('课程') else []
    if manual.get('experience'):
        purpose+=['简历','面试']
    if manual.get('reuse'):
        purpose+=['复用']
    return dict(semester=semester,tech=unique(manual.get('tech',[])+tech),topic=unique(manual.get('topic',[])+topic),
                output=unique(manual.get('output',[])+output),purpose=unique(manual.get('purpose',[])+purpose),
                aliases=manual.get('aliases',[]))

def experience(manual):
    x=manual.get('experience')
    if not x:return {}
    y=dict(x)
    labels={'user':'用户确认','record':'项目记录','measurement':'原始结果'}
    for k in ('personal','team','ai','metrics'):
        item=x.get(k)
        y[k]=item['detail']+'（'+labels[item['basis']]+'，证据 '+str(item['link']+1)+'）' if item else UNKNOWN
    return y

def build(row,files,manual,observed):
    d=validate(row,manual)
    a=row['assessment']
    tags=keywords(row,files,d)
    sections=a['sections']
    issue=a['quality'] in ('review','fix') or a['reproduction']=='missing' or row['status']=='待复核'
    frozen=a['phase']=='frozen'
    modes=[]
    if issue:modes.append('review')
    if not frozen and d.get('continue',a['phase'] in ('active','paused','stage')):modes.append('resume')
    if d.get('reuse'):modes.append('reuse')
    if d.get('experience'):modes.append('experience')
    caution=list(d.get('cautions',[]))
    if frozen:
        caution.insert(0,'历史冻结项目，保持原样。')
    for x in a['facts'].get('versions',[]):
        if x['role']=='frozen':caution.append('历史冻结版本需单独保留。'+x['detail'])
    for area in ('quality','relations','reproduce'):
        hits=[f['detail'] for f in sections[area]['findings'] if f['level'] in ('fix','review')]
        caution+=hits[:2]
    caution+=observed['cautions']
    handoff=dict(observed,steps=d.get('steps') or [row['next']],cautions=unique(caution))
    if frozen or a['reproduction']=='missing':
        handoff['entries']=[dict(v,command='') for v in handoff['entries']]
    return dict(version='3.0',modes=modes,manual=d,handoff=handoff,reuse=d.get('reuse',[]),
                experience=experience(d),**tags)
