"""Bounded static preflight on an explicit file selection. No execution or discovery."""
import ast
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import stat
import sys
import warnings
from urllib.parse import unquote

from engine import sensitive
from inventory import fingerprint, folder_kind
from privacy import private

MAX_FILES, MAX_FILE, MAX_BYTES, MAX_REFS = 120, 256 * 1024, 2 * 1024**2, 128
LOCKS = {'package-lock.json', 'pnpm-lock.yaml', 'yarn.lock', 'bun.lockb', 'bun.lock',
         'npm-shrinkwrap.json', 'poetry.lock', 'pipfile.lock', 'uv.lock', 'pdm.lock',
         'cargo.lock', 'gemfile.lock', 'composer.lock', 'go.sum', 'renv.lock',
         'package.resolved', 'podfile.lock', 'gradle.lockfile', 'pubspec.lock'}
PYDEPS = {'pyproject.toml', 'setup.py', 'setup.cfg', 'pipfile', 'environment.yml',
          'environment.yaml', 'requirements.in', 'requirements.txt'}
MANIFEST = PYDEPS | {'cargo.toml', 'go.mod', 'pom.xml', 'build.gradle', 'build.gradle.kts',
                    'composer.json', 'gemfile', 'pubspec.yaml', 'package.swift', 'podfile'}
DOCS = {'readme.md', 'readme.txt', '运行说明.md', '复现说明.md', '使用说明.md'}
START = {'makefile', 'dockerfile', 'compose.yaml', 'docker-compose.yml', 'docker-compose.yaml'}
CODE = {'.py', '.ipynb', '.js', '.jsx', '.ts', '.tsx', '.cjs', '.mjs', '.html', '.htm',
        '.sh', '.zsh', '.r', '.m', '.swift', '.java', '.go', '.rs', '.vue'}
ASSET = {'.blend', '.glb', '.fbx', '.c4d', '.max', '.ma', '.mb', '.usd', '.usda', '.usdc', '.dae', '.skp'}
DATA = {'.csv', '.tsv', '.parquet', '.npy', '.npz', '.xlsx', '.sav', '.dta', '.rds', '.mat'}
WEIGHT = {'.pt', '.pth', '.ckpt', '.onnx', '.safetensors', '.gguf', '.h5', '.tflite'}
DB = {'.db', '.sqlite', '.sqlite3', '.sql'}
BLOCK = re.compile(r'password|credential|secret|passphrase|access[_-]?token|apikey|keychain|'
                   r'(?:^|[._-])(?:oauth|vault|sessions?|login|passwd|bearer|apikey)(?:[._-]|$)', re.I)
ABS = re.compile(r'^(?:[a-z]:[\\/]|\\\\|file:|~/|/)', re.I)
REMOTE = re.compile(r'^(?:https?|ftps?|s3|gs|hf|wss?)://', re.I)
TEXT = {
    'entry': '发现可运行入口线索，未执行。',
    'guide': '说明中有启动命令，须与实际入口核对。',
    'manifest': '有依赖声明线索，未验证安装或版本兼容性。',
    'lock': '有依赖锁定记录，未验证与声明一致或可重新获取。',
    'dependency': '第三方依赖、解释器或构建工具尚待核对。',
    'entry_unknown': '未确认可运行入口，先核对启动方式及工作目录。',
    'asset_only': '三维资产按素材及引用关系核对，未判断运行条件。',
    'not_applicable': '未见明确运行要求，文稿类成果按交付内容检查。',
    'limited': '部分候选超限、受限或无法解析，未完成检查。',
    'input': '发现可能的输入材料，未检查内容或来源。',
    'input_found': '固定引用的本地文件存在，未核验内容。',
    'input_unknown': '输入位置、生成顺序或运行目录待核对。',
    'input_missing': '按当前项目目录未找到明确引用的本地输入。',
    'file_missing': '已选定的复现材料在原位置缺失。',
    'entry_missing': '未找到启动命令明确引用的本地脚本。',
    'absolute': '存在固定机器路径，换机前核对位置。',
    'network': '涉及远程资源或网络服务，核对离线可用性与调用成本。',
    'model': '涉及模型或权重，核对版本、来源与本机可用性。',
    'storage': '可能依赖浏览器本地状态，核对迁移或初始化方法。',
    'keychain': '涉及系统钥匙串或凭据管理器，换机需单独确认。',
    'config': '需核对外部配置是否齐备，不记录配置值。',
    'database': '涉及数据库，核对初始化、迁移和所需数据。',
    'asset': '三维工程可能外链贴图、缓存或其他资产，核对打包状态。',
    'asset_ref': '发现三维外部资源引用，需保留相对目录结构。',
    'asset_missing': '未找到三维文件明确引用的外部资源。',
}
REVIEW = {'limited', 'dependency', 'entry_unknown', 'input_unknown', 'absolute', 'network',
          'model', 'storage', 'keychain', 'config', 'database', 'asset'}


def admitted(path):
    # A resolved macOS temporary directory may begin with /private.
    parts = path.parts[2:] if path.parts[1:2] == ('private',) else path.parts[1:]
    return (path.anchor == '/' and 0 < len(parts) <= 64 and len(str(path)) <= 4096
            and not any(ord(c) < 32 for c in str(path))
            and not any(p.startswith('.') or private(p) or sensitive(p) or BLOCK.search(p)
                        or folder_kind(p) in ('cache', 'environment') for p in parts))


def inspect_one(path, limit=None):
    """No parent symlinks, device files, hard links or unbounded reads, even for exact files."""
    if not admitted(path):
        raise ValueError
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open('/', flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        st = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or not st.st_size:
            raise ValueError
        if limit is None:  # metadata only, including referenced inputs and locks
            return None
        if st.st_size > limit:
            raise ValueError
        with os.fdopen(os.open(path.name, flags, dir_fd=fd), 'rb') as f:
            if fingerprint(st) != fingerprint(os.fstat(f.fileno())):
                raise ValueError
            data = f.read(st.st_size)
            if len(data) != st.st_size or fingerprint(st) != fingerprint(os.fstat(f.fileno())):
                raise ValueError
        return data
    finally:
        os.close(fd)


def string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return dotted(node.value) + '.' + node.attr
    return ''


def python_evidence(text, note, ref):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        tree = ast.parse(text)
    libs, written = set(), set()
    # Only substitute unambiguous literal assignments in the top-level scope.
    values = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name = stmt.targets[0].id
            values[name] = string(stmt.value) if name not in values else None
            if values[name] and ABS.match(values[name]) and re.search(
                    'path|dir|file|root|input|data|model|home', name, re.I):
                note('absolute')
    reads = {'read_csv', 'read_excel', 'read_parquet', 'read_json', 'read_table',
             'read_pickle', 'read_feather', 'read_sas', 'read_stata', 'read_fwf', 'imread',
             'read_text', 'read_bytes', 'loadtxt', 'genfromtxt', 'load_workbook'}
    guarded = set()
    # Conditional or fallback reads are not proof of a missing prerequisite.
    for n in ast.walk(tree):
        if isinstance(n, (ast.Try, ast.If, ast.IfExp, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and n not in guarded:
            if isinstance(n, ast.If) and isinstance(n.test, ast.Compare) and dotted(n.test.left) == '__name__':
                continue
            guarded.update(ast.walk(n))
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            libs.update(a.name.split('.')[0] for a in n.names)
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            libs.add(n.module.split('.')[0])
        if isinstance(n, ast.Subscript) and dotted(n.value) == 'os.environ':
            note('config')
        if not isinstance(n, ast.Call):
            continue
        fn = dotted(n.func)
        last = fn.split('.')[-1]
        args = n.args
        kw = {k.arg: k.value for k in n.keywords}
        arg = args[0] if args else kw.get('file', kw.get('filepath_or_buffer'))
        value = values.get(arg.id) if isinstance(arg, ast.Name) else string(arg)
        if value and ABS.match(value) and last in ('Path', 'chdir', 'open', 'load', 'join', 'save'):
            note('absolute')
        if fn.startswith(('requests.', 'httpx.', 'urllib.request.', 'aiohttp.', 'urlopen',
                          'boto3.', 'openai.', 'anthropic.')) or last in ('hf_hub_download', 'snapshot_download'):
            note('network')
        if last in ('from_pretrained', 'load_model', 'load_state_dict', 'hf_hub_download', 'snapshot_download'):
            note('model')
        if fn.startswith(('keyring.', 'keychain.')):
            note('keychain')
        if fn in ('os.getenv', 'os.environ.get', 'load_dotenv') and (not value or BLOCK.search(value)
                or re.search('token|key|url|database', value, re.I)):
            note('config')
        if fn.startswith(('psycopg.', 'psycopg2.', 'sqlite3.', 'pymysql.', 'sqlalchemy.', 'duckdb.')) or last in (
                'create_engine', 'read_sql', 'read_sql_query', 'MongoClient'):
            note('database')
        if last == 'open' and fn not in ('open', 'io.open', 'Image.open', 'PIL.Image.open', '.open'):
            continue
        if last == 'open' and fn in ('open', 'io.open', '.open'):
            offset = 0 if fn == '.open' else 1
            mode = args[offset] if len(args) > offset else kw.get('mode')
            if mode is not None and (string(mode) or '')[:1] != 'r':
                if value and (string(mode) or '')[:1] in ('w', 'a', 'x'):
                    written.add(value)
                continue
        if last in reads or last == 'open' or fn in ('np.load', 'numpy.load', 'torch.load', 'joblib.load'):
            if last in ('read_bytes', 'read_text') or fn == '.open':
                obj = n.func.value if isinstance(n.func, ast.Attribute) else None
                if not isinstance(obj, ast.Call) or dotted(obj.func) not in ('Path', 'pathlib.Path'):
                    note('input_unknown')
                    continue
                arg = obj
            if isinstance(arg, ast.Call) and dotted(arg.func) in ('Path', 'pathlib.Path') and len(arg.args) == 1:
                value = string(arg.args[0])
            ref(value, required=n not in guarded and value not in written)
        if fn == 'torch.load':
            note('model')
    if libs & {'transformers', 'sentence_transformers', 'llama_cpp', 'ollama'}:
        note('model')
    extra = libs - getattr(sys, 'stdlib_module_names', set()) - {'__future__'}
    return bool(extra), any(isinstance(n, (ast.If, ast.For, ast.With, ast.Try, ast.While)) or
                            (isinstance(n, (ast.Assign, ast.Expr)) and isinstance(n.value, ast.Call))
                            for n in tree.body)


class WebPage(HTMLParser):
    """Only resource loads, not navigation links or prose."""
    def __init__(self, note, ref):
        super().__init__()
        self.note, self.ref = note, ref
        self.inline = self.page = self.base = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.page |= tag in ('html', 'body', 'script', 'main', 'div')
        self.base |= tag == 'base' and 'href' in a
        self.inline = tag == 'script' and a.get('type') not in ('application/json', 'application/ld+json')
        url = a.get('src') if tag in ('script', 'img', 'audio', 'video', 'source') else None
        if tag == 'link' and a.get('rel') == 'stylesheet':
            url = a.get('href')
        if url and not url.startswith(('data:', 'blob:')):
            if self.base:
                self.note('input_unknown')
            else:
                self.ref(url, web=True)

    def handle_endtag(self, tag):
        if tag == 'script':
            self.inline = False

    def handle_data(self, data):
        if self.inline:
            script_evidence(data, self.note, self.ref)


PATTERNS = {
    'storage': r'\b(?:(?:localStorage|sessionStorage|indexedDB|chrome\.storage|browser\.storage)\s*[.\[]|@AppStorage\s*\()',
    'keychain': r'\b(?:SecItem(?:CopyMatching|Add|Update|Delete)|Keychain|keytar|keyring|security\s+find-(?:generic|internet)-password)\b',
    'config': r'\b(?:process\.env\.|import\.meta\.env\.|dotenv\.config\s*\(|Sys\.getenv\s*\()',
    'database': r'\b(?:sqlite3?|better-sqlite3|prisma\.|\$queryRaw|create_engine|dbConnect|MongoClient|mongoose\.connect|mysql\.createConnection|new\s+Pool\s*\()',
    'model': r'\b(?:from_pretrained|load_model|loadModel|MLModel|ollama\.|transformers\.|hf_hub_download)\b',
    'network': r'\b(?:curl|wget)\s+https?://|\b(?:URLSession\.|new\s+WebSocket\s*\(|axios\.|https?\.get\s*\(|download\.file\s*\()',
    'absolute': r"""['"](?:[a-zA-Z]:[\\/]|file:/|~[/\\]|/(?:Users|home|Volumes|mnt|data|opt|var|tmp|private)/)""",
}


def script_evidence(text, note, ref):
    for line in text.splitlines():
        if line.lstrip().startswith(('#', '//', '/*', '*', '%', '--')):
            continue
        if re.search(r"""['"\x60]https?://[^\s'"\x60]+(?:\.wasm|\.task|\.onnx|\.tflite|/wasm)(?:['"\x60/?#]|$)""",line,re.I):
            note("network")
            if re.search(r"\.(?:onnx|tflite|task)\b",line,re.I):
                note("model")
        for key, pattern in PATTERNS.items():
            if re.search(pattern, line):
                note(key)
        for m in re.finditer(r"""\b(readFile(?:Sync)?|read[._](?:csv|table|excel)|readRDS|readtable|readmatrix|fetch|load)\s*\(\s*(['"])([^'"]{1,1024})\2""", line):
            call, value = m[1], m[3]
            if call == 'fetch' and not REMOTE.match(value):
                note('input_unknown')  # a route, a local resource or a service
            elif call != 'load' or Path(value).suffix.lower() in DATA | WEIGHT | ASSET | {'.glb', '.gltf', '.obj'}:
                ref(value, required=False)


def inspect_files(files, roots):
    """'ready' means only that the selected static checks found no outstanding issue."""
    findings, seen, declarations, entries, needs = [], set(), set(), set(), set()
    selected = set(files[:MAX_FILES])
    remaining, probes, checked, relevant = MAX_BYTES, MAX_REFS, 0, False

    def add(code, index=None):
        key = (code, index if code != 'limited' else None)
        if key in seen:
            return
        seen.add(key)
        level = 'fix' if code.endswith('_missing') else 'review' if code in REVIEW else 'note'
        item = dict(code=code, detail=TEXT[code], level=level)
        if index is not None:
            item['file'] = index
        findings.append(item)
        if code == 'entry':
            entries.add(index)

    def owner(p):
        return max((r for r in roots if r in p.parents), key=lambda r: len(r.parts), default=None)

    if len(files) > MAX_FILES:
        add('limited')
    for i, path in enumerate(files[:MAX_FILES]):
        name, ext, root = path.name.lower(), path.suffix.lower(), owner(path)
        deps = name in PYDEPS or re.fullmatch(r'requirements[-_][\w.-]+\.txt', name)
        metadata = (name in LOCKS | MANIFEST | START or deps or ext in ASSET | DATA | WEIGHT | DB)
        if not metadata and name not in DOCS | {'package.json'} and ext not in CODE | {'.obj', '.mtl', '.gltf'}:
            continue

        def note(code):
            add(code, i)

        def ref(value, required=True, kind='input', web=False):
            nonlocal probes
            if not value or len(value) > 1024 or any(c in value for c in ('*', '{', '}', '$', '\n')):
                note('input_unknown')
                return
            if value.startswith('data:'):
                return
            if REMOTE.match(value) or (web and value.startswith('//')):
                note('network')
                return
            if web or kind == 'asset':
                value = unquote(value.split('#')[0].split('?')[0])
            if Path(value).suffix.lower() in WEIGHT:
                note('model')
            if web and value.startswith('/'):
                note('input_unknown')
                return
            if ABS.match(value):
                note('absolute')
                return
            rel = Path(value)
            if not rel.parts or '..' in rel.parts or '\\' in value or ':' in value:
                note('input_unknown')
                return
            target = path.parent / rel
            if root is None and target not in selected:
                note('input_unknown')
                return
            if not probes:
                note('limited')
                return
            probes -= 1
            try:
                inspect_one(target)
                if web and target.suffix.lower() in {'.js','.cjs','.mjs','.jsx','.ts','.tsx'} and target not in selected:
                    note('input_unknown')
                note('input_found')
            except FileNotFoundError:
                if required and root is not None and (path.parent == root or web or kind in ('asset', 'entry')):
                    note(kind + '_missing')
                else:
                    note('input_unknown')
            except (ValueError, OSError):
                note('input_unknown')

        try:
            data = inspect_one(path, None if metadata else min(MAX_FILE, remaining))
            text = None
            if data is not None:
                remaining -= len(data)
                text = data.decode('utf-8-sig')
                if not text.strip() or '\0' in text:
                    raise ValueError
            if name in LOCKS:
                note('lock')
            elif name in MANIFEST or deps:
                note('manifest')
                if deps:
                    declarations.add(path.parent)
            elif ext in DATA:
                note('input')
            elif ext in WEIGHT:
                note('model')
            elif ext in DB:
                note('database')
            elif ext in ASSET:
                note('asset')
            elif name in DOCS:
                if re.search(r'(?im)^[ \t>$\x60]*(?:python3?|Rscript|npm|pnpm|yarn|bun|uv run|make|docker compose)\s+\S', text):
                    note('guide')
                    relevant = True
            elif ext in ('.gltf', '.mtl', '.obj'):
                if ext == '.gltf':
                    model = json.loads(text)
                    for key in ('images', 'buffers'):
                        for obj in model.get(key, []):
                            uri = obj.get('uri')
                            if uri and not uri.startswith('data:'):
                                note('asset_ref')
                                ref(uri, kind='asset')
                else:
                    for line in text.splitlines():
                        match = re.match(r'(?i)^\s*(?:mtllib|map_\w+|bump|disp|decal|norm)\s+(.+)', line)
                        if match:
                            note('asset_ref')
                            value = match[1].split('#')[0].strip()
                            if value.startswith('-') or value.count('.mtl') > 1:
                                note('asset')
                            else:
                                ref(value, kind='asset')
            else:
                relevant = True
                if name == 'package.json':
                    package = json.loads(text)
                    note('manifest')
                    for key, command in package.get('scripts', {}).items():
                        if key in ('start', 'dev', 'preview', 'serve', 'build') and isinstance(command, str) and command.strip():
                            note('entry')
                            script_evidence(command, note, ref)
                            target = re.match(r'^(?:node|tsx|python3?)\s+([\w./-]+\.(?:c?js|mjs|ts|py))(?:\s|$)', command.strip())
                            if target:
                                ref(target[1], kind='entry')
                                if path.parent / target[1] not in selected:
                                    note('input_unknown')
                            elif not (package.get('dependencies') or package.get('devDependencies')):
                                note('dependency')
                elif ext in ('.py', '.ipynb'):
                    if ext == '.ipynb':
                        cells = json.loads(text)['cells']
                        text = '\n'.join(''.join(c['source']) for c in cells if c.get('cell_type') == 'code')
                    extra, action = python_evidence(text, note, ref)
                    if text.strip() and (ext == '.ipynb' or action):
                        note('entry')
                    if extra:
                        needs.add(i)
                elif ext in ('.html', '.htm'):
                    page = WebPage(note, ref)
                    page.feed(text)
                    page.close()
                    if page.page:
                        note('entry')
                else:
                    if text:
                        script_evidence(text, note, ref)
                    if name in START or path.stem.lower() in ('main', 'app', 'start', 'run', 'index', 'server', 'train'):
                        note('entry')
                        if ext not in ('.js', '.cjs', '.mjs', '.ts', '.jsx', '.tsx'):
                            note('dependency')
                    if ext in ('.js', '.cjs', '.mjs', '.ts', '.jsx', '.tsx') and re.search(
                            r'(?m)^[ \t]*import\b|\brequire\(', text):
                        needs.add(i)
            checked += 1
        except FileNotFoundError:
            note('file_missing')
        except (OSError, ValueError, SyntaxError, RecursionError, TypeError, AttributeError, KeyError,
                OverflowError, AssertionError):
            note('limited')

    for index in sorted(needs):
        path = files[index]
        root = owner(path)
        if path.suffix.lower() in ('.py', '.ipynb'):
            candidates = declarations
        else:
            candidates = {files[f['file']].parent for f in findings if f['code'] == 'manifest'
                          and files[f['file']].name.lower() == 'package.json'}
        if not any(p == path.parent or (root and (p == root or root in p.parents) and p in path.parents)
                   for p in candidates):
            add('dependency', index)
    if not entries:
        codes = {f['code'] for f in findings}
        if relevant or codes & {'lock', 'manifest'}:
            add('entry_unknown')
        elif codes & {'asset', 'asset_ref'}:
            add('asset_only')
        elif not (codes & {'limited', 'file_missing'}):
            add('not_applicable')
    findings.sort(key=lambda f: {'fix': 0, 'review': 1, 'note': 2}[f['level']])
    levels = {f['level'] for f in findings}
    status = 'missing' if 'fix' in levels else 'unknown' if 'review' in levels or not entries else 'ready'
    return dict(status=status, checked=checked, skipped=len(files)-checked, findings=findings)
