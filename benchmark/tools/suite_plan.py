"""Resolve reviewed public configuration paths, without importing configuration code."""
import json
import os
from pathlib import Path
import re
import sys


def unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value: raise ValueError('duplicate property')
        value[key] = item
    return value


def resolve(root, suite, explicit, accept_changes):
    if suite:
        if not re.fullmatch('[a-z0-9_]{1,80}', suite): raise ValueError('Invalid legacy suite name.')
        file = (root / 'benchmark/legacy-inventory.json').resolve()
        if not file.is_relative_to(root.resolve()) or file.stat().st_size > 1024 * 1024:
            raise ValueError('Invalid suite inventory.')
        inventory = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=unique)
        entry = inventory['suites'][suite]
        if entry['blocked']: raise ValueError('This legacy suite has unsupported conditions; inspect the compatibility report. No jobs were omitted.')
        if not accept_changes: raise ValueError('Explicit acknowledgement of the new baseline is required.')
        paths = entry['paths']
    else:
        paths = json.loads(explicit)
    return validate_paths(root, paths, 16)


def validate_paths(root, paths, limit):
    if not isinstance(paths, list) or not 1 <= len(paths) <= limit:
        raise ValueError(f'One to {limit} configurations required.')
    if any(not isinstance(path, str) or not re.fullmatch(r'benchmark/configs/[A-Za-z0-9_/-]+\.json', path) or '..' in path for path in paths):
        raise ValueError('Invalid configuration path.')
    if len(set(paths)) != len(paths): raise ValueError('Duplicate configuration path.')
    for path in paths:
        file = (root / path).resolve()
        if not file.is_relative_to(root.resolve()) or not 0 < file.stat().st_size <= 16384:
            raise ValueError('Invalid configuration file.')
    return paths


if __name__ == '__main__':
    try:
        paths = resolve(Path(os.environ['BENCHMARK_CONFIG_ROOT']), os.environ.get('BENCHMARK_LEGACY_SUITE', ''),
                        os.environ['BENCHMARK_CONFIG_PATHS'], os.environ.get('BENCHMARK_ACCEPT_CHANGES') == 'true')
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write('configuration-paths=' + json.dumps(paths, separators=(',', ':')) + '\n')
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
            stream.write('## Benchmark plan\n\n' + str(len(paths)) + ' configurations. Publication must succeed before execution.\n\n')
            stream.write('\n'.join('- `' + path + '`' for path in paths) + '\n')
    except (ValueError, KeyError, TypeError, OSError):
        print('Benchmark plan rejected. Check the reviewed suite, baseline acknowledgement and configuration paths.', file=sys.stderr)
        sys.exit(1)
