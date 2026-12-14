"""Bounded ZIP inspection. Never extract, import, install or execute user code."""
import ast
import hashlib
import io
import json
import re
import stat
import tempfile
import time
import tokenize
import zipfile
from collections import defaultdict
from pathlib import Path, PurePosixPath

IGNORED = {'.venv', 'venv', '__pycache__', '.git', 'node_modules', '.pytest_cache'}
RULES = {'readme', 'requirements', 'source', 'docs', 'tests'}
MAX_SOURCE_BYTES = 2 * 1024 * 1024


def checked_tree(source, name):
    tree = ast.parse(source, filename=name, feature_version=(3, 11))
    # AST parsing alone permits expressions such as `return` outside a function.
    compile(tree, name, 'exec', dont_inherit=True)
    return tree


def missing_colon_repair(raw, source, encoding, archive_path, name, error):
    if error.msg != "expected ':'" or not error.lineno or not error.offset:
        return None
    lines = re.split(r'(?<=\n)|(?<=\r)(?!\n)', source)
    line = lines[error.lineno - 1].rstrip('\r\n')
    point = error.offset - 1
    if point > len(line) or (line[point:].strip() and not line[point:].lstrip().startswith('#')):
        return None
    column = len(line[:point].rstrip(' \t\f'))
    prefix = ''.join(lines[:error.lineno - 1]) + line[:column]
    try:
        offset = len(prefix.encode(encoding))
        repaired = raw[:offset] + b':' + raw[offset:]
        expected = prefix + ':' + source[len(prefix):]
        if repaired.decode(encoding) != expected:
            return None
        checked_tree(expected, name)
    except (SyntaxError, UnicodeError, LookupError, ValueError, RecursionError):
        return None
    return {'path': name, 'archive_path': archive_path, 'line': error.lineno, 'column': column + 1,
            'byte_offset': offset, 'original_sha256': hashlib.sha256(raw).hexdigest(),
            'repaired_sha256': hashlib.sha256(repaired).hexdigest()}


def build_repair_zip(input_path, repairs, temp_dir):
    """Reconstruct only the verified edits from the retained original ZIP."""
    output = tempfile.TemporaryFile(dir=temp_dir)
    try:
        with zipfile.ZipFile(input_path) as source, zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as target:
            for edit in repairs:
                archive_path = edit['archive_path']
                name = PurePosixPath(archive_path)
                if name.is_absolute() or '..' in name.parts or '\\' in archive_path or ':' in archive_path or '\0' in archive_path or name.suffix.lower() != '.py':
                    raise ValueError('修正副本的文件路径无效')
                with source.open(archive_path) as member:
                    original = member.read(MAX_SOURCE_BYTES + 1)
                if len(original) > MAX_SOURCE_BYTES or hashlib.sha256(original).hexdigest() != edit['original_sha256']:
                    raise ValueError('原文件校验失败')
                offset = edit['byte_offset']
                if not 0 <= offset <= len(original):
                    raise ValueError('编辑位置超出文件范围')
                repaired = original[:offset] + b':' + original[offset:]
                if hashlib.sha256(repaired).hexdigest() != edit['repaired_sha256']:
                    raise ValueError('修正副本校验失败')
                target.writestr(archive_path, repaired)
        size = output.tell()
        output.seek(0)
        return output, size
    except BaseException:
        output.close()
        raise


def inspect_archive(path, types, rules, progress=lambda value: None, delay=0):
    results = {'code': None, 'package': None, 'warnings': []}
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 200000:
            raise ValueError('ZIP 条目数超过 200000')
        files, seen, declared = [], set(), 0
        for entry in entries:
            # ZipInfo normalizes Windows separators and truncates NUL in filename;
            # inspect the original archive name before those transformations.
            name = entry.orig_filename
            posix = PurePosixPath(name)
            if ('\\' in name or '\x00' in name or ':' in name or posix.is_absolute()
                    or '..' in posix.parts or len(name) > 500):
                raise ValueError('ZIP 含不安全路径：' + name[:120])
            mode = entry.external_attr >> 16
            if stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)):
                raise ValueError('ZIP 不支持符号链接或特殊文件')
            if entry.flag_bits & 1:
                raise ValueError('不支持加密 ZIP')
            normalized = str(posix).rstrip('/').casefold()
            if normalized in seen:
                raise ValueError('ZIP 含重复或大小写冲突路径')
            seen.add(normalized)
            if entry.is_dir():
                continue
            files.append(entry)
            declared += entry.file_size
            if declared > 2 * 1024 * 1024 * 1024 or len(files) > 200000:
                raise ValueError('ZIP 超过解压后 2 GB 或 200000 个文件限制')
        roots = {PurePosixPath(e.filename).parts[0] for e in files}
        strip = len(roots) == 1 and all(len(PurePosixPath(e.filename).parts) > 1 for e in files)
        project_root = next(iter(roots)) if strip else '.'
        metadata, code_files, hashes, actual = [], [], defaultdict(list), 0
        for i, entry in enumerate(files):
            name = '/'.join(PurePosixPath(entry.filename).parts[1:]) if strip else entry.filename
            parts = PurePosixPath(name).parts
            ignored = any(p.casefold() in IGNORED for p in parts)
            h = hashlib.sha256()
            chunks, size = [], 0
            with archive.open(entry) as stream:
                while chunk := stream.read(65536):
                    size += len(chunk)
                    actual += len(chunk)
                    if actual > 2 * 1024 * 1024 * 1024:
                        raise ValueError('ZIP 实际解压量超过限制')
                    h.update(chunk)
                    if 'code' in types and name.lower().endswith('.py') and not ignored and size <= MAX_SOURCE_BYTES:
                        chunks.append(chunk)
            metadata.append({'path': name, 'size': size, 'sha256': h.hexdigest(), 'ignored_source': ignored})
            hashes[h.hexdigest()].append(name)
            if name.lower().endswith('.py') and not ignored:
                code_files.append((name, entry.filename, b''.join(chunks) if size <= MAX_SOURCE_BYTES else None))
            progress({'stage': '读取提交包', 'done': i + 1, 'total': len(files)})
            if delay:
                time.sleep(delay)
        if 'code' in types:
            rows, repairs = [], []
            for i, (name, archive_path, raw) in enumerate(code_files):
                row = {'path': name, 'lines': 0, 'nonempty': 0, 'classes': 0, 'functions': 0, 'async_functions': 0, 'imports': [], 'issues': []}
                if raw is None:
                    row['issues'].append({'kind': 'SKIPPED', 'message': '源文件超过 2 MB，未解析', 'line': None})
                else:
                    source = encoding = None
                    try:
                        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                        source = raw.decode(encoding)
                        row['lines'] = len(source.splitlines())
                        row['nonempty'] = sum(bool(line.strip()) for line in source.splitlines())
                        tree = checked_tree(source, name)
                        for node in ast.walk(tree):
                            if isinstance(node, ast.ClassDef): row['classes'] += 1
                            if isinstance(node, ast.FunctionDef): row['functions'] += 1
                            if isinstance(node, ast.AsyncFunctionDef): row['async_functions'] += 1
                            if isinstance(node, ast.Import): row['imports'].extend(n.name for n in node.names)
                            if isinstance(node, ast.ImportFrom): row['imports'].append('.' * node.level + (node.module or ''))
                        row['imports'] = sorted(set(row['imports']))
                    except (SyntaxError, UnicodeError, LookupError, ValueError, RecursionError) as exc:
                        row['issues'].append({'kind': 'SYNTAX' if isinstance(exc, SyntaxError) else 'READ_ERROR',
                                              'message': str(exc)[:600], 'line': getattr(exc, 'lineno', None), 'column': getattr(exc, 'offset', None)})
                        if isinstance(exc, SyntaxError) and source is not None:
                            repair = missing_colon_repair(raw, source, encoding, archive_path, name, exc)
                            if repair:
                                repairs.append(repair)
                rows.append(row)
                progress({'stage': '代码静态检查', 'done': i + 1, 'total': len(code_files)})
                if delay: time.sleep(delay)
            results['code'] = {'python': '3.11', 'files': rows, 'file_count': len(rows), 'repairs': repairs,
                               'lines': sum(r['lines'] for r in rows), 'nonempty': sum(r['nonempty'] for r in rows),
                               'issue_count': sum(len(r['issues']) for r in rows)}
            if not rows: results['warnings'].append('检查范围内没有 Python 源文件')
        if 'package' in types:
            eligible = [m['path'].lower() for m in metadata if not m['ignored_source']]
            checks = {
                'readme': any(n in ('readme', 'readme.md', 'readme.txt', 'readme.rst') for n in eligible),
                'requirements': 'requirements.txt' in eligible,
                'source': bool(code_files),
                'docs': any(n.startswith('docs/') for n in eligible),
                'tests': any(PurePosixPath(n).name.startswith('test_') and n.endswith('.py') or n.endswith('_test.py') for n in eligible),
            }
            results['package'] = {'checks': [{'rule': r, 'present': checks[r]} for r in sorted(rules)],
                                  'unnecessary': [m['path'] for m in metadata if m['ignored_source']],
                                  'duplicates': [paths for paths in hashes.values() if len(paths) > 1],
                                  'largest': sorted(metadata, key=lambda m: -m['size'])[:10]}
            progress({'stage': '提交包体检', 'done': len(files), 'total': len(files)})
        results.update({'project_root': project_root, 'total_bytes': actual, 'file_count': len(files), 'files': metadata})
        return results


class ProgressWriter:
    """Progress is best-effort telemetry, never a reason to fail analysis."""
    def __init__(self, path):
        self.path = Path(path)
        self.next_write = 0
        self.stage = None

    def __call__(self, value):
        now = time.monotonic()
        if now < self.next_write and value.get('stage') == self.stage:
            return
        self.next_write = now + .25
        self.stage = value.get('stage')
        temp = Path(str(self.path) + '.tmp')
        try:
            temp.write_text(json.dumps(value), encoding='utf-8')
            temp.replace(self.path)
        except OSError:
            # Windows can deny replace while the parent/antivirus holds the file.
            # Keep the last readable snapshot and try again on the next interval.
            pass


def child_entry(input_path, types, rules, output_path, progress_path, delay):
    progress = ProgressWriter(progress_path)
    try:
        report = inspect_archive(input_path, types, rules, progress, delay)
        output = {'result': report}
    except (ValueError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as exc:
        output = {'error': str(exc)[:1000], 'retryable': False}
    except Exception as exc:
        output = {'error': type(exc).__name__ + ': ' + str(exc)[:800], 'retryable': True}
    Path(output_path).write_text(json.dumps(output, ensure_ascii=False), encoding='utf-8')
