import json
from pathlib import Path
import tempfile
import unittest

from artifact_manifest import package, load


class ArtifactManifestTests(unittest.TestCase):
    def fixture(self, root):
        runtime = json.loads((Path(__file__).parent / 'runtime.json').read_text())
        for role in ('server', 'client'):
            source = root / role
            source.mkdir()
            entry = 'PerformanceTest.' + role.capitalize()
            (source / (entry + '.dll')).write_bytes(b'fixture')
            options = dict(framework=dict(name='Microsoft.NETCore.App', version=runtime['version'])) if role == 'client' else dict(frameworks=[dict(name='Microsoft.NETCore.App', version=runtime['version']), dict(name='Microsoft.AspNetCore.App', version=runtime['version'])])
            (source / (entry + '.runtimeconfig.json')).write_text(json.dumps(dict(runtimeOptions=options)))
        return runtime

    def test_repeat_packaging_is_stable_and_load_checks_both_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = self.fixture(root)
            first = package(root, runtime, 'a' * 40)
            self.assertEqual(first, package(root, runtime, 'a' * 40))
            self.assertEqual(first, load(root, runtime))
            (root / 'cache' / (first['client']['sha256'] + '.tar.gz')).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                load(root, runtime)

    def test_missing_entry_and_wrong_runtime_are_rejected(self):
        for fault in ('missing', 'runtime'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                runtime = self.fixture(root)
                if fault == 'missing':
                    (root / 'client' / 'PerformanceTest.Client.dll').unlink()
                else:
                    runtime['version'] = '10.0.99'
                with self.assertRaises(ValueError):
                    package(root, runtime, 'a' * 40)
                self.assertFalse((root / 'artifact-manifest.json').exists())

    def test_manifest_cannot_change_runtime_or_archive_location(self):
        for fault in ('runtime', 'url', 'commit', 'schema-bool', 'schema-float'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                runtime = self.fixture(root)
                manifest = package(root, runtime, 'a' * 40)
                if fault == 'schema-bool': manifest['schemaVersion'] = True
                elif fault == 'schema-float': manifest['schemaVersion'] = 1.0
                elif fault == 'runtime': manifest['runtime'] = {}
                elif fault == 'url': manifest['server']['url'] = 'http://localhost/secret'
                else: manifest['targetCommit'] = 'invalid'
                (root / 'artifact-manifest.json').write_text(json.dumps(manifest))
                with self.assertRaises(ValueError): load(root, runtime)
