"""Pure local search over registered labels. No paths, transcripts or project reads."""
import re
import unicodedata

from overview import PHASE, QUALITY, RELEASE, REPRO


MODES = {'all', 'resume', 'review', 'experience', 'reuse'}
FACETS = {'semester', 'tech', 'topic', 'output', 'status', 'purpose'}
# Values in explanations are fixed labels. Never echo a query or arbitrary catalogue content.
WEIGHT = {'id': (90, '项目编号'), 'title': (42, '项目名称'), 'aliases': (36, '别名'),
          'semester': (22, '学期'), 'tech': (30, '技术'), 'topic': (28, '主题'),
          'output': (24, '成果形式'), 'status': (20, '项目状态'), 'purpose': (20, '用途'),
          'reuse': (18, '可复用内容'), 'methods': (16, '项目方法'), 'result': (12, '成果说明')}
SYNONYMS = [
    ('人工智能', 'ai'), ('机器学习', 'ml', 'machine learning'), ('深度学习', 'deep learning'),
    ('大语言模型', '大模型', 'llm'), ('文字识别', 'ocr', '光学字符识别'),
    ('网站', '网页', 'web', '站点'), ('演示文稿', 'ppt', 'pptx', '幻灯片'),
    ('javascript', 'js'), ('typescript', 'ts'), ('node.js', 'nodejs'),
    ('可视化', '数据可视化'), ('已归档', '正式归档', '本地归档'),
    ('搁置', '暂时搁置', '暂停'), ('历史冻结', '冻结版'), ('简历', '求职'),
    ('课堂作业', '课程作业'), ('课堂', '课程'), ('论文', '学术论文'), ('金融', '金融分析', '财务分析'),
    ('本地存储','浏览器存储','localstorage','本地数据保存'),
]
EQUIV = {term: group for group in SYNONYMS for term in group}
EQUIV['已完成'] = ('已完成', '正式归档', '已归档', '阶段完成', '本地归档')
EQUIV['应用'] = ('应用', 'app', '软件')
EQUIV['ai'] += ('机器学习', '深度学习', '大语言模型', '大模型', 'llm')
EQUIV['人工智能'] = EQUIV['ai']
MODE_WORDS = {
    'review': r'待复核|需要复核|需复核|还有问题|有问题|遗留问题|待解决|未解决|待核实',
    'resume': r'可以继续|还能继续|可以接手|适合继续|能继续做',
    'reuse': r'可复用(?:成果)?|可以复用|能复用|复用|可借鉴|可参考|类似的?|相似的?',
    'experience': r'项目经历|适合写进简历|写进简历|值得写|适合投|投递|实习|求职|简历|面试',
}
# Career selection is about project evidence. Never use the user's presumed authorship.
DATA = ('数据分析', '数据科学', '统计分析', '统计学', '数据可视化', '计量', '回归', '因果推断',
        '机器学习', '实验设计', '数据挖掘', '预测', '建模', 'sql', 'pandas', '分析报告')
AI = ('人工智能', 'ai', '大模型', 'llm', '模型路由', '智能体', '语音识别', 'ocr', '生成式',
      'rag', '模型评测', '机器学习', '深度学习')
PRODUCT = ('产品', '交互', '原型', '用户体验', '工作流', '网站', '网页', '应用', '工具', '界面',
           '服务设计', '评测', '对比', '功能设计', 'app', 'web')
WHEN = r'(?:大[一二三四五]|研[一二三])[上下]?|(?:19|20)[0-9]{2}年?(?:暑假|寒假|[春夏秋冬]季?)?'
COUNT = re.compile(r'(?:列出|选出|挑出|筛选|推荐|前|选|挑|给我)?\s*([0-9]{1,3}|[一二两三四五六七八九十])\s*(?:个|项(?!目)|份)')
NUM = dict(zip('一二三四五六七八九十两', [*range(1, 11), 2]))


def _norm(s):
    return ' '.join(unicodedata.normalize('NFKC', s).casefold().split())


def _contains(word, values):
    # ASCII terms such as AI and SQL cannot match "mail" and "NoSQL".
    for w in EQUIV.get(word, (word,)):
        if w.isascii():
            if any(re.search(r'(?<![a-z0-9])'+re.escape(w)+r'(?![a-z0-9])', x) for x in values):
                return True
        elif any(w in x for x in values):
            return True
    return False


def _parse(q, mode, limit):
    count = COUNT.search(q)
    if count:
        n = count[1]
        limit = min(limit, int(n) if n.isdigit() else NUM[n])
        q = q[:count.start()]+' '+q[count.end():]
    modes = {mode} if mode != 'all' else set()
    q = re.sub(r'找(?:一|几)?个(?:带有|支持|含有|有|带)?|(?:含有|支持|带有|有)(?=本地存储|浏览器存储)', ' ', q)
    q = re.sub(r'数据分析(?:师)?岗位?', '数据分析实习', q)
    q = re.sub(r'(?:投|申请)\s*(?=数据分析(?:师)?(?:$|[ ，。]))', '投递', q)
    for key, pat in MODE_WORDS.items():
        if re.search(pat, q):
            if mode == 'all':
                modes.add(key)
            q = re.sub(pat, ' ', q)
    role = ''
    if 'experience' in modes or '产品经理' in q:
        match = re.search(r'(ai|人工智能)\s*产品经理|产品经理|数据分析师?', q)
        if match:
            role = 'ai' if match[1] else 'product' if '经理' in match[0] else 'data'
            q = q[:match.start()]+' '+q[match.end():]
            if mode == 'all':
                modes.add('experience')
    q = re.sub(r'machine learning|deep learning', lambda m: EQUIV[m[0]][0], q)
    q = re.sub(r'([大研][一二三四五][上下])学期', r'\1', q)
    q = re.sub(WHEN, r' \g<0> ', q)
    # Only remove conversational glue. Unrecognized terms remain mandatory.
    q = re.sub(r'(?:和|与)?(?:现在|当前)?(?:的)?这个需求|这次|那个|放在(?=哪里)|找个|'
               r'是用|我之前|我想|我曾经|以前|之前|过去|大学期间|这几个|我的|帮我|帮忙|请问|想要|回顾|'
               r'看看|看一下|看一看|列一下|搜索|查找|找找|找一下|有哪些|哪些|有没有|有什么|什么|'
               r'列出|筛选|推荐(?!系统|算法|模型)|挑选|其中|哪里|一下|所有|全部|做过|用过|用到|涉及|使用|关于|'
               r'相关|继续做|重新接手|继续开发|最值得写|值得写|最适合|适合|写进|写在|'
               r'的|[，。？！、；,!?;「」【】“”]|(?:项目|成果)(?:都)?|(?:呢|吗|吧)$', ' ', q)
    q = re.sub(r'(?<=\S)(网站|网页|论文|作业|报告|应用)(?=\s|$)', r' \1', q)
    q = re.sub(r'(?<=[a-z0-9])开发(?=\s|$)', ' ', q)
    skip = {'我', '想', '能', '做', '在', '用', '投', '和', '与', '有', '找', '是', '里面',
            '中', '里', '从', '类', '都', '还有', '最', '值得写', '给我', '选', '挑'}
    terms = []
    for term in q.split():
        term = re.sub(r'^(?:从|用|做|找|有)(?=[a-z0-9])', '', term)
        if term and term not in skip and term not in terms:
            terms.append(term)
    return terms, modes, role, limit


def _fields(r, lib):
    data = {'id':[r['id']], 'title':[r['title']]}
    if lib:
        a = r.get('assessment', {})
        e = lib.get('experience', {})
        data.update({k:lib.get(k, []) for k in ('tech', 'topic', 'output', 'purpose', 'aliases')})
        data.update(semester=[lib.get('semester','')], result=[r.get('result',''), r.get('kind','')],
                    methods=[e.get('methods',''), e.get('problem','')],
                    reuse=[v.get(k,'') for v in lib.get('reuse', []) for k in ('name','scope')],
                    status=[r.get('status',''), *(labels.get(a.get(k), '') for k,labels in
                            [('phase',PHASE), ('submission',RELEASE), ('quality',QUALITY), ('reproduction',REPRO)])])
        if 'review' in lib.get('modes', []):
            data['status'].append('待复核')
    return {k:[_norm(s) for s in vals if s] for k,vals in data.items()}


def _rank(role, data):
    values = [x for k,v in data.items() if k in {'title','topic','tech','methods','output','result','purpose'} for x in v]
    def hits(group):
        return sum(_contains(w, values) for w in group)
    if role == 'data':
        n = hits(DATA)
        return (15+min(n,6)*5, '数据分析方法相关') if n else (0,'')
    if role in ('ai','product'):
        n, m = hits(AI), hits(PRODUCT)
        if not m or (role == 'ai' and not n):
            return 0, ''
        return (15+min(m,5)*5+(min(n,4)*5 if role=='ai' else 0),
                '人工智能与产品实践相关' if role=='ai' else '产品实践相关')
    return 0,''


def find(rows, query='', mode='all', limit=50, filters=None):
    """All active filters and non-filler terms intersect. Ties sort by stable ID."""
    filters = {} if filters is None else filters
    if not (isinstance(mode,str) and mode in MODES and type(limit) is int and limit >= 0 and isinstance(query,str) and
            len(query) <= 512 and isinstance(filters,dict) and set(filters) <= FACETS and
            all(isinstance(v,str) and v.strip() and len(v) <= 96 for v in filters.values())):
        raise ValueError('Invalid local search')
    q = _norm(query)
    terms, modes, role, limit = _parse(q, mode, limit)
    facets = {k:_norm(v) for k,v in filters.items()}
    results = []
    for r in rows:
        lib = r.get('library') or {}
        if lib.get('stale') or r.get('assessment',{}).get('stale'):
            lib = {}
        if not modes.issubset(lib.get('modes', [])):
            continue
        data = _fields(r,lib)
        if not all(_contains(v,data.get(k,[])) for k,v in facets.items()):
            continue
        reasons = [WEIGHT[k][1] for k in sorted(facets)]
        score, why = _rank(role,data)
        if role and not score:
            continue
        if why:
            reasons.append(why)
        if q and any(q in data.get(k,[]) for k in ('id','title','aliases')):
            score += 120
            reasons.append('编号或名称完全匹配')
        else:
            hits = []
            for term in terms:
                keys = ('semester',) if re.fullmatch(WHEN,term) else WEIGHT
                matching = [WEIGHT[k] for k in keys if _contains(term,data.get(k,[]))]
                if not matching:
                    break
                weight,label=max(matching)
                # A named deliverable beats a mention inside a longer asset title.
                forms=EQUIV.get(term,(term,))
                kinds=data.get('output',[]) + [_norm(r.get('kind',''))]
                if any(v in forms for v in kinds):
                    weight=WEIGHT['output'][0]+(24 if term in kinds else 16)
                    label='成果形式'
                hits.append((weight,label))
            if len(hits) != len(terms):
                continue
            score += sum(weight for weight, _ in hits)
            reasons.extend(reason for _, reason in hits)
        if 'experience' in modes:
            exp = lib.get('experience',{})
            if exp.get('links'):
                score += 4
                reasons.append('有经历材料入口')
                source = lib.get('manual',{}).get('experience',{})
                for field, bonus, label in [('personal',3,'有分工依据'),('metrics',6,'有结果依据')]:
                    fact = source.get(field)
                    if isinstance(fact,dict) and fact.get('link') in exp['links']:
                        score += bonus
                        reasons.append(label)
            if r.get('assessment',{}).get('quality') in ('review','fix'):
                score -= 26 if role else 6
                reasons.append('成果需要复核')
        if 'reuse' in modes and any(v.get('link') is not None for v in lib.get('reuse',[])):
            score += 4
            reasons.append('有复用来源入口')
        if not lib:
            reasons.append('仅查登记名称，待复核')
        results.append({'id':r['id'], 'matches':list(dict.fromkeys(reasons)), 'score':score})
    ordered=sorted(results,key=lambda x:(-x['score'],x['id']))
    if 0<limit<len(ordered) and ordered[limit-1]['score']==ordered[limit]['score']:
        ordered[limit-1]['matches'].append('另有同分候选，选用前可扩大范围核对')
    return ordered[:limit]
