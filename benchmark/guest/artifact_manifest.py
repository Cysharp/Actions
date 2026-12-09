"""Read and verify archives for the local Docker harness."""
import hashlib
import json
import re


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
