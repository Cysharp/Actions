"""Package trusted local publish output without cloud credentials."""
from datetime import datetime, timezone, timedelta
import gzip
import hashlib
import json
from pathlib import Path
import re
import tarfile


def package(work, runtime, commit, source_root=None):
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('invalid commit')
    artifacts = {}
    cache = work / 'cache'
    cache.mkdir(parents=True, exist_ok=True)
    for role in ('server', 'client'):
        source = (source_root or work) / role
        entry = 'PerformanceTest.' + role.capitalize()
        if source.is_symlink() or not (source / (entry + '.dll')).is_file():
            raise ValueError('missing entry point')
        options = json.loads((source / (entry + '.runtimeconfig.json')).read_text())['runtimeOptions']
        entries = options.get('frameworks', [options['framework']] if 'framework' in options else [])
        frameworks = {item['name']: item['version'] for item in entries}
        expected = {'Microsoft.NETCore.App': runtime['version']}
        if role == 'server': expected['Microsoft.AspNetCore.App'] = runtime['version']
        if frameworks != expected or len(entries) != len(frameworks):
            raise ValueError('runtime mismatch')
        paths = sorted(source.rglob('*'))
        if any(path.is_symlink() or path.is_junction() for path in paths):
            raise ValueError('linked publish output')
        files = [path for path in paths if path.is_file()]
        if len(files) > 20000 or sum(path.stat().st_size for path in files) > 1024**3:
            raise ValueError('publish output too large')
        archive = work / (role + '.tar.gz')
        with archive.open('wb') as raw, gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode='w') as output:
                for path in files:
                    item = output.gettarinfo(str(path), arcname=path.relative_to(source).as_posix())
                    item.uid = item.gid = item.mtime = 0
                    item.uname = item.gname = ''
                    item.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                    with path.open('rb') as data:
                        output.addfile(item, data)
        if archive.stat().st_size > 256 * 1024**2:
            raise ValueError('archive too large')
        with archive.open('rb') as data:
            digest = hashlib.file_digest(data, 'sha256').hexdigest()
        import shutil
        shutil.copyfile(archive, cache / (digest + '.tar.gz'))
        artifacts[role] = dict(url='https://localtest.blob.core.windows.net/benchmarks/' + digest + '.tar.gz', sha256=digest)
    manifest = dict(schemaVersion=1, targetCommit=commit, runtime=runtime, server=artifacts['server'], client=artifacts['client'])
    temporary = work / 'artifact-manifest.tmp'
    temporary.write_text(json.dumps(manifest, sort_keys=True, separators=(',', ':')), encoding='utf-8')
    temporary.replace(work / 'artifact-manifest.json')
    (work / 'build-metadata.json').write_text(json.dumps({'buildDate': datetime.now(timezone(timedelta(hours=9))).strftime('%Y-%m-%d')}), encoding='utf-8')
    return manifest


def load(work, runtime):
    path = work / 'artifact-manifest.json'
    if path.stat().st_size > 8192:
        raise ValueError('manifest too large')
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if type(manifest.get('schemaVersion')) is not int or manifest['schemaVersion'] != 1 or manifest.get('runtime') != runtime or not re.fullmatch('[0-9a-f]{40}', manifest.get('targetCommit', '')):
        raise ValueError('manifest mismatch')
    for role in ('server', 'client'):
        artifact = manifest[role]
        digest = artifact['sha256']
        if not re.fullmatch('[0-9a-f]{64}', digest) or artifact['url'] != 'https://localtest.blob.core.windows.net/benchmarks/' + digest + '.tar.gz':
            raise ValueError('invalid artifact')
        archive = work / 'cache' / (digest + '.tar.gz')
        if archive.stat().st_size > 256 * 1024**2:
            raise ValueError('archive too large')
        with archive.open('rb') as data:
            if hashlib.file_digest(data, 'sha256').hexdigest() != digest:
                raise ValueError('archive digest mismatch')
    return manifest


if __name__ == '__main__':
    import sys
    root = Path(__file__).resolve().parent
    package(Path(sys.argv[3]) if len(sys.argv) > 3 else root / '.work', json.loads((root / 'runtime.json').read_text()), sys.argv[1], Path(sys.argv[2]) if len(sys.argv) > 2 else None)
