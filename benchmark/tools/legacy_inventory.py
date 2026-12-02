"""Offline comparison only. Reads legacy YAML as data; never executes its scripts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import yaml

ROOT = Path(__file__).resolve().parents[2]
DIFFERENCES = [
    'VM/OS and fixed .NET runtime form a new performance baseline.',
    'CI becomes two separate requests; server lifetime and execution order differ.',
    'Managed result validation replaces the legacy guest Datadog key check. Dashboard parity requires live verification.',
    'ADE expiry/reuse names become service-managed leases and cleanup; no fixed RG is requested.',
]


def arguments(template, job):
    def replace(match):
        key = match[1]
        if key not in job and key not in ('buildArgsClient', 'buildArgsServer'):
            raise ValueError('missing placeholder: ' + key)
        return str(job.get(key, ''))
    expanded = re.sub(r'\{\{\s*(\w+)\s*\}\}', replace, template)
    if '{{' in expanded:
        raise ValueError('unresolved placeholder')
    outer = shlex.split(expanded)
    if len(outer) != 4 or outer[::2] != ['--run-args', '--build-args']:
        raise ValueError('custom shell arguments are not supported')
    tokens = shlex.split(outer[1])
    if len(tokens) % 2 or len(set(tokens[::2])) != len(tokens[::2]):
        raise ValueError('ambiguous options')
    return dict(zip(tokens[::2], tokens[1::2])), outer[3]


def convert(config, job, base):
    client, client_build = arguments(config['benchmark-client-run-script-args'], job)
    server, server_build = arguments(config['benchmark-server-run-script-args'], job)
    reasons = []
    expected = {'type', 'apt-tools', 'dotnet-version', 'benchmark-location', 'benchmark-expire-min', 'benchmark-timeout-min',
                'benchmark-client-run-script-path', 'benchmark-client-run-script-args', 'benchmark-server-run-script-path',
                'benchmark-server-run-script-args', 'benchmark-server-stop-script-path', 'jobs'}
    if set(config) - expected: reasons.append('unmapped config properties')
    if set(job) - {'tags', 'protocol', 'channels', 'streams', 'serialization', 'buildArgsClient', 'buildArgsServer', 'scenario'}:
        reasons.append('unmapped job properties')
    for role in ('client', 'server'):
        if config[f'benchmark-{role}-run-script-path'] != f'.github/scripts/benchmark-{role}-run.sh':
            reasons.append('custom script')
    if config.get('benchmark-server-stop-script-path') != '.github/scripts/benchmark-server-stop.sh':
        reasons.append('custom cleanup')
    allowed = {'-u', '--protocol', '-s', '--rounds', '--channels', '--streams', '--serialization', '--validate', '--tags', '-d', '-w'}
    if set(client) - allowed or set(server) != {'-u', '--protocol', '--serialization', '--validate', '--tags'}:
        reasons.append('unmapped options')
    if client.get('-u') != 'http://${BENCHMARK_SERVER_NAME}:5000' or server.get('-u') != 'http://0.0.0.0:5000':
        reasons.append('custom endpoint')
    if any(client.get(key) != server.get(key) for key in ('--protocol', '--serialization', '--validate', '--tags')):
        reasons.append('client/server mismatch')
    if client.get('--protocol') not in ('h2c', 'h2', 'h3'): reasons.append('protocol ' + client.get('--protocol', '?'))
    build = {'client': {'source': 'repository'}, 'server': {'source': 'repository'}}
    for role, value in (('client', client_build), ('server', server_build)):
        if value == f'--p:UseNuGet{role.capitalize()}=6.1.4':
            build[role] = {'source': 'nuget', 'version': '6.1.4'}
        elif value:
            reasons.append('unsupported build arguments')
    if all(role['source'] == 'nuget' for role in build.values()):
        reasons.append('both roles use NuGet')
    scenario = client.get('-s')
    if scenario not in ('CI', 'Unary', 'StreamingHub', 'ServerStreaming', 'Broadcast15Fps', 'Broadcast30Fps', 'Broadcast60Fps'): reasons.append('scenario ' + str(scenario))
    if str(config['dotnet-version']) != '10.0': reasons.append('runtime major')
    if config['benchmark-location'] not in ('japaneast', 'eastus'): reasons.append('region')
    if client.get('--validate') != 'true': reasons.append('validation option')
    if config.get('apt-tools', '') not in ('', 'libmsquic'): reasons.append('custom packages')
    if client.get('--serialization') not in ('messagepack', 'memorypack'): reasons.append('serialization')
    result = []
    if not reasons:
        for name in (('unary', 'streaminghub') if scenario == 'CI' else (scenario.lower(),)):
            value = json.loads(json.dumps(base))
            value['environment']['region'] = config['benchmark-location']
            value['build'] = {role: build[role] for role in ('server', 'client')}
            value['benchmark'] = dict(scenario=name, serialization=client['--serialization'], protocol=client['--protocol'],
                                     streams=int(client['--streams']), channels=int(client['--channels']),
                                     warmupSeconds=int(client.get('-w', 10)), measurementSeconds=int(client.get('-d', 10)),
                                     iterations=int(client['--rounds']))
            value['execution']['maxRunMinutes'] = config['benchmark-timeout-min']
            b = value['benchmark']
            if not (1 <= b['streams'] <= 256 and 1 <= b['channels'] <= 10000 and b['streams'] * b['channels'] <= 10000
                    and 0 <= b['warmupSeconds'] <= 300 and 10 <= b['measurementSeconds'] <= 600 and 1 <= b['iterations'] <= 5
                    and 5 <= value['execution']['maxRunMinutes'] <= 30
                    and b['iterations'] * (b['warmupSeconds'] + b['measurementSeconds']) + 300 <= value['execution']['maxRunMinutes'] * 60):
                raise ValueError('measurement outside v2 bounds')
            identity = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]
            value['name'] = 'magiconion-legacy-trial-' + identity
            result.append(('benchmark/configs/legacy/' + identity + '.json', value))
    return dict(client=client, server=server, clientBuild=client_build, serverBuild=server_build,
                region=config['benchmark-location'], expiryMinutes=config['benchmark-expire-min'],
                timeoutMinutes=config['benchmark-timeout-min'], reasons=reasons), result


def inventory(source):
    client_source = (source / 'perf/BenchmarkApp/PerformanceTest.Client/Program.cs').read_text(encoding='utf-8-sig')
    if not re.search(r'int warmup = 10\b', client_source) or not re.search(r'int duration = 10\b', client_source) or 'x == ScenarioType.Unary || x == ScenarioType.StreamingHub' not in client_source:
        raise ValueError('Client defaults or CI expansion changed; review the mapping before regenerating.')
    contracts = {path: hashlib.sha256((source / path).read_bytes()).hexdigest() for path in (
        'perf/BenchmarkApp/PerformanceTest.Client/Program.cs', '.github/scripts/benchmark-client-run.sh',
        '.github/scripts/benchmark-server-run.sh', '.github/scripts/benchmark-server-stop.sh')}
    base = json.loads((ROOT / 'benchmark/configs/unary.json').read_text())
    entries, suites, generated = {}, {}, {}
    for file in sorted((source / 'perf/BenchmarkApp/configs').glob('*.yaml')):
        config = yaml.safe_load(file.read_text(encoding='utf-8-sig'))
        entry = dict(sha256=hashlib.sha256(file.read_bytes()).hexdigest())
        entries[file.stem] = entry
        if config.get('type') == 'loader':
            entry['branches'] = config['branch-configs']
            continue
        entry['rows'] = []
        candidates = []
        for index, job in enumerate(config['jobs']):
            row, outputs = convert(config, job, base)
            row['job'] = index + 1
            row['paths'] = [path for path, _ in outputs]
            entry['rows'].append(row)
            candidates.extend(outputs)
        blocked = sorted({reason for row in entry['rows'] for reason in row['reasons']})
        paths = list(dict.fromkeys(path for path, _ in candidates))
        if len(paths) > 16: blocked.append('more than sixteen configurations')
        suites[file.stem] = dict(paths=[] if blocked else paths, blocked=blocked)
        if not blocked: generated.update(candidates)
    for key, entry in entries.items():
        if 'branches' in entry:
            suites[key] = dict(paths=[], blocked=['multi-branch loader requires exact target SHAs and all child conditions; no partial execution'])
    revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    return dict(sourceCommit=revision, sourceContracts=contracts, differences=DIFFERENCES, entries=entries, suites=suites), generated


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--write', action='store_true')
    args = parser.parse_args()
    report, configs = inventory(args.source)
    report_path = ROOT / 'benchmark/legacy-inventory.json'
    outputs = {str(report_path.relative_to(ROOT)): report, **configs}
    for name, value in outputs.items():
        path = ROOT / name
        text = json.dumps(value, ensure_ascii=False, indent=2) + '\n'
        if args.write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        elif not path.exists() or path.read_text(encoding='utf-8') != text:
            raise SystemExit('Inventory drift: ' + name)
    print(f'{len(report["entries"])} legacy files; {sum(len(e.get("rows", [])) for e in report["entries"].values())} matrix rows; {len(configs)} trial configurations. No cloud access.')
