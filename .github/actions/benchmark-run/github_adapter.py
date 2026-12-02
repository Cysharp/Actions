"""GitHub adapter: refresh credentials and supervise the independent BenchmarkCtl process."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('redirect rejected')


def fetch(url, headers, data=None):
    with urllib.request.build_opener(NoRedirect).open(urllib.request.Request(url, headers=headers, data=data), timeout=15) as response:
        payload = response.read(65537)
        if len(payload) > 65536:
            raise ValueError('oversized credential response')
        return json.loads(payload)


def credential(env):
    for key in ('BENCHMARK_TENANT', 'BENCHMARK_CLIENT', 'BENCHMARK_AUDIENCE'):
        if not re.fullmatch('[a-fA-F0-9]{8}(-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}', env[key]):
            raise ValueError('invalid identity setting')
    url = urllib.parse.urlsplit(env['ACTIONS_ID_TOKEN_REQUEST_URL'])
    if url.scheme != 'https' or not (url.hostname or '').endswith('.actions.githubusercontent.com') or url.username or url.password or url.port or url.fragment:
        raise ValueError('untrusted GitHub credential endpoint')
    query = urllib.parse.parse_qsl(url.query)
    query = [(k, v) for k, v in query if k != 'audience'] + [('audience', 'api://AzureADTokenExchange')]
    address = urllib.parse.urlunsplit(url._replace(query=urllib.parse.urlencode(query)))
    assertion = fetch(address, {'Authorization': 'Bearer ' + env['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})['value']
    data = urllib.parse.urlencode(dict(client_id=env['BENCHMARK_CLIENT'], scope=env['BENCHMARK_AUDIENCE'] + '/.default', grant_type='client_credentials', client_assertion_type='urn:ietf:params:oauth:client-assertion-type:jwt-bearer', client_assertion=assertion)).encode()
    result = fetch('https://login.microsoftonline.com/' + env['BENCHMARK_TENANT'] + '/oauth2/v2.0/token', {'Content-Type': 'application/x-www-form-urlencoded'}, data)
    value = result['access_token']
    if not isinstance(value, str) or not 1 <= len(value) <= 16384 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError('invalid credential')
    return value


def request(env):
    for key in ('BENCHMARK_TARGET_COMMIT', 'BENCHMARK_CONFIG_COMMIT'):
        if not re.fullmatch('[a-f0-9]{40}', env[key]):
            raise ValueError('commits must be fixed SHAs')
    path = env['BENCHMARK_CONFIG_PATH']
    if not re.fullmatch(r'benchmark/configs/[A-Za-z0-9_/-]+\.json', path) or '..' in path:
        raise ValueError('invalid configuration path')
    root = Path(env['BENCHMARK_CONFIG_ROOT']).resolve()
    file = (root / path).resolve()
    if not file.is_relative_to(root) or not 0 < file.stat().st_size <= 16384:
        raise ValueError('invalid configuration file')
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('duplicate configuration property')
            value[key] = item
        return value
    config = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=unique)
    repository = env['GITHUB_REPOSITORY']
    if repository not in ('Cysharp/MagicOnion', 'Cysharp/Actions') or not env['GITHUB_RUN_ID'].isdigit():
        raise ValueError('unapproved request source')
    target = dict(repository='Cysharp/MagicOnion', commit=env['BENCHMARK_TARGET_COMMIT'])
    branch = env.get('BENCHMARK_TARGET_BRANCH')
    if branch:
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,99}', branch) or '..' in branch or '//' in branch or branch.endswith(('/', '.')):
            raise ValueError('invalid target branch label')
        target['branch'] = branch
    return dict(configuration=config, configSource=dict(commit=env['BENCHMARK_CONFIG_COMMIT'], path=path), target=target, source=dict(repository=repository, workflowRunId=env['GITHUB_RUN_ID'], runAttempt=int(env['GITHUB_RUN_ATTEMPT']), jobKey=hashlib.sha256((env['BENCHMARK_JOB_KEY'] + '\n' + path).encode()).hexdigest()))


def write_token(path, value):
    temp = path.with_suffix('.new')
    descriptor = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
        stream.write(value)
    os.replace(temp, path)


def main():
    env = os.environ
    payload = request(env)
    work = Path(tempfile.mkdtemp(prefix='benchmark-', dir=env['RUNNER_TEMP']))
    request_file, token_file = work / 'request.json', work / 'token'
    request_file.write_text(json.dumps(payload), encoding='utf-8')
    result = Path(env['BENCHMARK_RESULT']).resolve()
    result.parent.mkdir(parents=True, exist_ok=True)
    cli = Path(env['BENCHMARK_CTL']).resolve()
    arguments = ['dotnet', str(cli), 'run', '--request', str(request_file), '--endpoint', env['BENCHMARK_ENDPOINT'], '--token-file', str(token_file), '--state', str(work / 'state.json'), '--result', str(result), '--timeout-minutes', '110']
    child_env = {k: v for k, v in env.items() if not k.startswith('ACTIONS_ID_TOKEN_REQUEST_')}
    process = None
    stop = False
    def cancel(*_):
        nonlocal stop
        stop = True
        if process is not None and process.poll() is None:
            process.terminate()
    signal.signal(signal.SIGINT, cancel)
    signal.signal(signal.SIGTERM, cancel)
    refresh = time.monotonic() + 120
    try:
        write_token(token_file, credential(env))
        if stop:
            return 130
        process = subprocess.Popen(arguments, env=child_env, stdout=subprocess.DEVNULL)
        while process.poll() is None:
            if stop:
                process.terminate()
                try:
                    process.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    process.kill()
                return 130
            if time.monotonic() >= refresh:
                write_token(token_file, credential(env))
                refresh = time.monotonic() + 120
            time.sleep(0.25)
        if process.returncode:
            return process.returncode
        value = json.loads(result.read_text(encoding='utf-8'))
        if not re.fullmatch('[a-f0-9]{32}', value['runId']):
            raise ValueError('invalid result identity')
        with open(env['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write('run-id=' + value['runId'] + '\n')
        with open(env['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
            stream.write('Benchmark succeeded: `' + value['runId'] + '`\n')
        return 0
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=6)
            except subprocess.TimeoutExpired:
                process.kill()
        token_file.unlink(missing_ok=True)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        print('Benchmark adapter failed. No credential or private response is printed.', file=sys.stderr)
        sys.exit(1)
