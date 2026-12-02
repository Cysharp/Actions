"""Trusted workflow adapter. Build output is data; never import or execute it."""
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from upload_artifacts import publish

ROOT = Path(__file__).resolve().parents[1]
PROFILE = json.loads((ROOT / 'guest/profile.json').read_text())['id']

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate property')
        result[key] = value
    return result

def plan(env):
    for key in ('BENCHMARK_TARGET_COMMIT', 'BENCHMARK_CONFIG_COMMIT', 'BENCHMARK_CONTROL_SHA'):
        if not re.fullmatch('[a-f0-9]{40}', env[key]):
            raise ValueError('full commit required')
    for key in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT'):
        if not re.fullmatch('[1-9][0-9]{0,19}', env[key]):
            raise ValueError('invalid workflow identity')
    paths = json.loads(env['BENCHMARK_CONFIG_PATHS'])
    if not isinstance(paths, list) or not 1 <= len(paths) <= 16 or len(set(paths)) != len(paths):
        raise ValueError('one to sixteen unique configurations required')
    root = Path(env['BENCHMARK_CONFIG_ROOT']).resolve()
    for path in paths:
        if not isinstance(path, str) or not re.fullmatch(r'benchmark/configs/[A-Za-z0-9_/-]+\.json', path) or '..' in path:
            raise ValueError('invalid config path')
        file = (root / path).resolve()
        if not file.is_relative_to(root) or not 0 < file.stat().st_size <= 16384:
            raise ValueError('invalid config file')
        config = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=unique)
        if config['environment']['runtime'] != PROFILE or config['build'] != {'server': {'source':'repository'}, 'client': {'source':'repository'}}:
            raise ValueError('unsupported build or runtime profile')
    return PROFILE + '-' + env['BENCHMARK_TARGET_COMMIT'] + '-' + env['GITHUB_RUN_ID'] + '-' + env['GITHUB_RUN_ATTEMPT']

def upload(env, token=None, allow_local=False):
    name = plan(env)
    # Import credentials code from the trusted control checkout, never the package directory.
    if token is None:
        spec = importlib.util.spec_from_file_location('trusted_credentials', ROOT / '.github/actions/benchmark-run/github_adapter.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        token = module.credential(env)
    runtime = json.loads((ROOT / 'guest/runtime.json').read_text())
    result = publish(Path(env['BENCHMARK_PACKAGE']), env['BENCHMARK_TARGET_COMMIT'], PROFILE,
                     env['BENCHMARK_ENDPOINT'], token, runtime, allow_local)
    if result.get('commit') != env['BENCHMARK_TARGET_COMMIT']:
        raise ValueError('publication acknowledgement mismatch')
    return name

if __name__ == '__main__':
    try:
        command = sys.argv[1]
        if command not in ('plan', 'publish'):
            raise ValueError('invalid command')
        name = plan(os.environ) if command == 'plan' else upload(os.environ)
        if command == 'plan':
            with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
                stream.write('package-name=' + name + '\n')
        else:
            print('Published ' + name)
    except (ValueError, OSError, KeyError, TypeError):
        print('Benchmark publication failed. Check configuration, package and publisher access.', file=sys.stderr)
        raise SystemExit(1)
