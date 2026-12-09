"""Read public configuration data from a pinned checkout."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate property')
        result[key] = value
    return result


def legacy_configurations(base, row):
    client = row['client']
    scenario = client['-s']
    configurations = {}
    for name in ('unary', 'streaminghub') if scenario == 'CI' else (scenario.lower(),):
        value = deepcopy(base)
        value['environment']['region'] = row['region']
        value['build'] = {}
        for role in ('server', 'client'):
            build = row[role + 'Build']
            if build and build != f'--p:UseNuGet{role.capitalize()}=6.1.4':
                raise ValueError('Unsupported legacy build arguments.')
            value['build'][role] = {'source': 'nuget', 'version': '6.1.4'} if build else {'source': 'repository'}
        b = value['benchmark'] = dict(
            scenario=name, serialization=client['--serialization'], protocol=client['--protocol'],
            streams=int(client['--streams']), channels=int(client['--channels']),
            warmupSeconds=int(client.get('-w', 10)), measurementSeconds=int(client.get('-d', 10)),
            iterations=int(client['--rounds']))
        timeout = value['execution']['maxRunMinutes'] = row['timeoutMinutes']
        if not (1 <= b['streams'] <= 256 and 1 <= b['channels'] <= 10000 and b['streams'] * b['channels'] <= 10000
                and 0 <= b['warmupSeconds'] <= 300 and 10 <= b['measurementSeconds'] <= 600 and 1 <= b['iterations'] <= 5
                and 5 <= timeout <= 30 and b['iterations'] * (b['warmupSeconds'] + b['measurementSeconds']) + 300 <= timeout * 60):
            raise ValueError('Measurement outside v2 bounds.')
        identity = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]
        value['name'] = 'magiconion-legacy-trial-' + identity
        configurations['benchmark/configs/legacy/' + identity + '.json'] = value
    return configurations


class ConfigurationSource:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self._inventory = None
        self._legacy_rows = None

    def _read_json(self, path, limit):
        file = (self.root / path).resolve()
        if not file.is_relative_to(self.root):
            raise ValueError('Configuration data escapes its checkout.')
        with file.open('rb') as stream:
            data = stream.read(limit + 1)
        if not 0 < len(data) <= limit:
            raise ValueError('Invalid configuration data size.')
        return json.loads(data, object_pairs_hook=unique)

    @property
    def inventory(self):
        if self._inventory is None:
            self._inventory = self._read_json('benchmark/legacy-inventory.json', 1024 * 1024)
        return self._inventory

    def read(self, path):
        if not isinstance(path, str) or not re.fullmatch(r'benchmark/configs/[A-Za-z0-9_/-]+\.json', path) or '..' in path:
            raise ValueError('Invalid configuration path.')
        if not re.fullmatch(r'benchmark/configs/legacy/[a-f0-9]{16}\.json', path):
            return self._read_json(path, 16384)
        try:
            inventory = self.inventory
        except FileNotFoundError:
            inventory = {}
        if 'configurationBase' not in inventory:
            # Earlier approved revisions contain concrete files at these paths.
            return self._read_json(path, 16384)
        if self._legacy_rows is None:
            self._legacy_rows = {
                candidate: row
                for name, suite in inventory['suites'].items() if not suite['blocked']
                for row in inventory['entries'][name]['rows'] if not row['reasons']
                for candidate in row['paths'] if candidate in suite['paths']
            }
        row = self._legacy_rows.get(path)
        if row is None:
            raise ValueError('Unknown legacy configuration.')
        value = legacy_configurations(inventory['configurationBase'], row).get(path)
        if value is None:
            raise ValueError('Reconstructed legacy configuration does not match its reviewed ID.')
        return value
