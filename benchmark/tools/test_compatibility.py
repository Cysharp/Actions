import json
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
import yaml
import legacy_inventory as legacy
from configuration import ConfigurationSource
from suite_plan import resolve
from schedule_plan import resolve_schedule

ROOT = Path(__file__).resolve().parents[2]


class CompatibilityTests(unittest.TestCase):
    def test_inventory_covers_all_rows_and_never_schedules_a_partial_suite(self):
        report = json.loads((ROOT / 'benchmark/legacy-inventory.json').read_text())
        self.assertEqual(22, len(report['entries']))
        self.assertEqual(126, sum(len(x.get('rows', [])) for x in report['entries'].values()))
        for key, suite in report['suites'].items():
            if suite['blocked']:
                self.assertEqual([], suite['paths'], key)
                with self.assertRaises(ValueError): resolve(ROOT, key, '[]', True)
            else:
                paths = suite['paths']
                expected = {path for row in report['entries'][key]['rows'] for path in row['paths']}
                self.assertEqual(expected, set(paths))
                self.assertGreater(len(paths), 0)
                if len(paths) > 16:
                    with self.assertRaises(ValueError): resolve(ROOT, key, '[]', True)
                else:
                    self.assertEqual(paths, resolve(ROOT, key, '[]', True))
                with self.assertRaises(ValueError): resolve(ROOT, key, '[]', False)

    def test_generated_conditions_preserve_ci_dimensions_and_timing(self):
        report = json.loads((ROOT / 'benchmark/legacy-inventory.json').read_text())
        configurations = ConfigurationSource(ROOT)
        for name, suite in report['suites'].items():
            if suite['blocked']: continue
            for row in report['entries'][name]['rows']:
                for path in row['paths']:
                    config = configurations.read(path)
                    b, old = config['benchmark'], row['client']
                    self.assertEqual((int(old.get('-w', 10)), int(old.get('-d', 10)), int(old['--rounds'])),
                                     (b['warmupSeconds'], b['measurementSeconds'], b['iterations']))
                    self.assertEqual(int(old['--channels']), b['channels'])
                    self.assertEqual(int(old['--streams']), b['streams'])
                    self.assertEqual(old['--serialization'], b['serialization'])
                    self.assertEqual(old['--protocol'], b['protocol'])
                    for role in ('client', 'server'):
                        expected = {'source': 'nuget', 'version': '6.1.4'} if row[role + 'Build'] else {'source': 'repository'}
                        self.assertEqual(expected, config['build'][role])
                    self.assertEqual(row['region'], config['environment']['region'])
                    self.assertEqual(row['timeoutMinutes'], config['execution']['maxRunMinutes'])

    def test_legacy_path_rejects_inventory_drift(self):
        report = json.loads((ROOT / 'benchmark/legacy-inventory.json').read_text())
        path = next(paths[0] for suite in report['suites'].values() if (paths := suite['paths']))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'benchmark').mkdir()
            for entry in report['entries'].values():
                for row in entry.get('rows', []):
                    if path in row['paths']:
                        row['client']['-w'] = '11'
            (root / 'benchmark/legacy-inventory.json').write_text(json.dumps(report))
            override = root / path
            override.parent.mkdir(parents=True)
            override.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'reviewed ID'):
                ConfigurationSource(root).read(path)

    def test_placeholder_missing_and_shell_extension_fail_closed(self):
        with self.assertRaises(ValueError): legacy.arguments('--run-args "{{ unknown }}" --build-args ""', {})
        with self.assertRaises(ValueError): legacy.arguments('--run-args "-s CI" --build-args ""; touch bad', {})

    def test_unmapped_options_and_builds_are_not_silently_dropped(self):
        report = json.loads((ROOT / 'benchmark/legacy-inventory.json').read_text())
        row = report['entries']['issue']['rows'][0]
        import shlex
        def template(options, build=''):
            return '--run-args ' + shlex.quote(shlex.join([part for pair in options.items() for part in pair])) + ' --build-args ' + shlex.quote(build)
        config = {'dotnet-version':10.0, 'apt-tools':'', 'benchmark-location':'japaneast', 'benchmark-expire-min':15,
                  'benchmark-timeout-min':10, 'benchmark-server-stop-script-path':'.github/scripts/benchmark-server-stop.sh'}
        for role in ('client','server'):
            config['benchmark-'+role+'-run-script-path'] = '.github/scripts/benchmark-'+role+'-run.sh'
            config['benchmark-'+role+'-run-script-args'] = template(row[role])
        base = json.loads((ROOT / 'benchmark/configs/unary.json').read_text())
        for fault in ('scenario', 'build', 'option', 'property'):
            changed = dict(config)
            options = dict(row['client'])
            if fault == 'scenario': options['-s'] = 'CustomScenario'
            if fault == 'option': options['--unmapped'] = 'true'
            if fault == 'property': changed['custom-setting'] = 'true'
            changed['benchmark-client-run-script-args'] = template(options, '--p:UseNuGetClient=9.9.9' if fault == 'build' else '')
            result, generated = legacy.convert(changed, {}, base)
            self.assertTrue(result['reasons'], fault)
            self.assertEqual([], generated, fault)

    def test_paths_and_duplicate_inputs_rejected(self):
        for value in ('[]', '["../x"]', '["benchmark/configs/unary.json","benchmark/configs/unary.json"]', '[{}]', '["benchmark/configs/missing.json"]'):
            with self.subTest(value=value), self.assertRaises((ValueError, OSError)):
                resolve(ROOT, '', value, False)
        self.assertEqual(['benchmark/configs/unary.json'], resolve(ROOT, '', '["benchmark/configs/unary.json"]', False))

    def test_untrusted_inventory_cannot_escape_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'benchmark').mkdir()
            (root / 'benchmark/legacy-inventory.json').write_text(json.dumps({'suites':{'test':{'blocked':[], 'paths':['../../secret.json']}}}))
            with self.assertRaises(ValueError): resolve(root, 'test', '[]', True)

    def test_manual_workflow_gates_both_actors_before_cloud_jobs(self):
        workflow = yaml.load((ROOT / '.github/workflows/benchmark-manual-v2.yaml').read_text(), Loader=yaml.BaseLoader)
        jobs = workflow['jobs']
        self.assertEqual({'contents':'read'}, jobs['plan']['permissions'])
        self.assertEqual('plan', jobs['publish']['needs'])
        self.assertEqual(['plan','publish'], jobs['benchmark']['needs'])
        self.assertIn('github.triggering_actor', str(jobs['plan']['steps']))
        self.assertIn("steps.retry-actor.outputs.authorized != 'true'", str(jobs['plan']['steps']))
        for name in ('publish','benchmark'):
            self.assertEqual('${{ needs.plan.outputs.configuration-paths }}', jobs[name]['with']['configuration-paths'])
        self.assertNotIn('issue_comment', workflow['on'])
        self.assertNotIn('schedule', workflow['on'])

    def test_schedule_splits_all_six_branches_and_publishes_each_variant_once(self):
        report = json.loads((ROOT / 'benchmark/legacy-inventory.json').read_text())
        loader = report['entries']['schedule']
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            config = Path(directory) / 'actions'
            shutil.copytree(ROOT / 'benchmark/configs', config / 'benchmark/configs')
            branches = [(Path(branch['config']), report['entries'][Path(branch['config']).stem]) for branch in loader['branches']]
            for relative, entry in [(Path('perf/BenchmarkApp/configs/schedule.yaml'), loader), *branches]:
                file = source / relative
                file.parent.mkdir(parents=True, exist_ok=True)
                content = relative.as_posix().encode()
                file.write_bytes(content)
                entry['sha256'] = hashlib.sha256(content).hexdigest()
            (config / 'benchmark/legacy-inventory.json').write_text(json.dumps(report))
            target = 'a' * 40
            publication, shards = resolve_schedule(config, source, target)
            self.assertEqual({'repository', 'nuget-client-6-1-4', 'nuget-server-6-1-4'}, {job['variant'] for job in publication})
            self.assertEqual(3, len(publication))
            self.assertEqual([16, 14, 16, 14, 15, 8, 8, 6], [len(json.loads(shard['paths'])) for shard in shards])
            self.assertEqual(8, len({shard['key'] for shard in shards}))
            self.assertEqual({target}, {shard['target'] for shard in shards})
            self.assertEqual({'main'}, {shard['branch'] for shard in shards})
            self.assertEqual([path for relative, _ in branches for path in report['suites'][relative.stem]['paths']],
                             [path for shard in shards for path in json.loads(shard['paths'])])
            (source / branches[-1][0]).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'schedule inputs changed'):
                resolve_schedule(config, source, target)


if __name__ == '__main__': unittest.main()
