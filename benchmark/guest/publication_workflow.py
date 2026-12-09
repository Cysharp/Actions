"""Plan the package identity from trusted workflow inputs."""
import json
import os
from pathlib import Path
import re
import sys

GUEST_ROOT = Path(__file__).resolve().parent
PROFILE = json.loads((GUEST_ROOT / 'profile.json').read_text())['id']
sys.path.insert(0, str(GUEST_ROOT.parent / 'tools'))
from configuration import ConfigurationSource

def build_variant(build):
    repository = {'source': 'repository'}
    nuget = {'source': 'nuget', 'version': '6.1.4'}
    if build == {'server': repository, 'client': repository}:
        return 'repository'
    for role, other in (('client', 'server'), ('server', 'client')):
        if build == {role: nuget, other: repository}:
            return f'nuget-{role}-6-1-4'
    raise ValueError('unsupported build')

def selection(env):
    for key in ('BENCHMARK_TARGET_COMMIT', 'BENCHMARK_CONFIG_COMMIT', 'BENCHMARK_CONTROL_SHA'):
        if not re.fullmatch('[a-f0-9]{40}', env[key]):
            raise ValueError('full commit required')
    for key in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT'):
        if not re.fullmatch('[1-9][0-9]{0,19}', env[key]):
            raise ValueError('invalid workflow identity')
    paths = json.loads(env['BENCHMARK_CONFIG_PATHS'])
    if (not isinstance(paths, list) or not 1 <= len(paths) <= 16
            or any(not isinstance(path, str) for path in paths) or len(set(paths)) != len(paths)):
        raise ValueError('one to sixteen unique configurations required')
    configurations = ConfigurationSource(env['BENCHMARK_CONFIG_ROOT'])
    variants = set()
    for path in paths:
        config = configurations.read(path)
        if config['environment']['runtime'] != PROFILE:
            raise ValueError('unsupported runtime profile')
        variants.add(build_variant(config['build']))
    if len(variants) != 1:
        raise ValueError('one build variant per publication')
    variant = variants.pop()
    name = '-'.join((PROFILE, env['BENCHMARK_TARGET_COMMIT'], env['GITHUB_RUN_ID'], env['GITHUB_RUN_ATTEMPT']))
    return (name if variant == 'repository' else name + '-' + variant), variant

def plan(env):
    return selection(env)[0]

if __name__ == '__main__':
    try:
        if sys.argv[1:] not in ([], ['plan']):
            raise ValueError('unsupported planning command')
        name, variant = selection(os.environ)
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write('package-name=' + name + '\nbuild-variant=' + variant + '\nruntime-id=' + PROFILE + '\n')
    except (ValueError, OSError, KeyError, TypeError):
        print('Benchmark publication planning failed. Check the pinned configuration and revisions.', file=sys.stderr)
        raise SystemExit(1)
