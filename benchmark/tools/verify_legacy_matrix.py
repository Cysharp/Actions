"""Compare the inventory with actual, trusted CysharpActions loader/matrix output."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
from legacy_inventory import arguments

parser = argparse.ArgumentParser()
parser.add_argument('--source', type=Path, required=True)
parser.add_argument('--cli', type=Path, required=True)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
inventory = json.loads((root / 'benchmark/legacy-inventory.json').read_text())
with tempfile.TemporaryDirectory() as directory:
    for name, entry in inventory['entries'].items():
        output = Path(directory) / (name + '.txt')
        loader = 'branches' in entry
        command = ['dotnet', str(args.cli.resolve()), 'benchmark-loader2matrix' if loader else 'benchmark-config2matrix',
                   '--config-path', str(args.source.resolve() / 'perf/BenchmarkApp/configs' / (name + '.yaml'))]
        if loader: command += ['--benchmark-name-prefix', 'compat', '--branch', 'main']
        subprocess.run(command, env={**os.environ, 'GITHUB_OUTPUT':str(output)}, check=True, stdout=subprocess.DEVNULL, timeout=30)
        line = next(x.removeprefix('matrix=') for x in output.read_text(encoding='utf-8-sig').splitlines() if x.startswith('matrix='))
        rows = json.loads(line)['include']
        if loader:
            expected = [dict(benchmarkName='compat'+x['suffix'], branch=x['branch'], config=x['config']) for x in entry['branches']]
            assert rows == expected, name
        else:
            assert len(rows) == len(entry['rows']), name
            for actual, expected in zip(rows, entry['rows']):
                for role in ('client', 'server'):
                    options, build = arguments(actual[f'benchmark-{role}-run-script-args'], {})
                    assert options == expected[role] and build == expected[role+'Build'], (name, role)
                assert actual['benchmark-location'] == expected['region'], name
                assert actual['benchmark-timeout-min'] == expected['timeoutMinutes'], name
                assert actual['benchmark-expire-min'] == expected['expiryMinutes'], name
print('Legacy CLI parity: 1 loader / 6 branches and 126 execution matrix rows matched. No workflow was started.')
