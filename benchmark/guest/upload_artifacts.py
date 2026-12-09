"""Upload prebuilt OSS artifacts. Never executes source, builds, or private repository code."""
from datetime import date
import argparse
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request
from artifact_manifest import load

MAXIMUM = 64 * 1024**2

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('redirect rejected')

def endpoint(value, allow_local=False):
    uri = urllib.parse.urlsplit(value)
    local = allow_local and uri.scheme == 'http' and uri.hostname in ('localhost', '127.0.0.1', '::1')
    if not (uri.scheme == 'https' or local) or not uri.hostname or uri.username or uri.password or uri.query or uri.fragment:
        raise ValueError('invalid publisher endpoint')
    return value.rstrip('/')

def send(base, token, route, body, binary=False, local=False):
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/octet-stream' if binary else 'application/json'}
    if local:
        uri = urllib.parse.urlsplit(base)
        headers.update({'X-Local-Simulation': '1', 'Origin': uri.scheme + '://' + uri.netloc})
    opener = urllib.request.build_opener(NoRedirect)
    for attempt in range(3):
        # Reopen the exact bytes for ambiguous-response retries. Content addressing and immutable receipts make this safe.
        stream = body.open('rb') if binary else None
        try:
            headers['Content-Length'] = str(body.stat().st_size if binary else len(body))
            request = urllib.request.Request(base + '/v1/' + route, data=stream if binary else body, headers=headers, method='POST')
            with opener.open(request, timeout=120) as response:
                return json.loads(response.read(65537))
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
            if status < 500 or attempt == 2:
                raise ValueError('publisher HTTP ' + str(status)) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 2: raise ValueError('publisher transport failed; retry the same package') from None
        finally:
            if stream: stream.close()
        time.sleep(attempt + 1)

def publish(work, expected_commit, runtime_id, base, token, runtime, allow_local=False, expected_variant="repository"):
    base = endpoint(base, allow_local)
    if not token or any(ord(c) < 33 or ord(c) > 126 for c in token): raise ValueError('missing or invalid publisher token')
    manifest = load(work, runtime)
    if manifest['targetCommit'] != expected_commit: raise ValueError('source commit mismatch')
    metadata = work / 'build-metadata.json'
    build_date = None
    variant = "repository"
    if metadata.exists():
        if metadata.is_symlink() or metadata.is_junction() or metadata.stat().st_size > 256:
            raise ValueError('invalid build metadata')
        values = json.loads(metadata.read_text(encoding='utf-8'))
        build_date = values['buildDate']
        variant = values.get('buildVariant', 'repository')
        if not isinstance(build_date, str) or len(build_date) != 10 or date.fromisoformat(build_date).isoformat() != build_date:
            raise ValueError('invalid build date')
    if variant not in ('repository', 'nuget-client-6-1-4', 'nuget-server-6-1-4') or variant != expected_variant:
        raise ValueError('build variant mismatch')
    for role in ('server', 'client'):
        digest = manifest[role]['sha256']
        archive = work / 'cache' / (digest + '.tar.gz')
        if archive.is_symlink() or archive.is_junction() or not 0 < archive.stat().st_size <= MAXIMUM: raise ValueError('invalid archive size or link')
        send(base, token, 'artifact-content/' + digest, archive, binary=True, local=allow_local)
    body = dict(repository='Cysharp/MagicOnion', commit=expected_commit, runtime=runtime_id, runtimeArchive=runtime,
                serverSha256=manifest['server']['sha256'], clientSha256=manifest['client']['sha256'])
    if build_date is not None: body['buildDate'] = build_date
    if variant != 'repository': body['buildVariant'] = variant
    return send(base, token, 'publications', json.dumps(body, separators=(',', ':')).encode(), local=allow_local)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--expected-commit', required=True)
    parser.add_argument('--runtime-id', required=True)
    parser.add_argument('--endpoint', required=True)
    parser.add_argument('--allow-local', action='store_true')
    parser.add_argument('--build-variant', default='repository')
    args = parser.parse_args()
    try:
        result = publish(args.work, args.expected_commit, args.runtime_id, args.endpoint, os.environ.get('BENCHMARK_PUBLISH_TOKEN', ''),
                         json.loads(Path(__file__).with_name('runtime.json').read_text()), args.allow_local, expected_variant=args.build_variant)
        print('Publication accepted for commit ' + result['commit'])
    except (ValueError, OSError, KeyError) as error:
        # Do not print response bodies, tokens, URLs or exception traces from the remote service.
        print('Artifact publication failed (' + type(error).__name__ + '). Check the package, identity and endpoint.', file=__import__('sys').stderr)
        raise SystemExit(1)
