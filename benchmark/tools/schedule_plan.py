"""Plan the reviewed MagicOnion schedule from immutable source and configuration checkouts."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from suite_plan import unique, validate_paths


GUEST_ROOT = Path(__file__).resolve().parents[1] / 'guest'
PROFILE = json.loads((GUEST_ROOT / 'profile.json').read_text(encoding='utf-8'))['id']
sys.path.insert(0, str(GUEST_ROOT))
from publication_workflow import build_variant


def resolve_schedule(root, source, target_commit):
    if not re.fullmatch('[a-f0-9]{40}', target_commit):
        raise ValueError('Exact MagicOnion commit required.')
    inventory = (root / 'benchmark/legacy-inventory.json').resolve()
    if not inventory.is_relative_to(root.resolve()) or inventory.stat().st_size > 1024 * 1024:
        raise ValueError('Invalid schedule inventory.')
    report = json.loads(inventory.read_text(encoding='utf-8'), object_pairs_hook=unique)
    entries = report['entries']
    loader = entries['schedule']

    def verify_source(relative, entry):
        file = (source / relative).resolve()
        if not file.is_relative_to(source.resolve()) or hashlib.sha256(file.read_bytes().replace(b'\r\n', b'\n')).hexdigest() != entry['sha256']:
            raise ValueError('Legacy schedule inputs changed. Review and regenerate the inventory.')

    verify_source('perf/BenchmarkApp/configs/schedule.yaml', loader)
    shards, publications = [], {}
    suffixes = set()
    for branch in loader['branches']:
        match = re.fullmatch(r'\./perf/BenchmarkApp/configs/([a-z0-9_]+)\.yaml', branch['config'])
        suffix = branch['suffix']
        if branch['branch'] != 'main' or not re.fullmatch(r'(?:-[0-9]{1,3})?', suffix) or suffix in suffixes or not match:
            raise ValueError('Legacy branch has no unambiguous pinned main revision.')
        suffixes.add(suffix)
        name = match[1]
        verify_source(branch['config'], entries[name])
        suite = report['suites'][name]
        rows = entries[name]['rows']
        if suite['blocked'] or any(row['reasons'] for row in rows):
            raise ValueError('A schedule branch contains unsupported conditions.')
        expected = list(dict.fromkeys(path for row in rows for path in row['paths']))
        paths = validate_paths(root, suite['paths'], 256)
        if paths != expected or any(not row['paths'] for row in rows):
            raise ValueError('A schedule branch does not cover every reviewed condition.')
        for path in paths:
            config = json.loads((root / path).read_text(encoding='utf-8'), object_pairs_hook=unique)
            if config['environment']['runtime'] != PROFILE:
                raise ValueError('Unexpected runtime profile.')
            variant = build_variant(config['build'])
            publications.setdefault(variant, dict(variant=variant, paths=json.dumps([path], separators=(',', ':'))))
        for index in range(0, len(paths), 16):
            shards.append(dict(key=f'schedule{suffix}-part-{index // 16 + 1}', branch=branch['branch'],
                               target=target_commit, paths=json.dumps(paths[index:index + 16], separators=(',', ':'))))
    if not shards or sum(len(json.loads(shard['paths'])) for shard in shards) > 256:
        raise ValueError('Schedule exceeds the workflow matrix capacity.')
    return list(publications.values()), shards


if __name__ == '__main__':
    try:
        source = Path(os.environ['BENCHMARK_SOURCE_ROOT'])
        root = Path(os.environ['BENCHMARK_CONFIG_ROOT'])
        control = Path(__file__).resolve().parents[2]
        for checkout, key in ((source, 'BENCHMARK_TARGET_COMMIT'), (root, 'BENCHMARK_CONFIG_COMMIT'), (control, 'BENCHMARK_CONTROL_SHA')):
            actual = subprocess.check_output(['git', '-C', str(checkout), 'rev-parse', 'HEAD'], text=True).strip()
            if actual != os.environ[key]:
                raise ValueError('Checkout does not match the pinned revision.')
        publications, shards = resolve_schedule(root, source, os.environ['BENCHMARK_TARGET_COMMIT'])
        with open(os.environ['GITHUB_OUTPUT'], 'a', encoding='utf-8') as stream:
            stream.write('publications=' + json.dumps(publications, separators=(',', ':')) + '\n')
            stream.write('shards=' + json.dumps(shards, separators=(',', ':')) + '\n')
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as stream:
            stream.write(f'{len(publications)} build variants and {len(shards)} execution shards.\n')
    except (ValueError, TypeError, KeyError, OSError, subprocess.CalledProcessError):
        raise SystemExit('Benchmark schedule rejected. Verify the pinned revisions and reviewed inventory.')
