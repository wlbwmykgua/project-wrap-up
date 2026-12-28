"""Bounded, read-only handoff checks. Return only fixed labels and conventional commands."""
import contextlib
import json
import os
import re
import stat

from engine import check, identity, project, safe
from inventory import fingerprint
from relations import INVALID, MB, index_entries, permitted
from reproduce import inspect_one

LIMIT = 256 * 1024
LOCKS = {'package-lock.json': 'npm', 'pnpm-lock.yaml': 'pnpm', 'yarn.lock': 'yarn',
         'bun.lock': 'bun', 'bun.lockb': 'bun'}
PYTHON = ('main.py', 'app.py', 'server.py', 'run.py')
# Never substitute a project-supplied executable, path, argument or script name.
WEB = {'vite', 'vite dev', 'next dev', 'next start', 'astro dev', 'nuxt dev', 'react-scripts start'}
SAMPLE = set(PYTHON) | {'package.json', 'index.html', 'app.js', 'main.js', 'index.js',
                        'App.tsx', 'main.tsx', 'page.tsx', 'Package.swift', 'Info.plist'}
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), 'Ambiguous manifest')
    return result


def local_web(body):
    task, *options = body.split(' --')
    if task not in WEB:
        return False
    host = port = strict = False
    for opt in options:
        if not host and re.fullmatch(r'host(?:name)?[= ](?:127\.0\.0\.1|localhost)', opt):
            host = True
        elif not port and (m := re.fullmatch(r'port[= ]([1-9][0-9]{0,4})', opt)) and int(m[1]) <= 65535:
            port = True
        elif not strict and opt == 'strictPort' and task in ('vite', 'vite dev'):
            strict = True
        else:
            return False
    return not strict or (host and port)


def package(path, selected):
    doc = json.loads(inspect_one(path, LIMIT).decode('utf-8-sig'), object_pairs_hook=unique)
    check(isinstance(doc, dict), 'Manifest')
    scripts = doc.get('scripts', {})
    check(isinstance(scripts, dict), 'Scripts')
    name = next((n for n in ('dev', 'start') if n in scripts), '')
    if not name:
        return '', '依赖清单未声明常规开发或启动任务，先看项目说明。'
    body = scripts[name]
    if (not isinstance(body, str) or len(body) > 200 or
            any(prefix + name in scripts for prefix in ('pre', 'post'))):
        return '', '有附加任务或脚本格式不明确，先核对启动流程。'
    direct = re.fullmatch(r'node (app\.js|main\.js|index\.js|server\.js)', body.strip())
    if direct:
        if path.parent / direct[1] not in selected:
            return '', '未在所查材料中定位启动任务引用的脚本，先核对文件和目录。'
    elif not local_web(body.strip()):
        return '', '有自定义启动任务，先核对脚本内容、网络监听与副作用。'
    managers = {manager for lock, manager in LOCKS.items() if path.parent / lock in selected}
    if 'packageManager' in doc:
        manager = doc['packageManager']
        m = isinstance(manager, str) and re.fullmatch(r'(npm|pnpm|yarn|bun)@[0-9]+(?:[.][0-9]+){0,2}(?:[+][\w.-]+)?', manager)
        if not m:
            return '', '包管理器声明不明确，先核对依赖版本。'
        managers.add(m[1])
    if len(managers) > 1:
        return '', '包管理器声明或锁文件存在冲突，先核对所用版本。'
    detail = ('已找到启动任务和包管理器线索，依赖及运行效果待核实。' if managers else
              '按 npm 约定给出候选命令，所查文件未确认包管理器。')
    return next(iter(managers), 'npm') + ' run ' + name, detail


def detect(root, selected):
    result = []
    for folder in (root, root/'web'):
        loc = '.' if folder == root else 'web'
        if folder/'package.json' in selected:
            try:
                command, detail = package(folder/'package.json', selected)
            except INVALID:
                command, detail = '', '依赖清单受限、超限或格式不明确，先人工核对。'
            result.append((loc, command, detail))
        elif folder/'index.html' in selected:
            result.append((loc, '', '找到 HTML 首页，先确认是否需要本地服务或重新构建。'))
    scripts = [name for name in PYTHON if root/name in selected]
    if scripts:
        cmd, detail = '', '找到 Python 脚本，需核对入口、参数、解释器及外部调用。'
        if len(scripts) == 1:
            name = scripts[0]
            try:
                body = inspect_one(root/name, LIMIT)
                if re.search(rb"""(?m)^if[ \t]+__name__[ \t]*==[ \t]*(['"])__main__\1[ \t]*:""", body):
                    cmd = 'python3 ' + name
                    detail = '脚本含主入口线索，先核对参数、解释器与外部调用。'
            except INVALID:
                pass
        result.append(('.', cmd, detail))
    files = {p.suffix.lower() for p in selected if p.parent == root}
    if '.ipynb' in files:
        result.append(('.', '', '保留 Notebook 已存输出，先确认内核、输入与运行顺序。'))
    if '.blend' in files:
        result.append(('.', '', '找到 Blender 工程，先核对外链资产与烘焙资源。'))
    if '.swift' in files:
        result.append(('.', '', '找到 Swift 源稿，先区分工程、构建与本机安装版本。'))
    return result


@contextlib.contextmanager
def directory(root):
    # Pin each path component. Never open a Git worktree pointer or an external gitdir.
    fd = os.open('/', FLAGS | os.O_DIRECTORY)
    try:
        for part in root.parts[1:]:
            child = os.open(part, FLAGS | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def metadata(fd, file, limit):
    st = os.stat(file, dir_fd=fd, follow_symlinks=False)
    check(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= limit
          and st.st_dev == os.fstat(fd).st_dev, 'Restricted metadata')
    with os.fdopen(os.open(file, FLAGS, dir_fd=fd), 'rb') as f:
        check(fingerprint(os.fstat(f.fileno())) == fingerprint(st), 'Metadata changed')
        data = f.read(limit + 1)
        check(len(data) == st.st_size and fingerprint(os.fstat(f.fileno())) == fingerprint(st),
              'Metadata changed')
    return data


def repository(root, selected):
    # Inspect only local index entries already selected by the assessor. Running
    # git status could consult hooks, filters, FS monitors or network-backed data.
    try:
        with directory(root) as rootfd:
            try:
                gitfd = os.open('.git', FLAGS | os.O_DIRECTORY, dir_fd=rootfd)
            except FileNotFoundError:
                return ''
            try:
                check(os.fstat(gitfd).st_dev == os.fstat(rootfd).st_dev, 'Mount')
                head = metadata(gitfd, 'HEAD', 1024).strip()
                check(re.fullmatch(rb'ref: refs/heads/[^\x00-\x1f]+|[0-9a-f]{40}|[0-9a-f]{64}', head),
                      'Unsupported reference')
                raw = metadata(gitfd, 'index', 4*MB)
            finally:
                os.close(gitfd)
        wanted = {os.fsencode(p.relative_to(root)):p for p in selected if p.name in SAMPLE}
        indexed = index_entries(raw, wanted)
        seen = diff = 0
        for p, (hashfunc, digest) in indexed.items():
            try:
                data = inspect_one(p, LIMIT)
            except INVALID:
                continue
            seen += 1
            diff += hashfunc(b'blob %d\0' % len(data) + data).digest() != digest
        if not seen:
            return '所选入口没有可与暂存区直接比对的文件。'
        if diff:
            return f'抽查 {seen} 份入口文件，{diff} 份与暂存区字节不同，请先核对改动及换行转换。'
        return f'抽查 {seen} 份入口文件，所查字节与暂存区相同。'
    except INVALID:
        return '仓库元数据受限或格式不支持，改动状态待核实。'


def inspect(row, files, roots):
    """Inspect the exact assessment selection only. Commands never authorize execution."""
    entries, cautions, git = [], [], []
    if not roots:
        return dict(entries=[], cautions=['仅登记指定材料，未检查上级目录或推断运行位置。'], git=[])
    if len(roots) > 1:
        cautions.append('多个独立工程分别保留，核对分支和工作副本后再选开发入口。')
    a = row.get('assessment', {})
    versions = a.get('facts', {}).get('versions', [])
    frozen = {v.get('root') for v in versions if v.get('role') == 'frozen'}
    if a.get('phase') == 'frozen' or frozen:
        cautions.append('历史冻结版本仅供对照，不覆盖、不合并、不在原件上运行。')
    hold = (a.get('phase') == 'frozen' or a.get('stale') or
            a.get('reproduction') in ('missing', 'na') or a.get('quality') == 'fix')
    if hold and a.get('phase') != 'frozen' and a.get('reproduction') != 'na':
        cautions.append('复核记录已变化或存在阻碍，暂不列启动命令。')
    if len(roots) > 16 or len(files) > 120:
        cautions.append('选取量超限，仅检查前 16 个工程和前 120 份材料。')
    for i, root in enumerate(roots[:16]):
        label = f'工程 {i+1} · '
        try:
            check(stat.S_ISDIR(permitted(root).st_mode) and project(root) == root
                  and str(root) == row['roots'][i] and identity(root) == row['root_ids'][i],
                  'Project changed')
            selected = set()
            for p in files[:120]:
                if root not in p.parents or p.relative_to(root).parent.as_posix() not in ('.', 'web', 'app', 'src'):
                    continue
                if p.name not in SAMPLE | set(LOCKS) | {'server.js'} and p.suffix.lower() not in ('.ipynb', '.blend', '.swift'):
                    continue
                st = permitted(safe(root, p.relative_to(root).as_posix()))
                check(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size > 0, 'Restricted input')
                selected.add(p)
            info = repository(root, selected)
            found = [] if i in frozen or a.get('phase') == 'frozen' or a.get('reproduction') == 'na' else detect(root, selected)
            check(identity(root) == row['root_ids'][i], 'Project changed')
            if info:
                git.append(label + info)
            for location, command, detail in found:
                entries.append(dict(root=i, location=location, command='' if hold else command, detail=detail))
        except INVALID:
            cautions.append(label + '目录身份或文件访问受限，跳过该工程。')
    if git:
        cautions.append('Git 仅核对本地入口与暂存区，未核实已暂存变更、未跟踪文件或远端状态。')
    if any(e['command'] for e in entries):
        cautions.append('启动命令只作定位参考，未执行。先审查脚本、依赖和权限。')
    return dict(entries=entries, cautions=cautions, git=git)
