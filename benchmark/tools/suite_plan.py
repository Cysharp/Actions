"""Resolve reviewed public configuration paths, without importing configuration code."""
import json
import os
from pathlib import Path
import re
import sys

from configuration import ConfigurationSource


def resolve(root, suite, explicit, accept_changes):
    source = ConfigurationSource(root)
    if suite:
        if not re.fullmatch('[a-z0-9_]{1,80}', suite): raise ValueError('Invalid legacy suite name.')
        entry = source.inventory['suites'][suite]
        if entry['blocked']: raise ValueError('This legacy suite has unsupported conditions; inspect the compatibility report. No jobs were omitted.')
        if not accept_changes: raise ValueError('Explicit acknowledgement of the new baseline is required.')
        paths = entry['paths']
    else:
        paths = json.loads(explicit)
    return validate_paths(source, paths, 16)


def validate_paths(source, paths, limit):
    if not isinstance(paths, list) or not 1 <= len(paths) <= limit:
        raise ValueError(f'One to {limit} configurations required.')
    if any(not isinstance(path, str) for path in paths):
        raise ValueError('Invalid configuration path.')
    if len(set(paths)) != len(paths): raise ValueError('Duplicate configuration path.')
    for path in paths:
        source.read(path)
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
