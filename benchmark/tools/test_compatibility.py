import json
from pathlib import Path
import tempfile
import unittest
import yaml
import legacy_inventory as legacy
from suite_plan import resolve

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
                paths = resolve(ROOT, key, '[]', True)
                expected = {path for row in report['entries'][key]['rows'] for path in row['paths']}
                self.assertEqual(expected, set(paths))
                self.assertTrue(1 <= len(paths) <= 16)
                with self.assertRaises(ValueError): resolve(ROOT, key, '[]', False)

    def test_generated_conditions_preserve_ci_dimensions_and_timing(self):
        report = json.loads((ROOT / 'benchmark/legacy-inventory.json').read_text())
        for name, suite in report['suites'].items():
            if suite['blocked']: continue
            for row in report['entries'][name]['rows']:
                for path in row['paths']:
                    config = json.loads((ROOT / path).read_text())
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


if __name__ == '__main__': unittest.main()
