import json
from pathlib import Path
import tempfile
import unittest
import publication_workflow as workflow

class WorkflowTests(unittest.TestCase):
    def fixture(self, root):
        path = root / 'benchmark/configs/unary.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({'environment':{'runtime':workflow.PROFILE},'build':{'server':{'source':'repository'},'client':{'source':'repository'}}}))
        return dict(BENCHMARK_CONTROL_SHA='c'*40, BENCHMARK_TARGET_COMMIT='a'*40,
                    BENCHMARK_CONFIG_COMMIT='b'*40, BENCHMARK_CONFIG_ROOT=str(root),
                    BENCHMARK_CONFIG_PATHS='["benchmark/configs/unary.json"]', GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='1',
                    BENCHMARK_PACKAGE=str(root), BENCHMARK_ENDPOINT='https://publisher.example')

    def test_package_name_binds_commit_attempt_and_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            env = self.fixture(Path(directory))
            name = workflow.plan(env)
            self.assertIn(workflow.PROFILE, name)
            self.assertIn('a'*40, name)
            env['GITHUB_RUN_ATTEMPT']='2'
            self.assertNotEqual(name, workflow.plan(env))

    def test_plan_rejects_unsafe_or_unsupported_inputs(self):
        for fault in ('path','sha','many','duplicate','runtime','nuget','duplicate-property'):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                root=Path(directory);env=self.fixture(root);path=root/'benchmark/configs/unary.json'
                if fault=='path':env['BENCHMARK_CONFIG_PATHS']='["../escape.json"]'
                if fault=='sha':env['BENCHMARK_TARGET_COMMIT']='main'
                if fault=='many':env['BENCHMARK_CONFIG_PATHS']=json.dumps([f'benchmark/configs/{i}.json' for i in range(17)])
                if fault=='duplicate':env['BENCHMARK_CONFIG_PATHS']='["benchmark/configs/unary.json","benchmark/configs/unary.json"]'
                if fault=='duplicate-property':path.write_text('{"build":{},"build":{}}')
                if fault in ('runtime','nuget'):
                    data=json.loads(path.read_text())
                    if fault=='runtime':data['environment']['runtime']='other'
                    else:data['build']['client']={'source':'nuget','version':'1.0.0'}
                    path.write_text(json.dumps(data))
                with self.assertRaises((ValueError, KeyError)):
                    workflow.plan(env)

    def test_comparison_plan_selects_one_build_variant(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            env = self.fixture(root)
            config_path = root / 'benchmark/configs/unary.json'
            config = json.loads(config_path.read_text())
            config['build']['client'] = {'source': 'nuget', 'version': '6.1.4'}
            config_path.write_text(json.dumps(config))
            name, variant = workflow.selection(env)
            self.assertEqual('nuget-client-6-1-4', variant)
            self.assertTrue(name.endswith('-nuget-client-6-1-4'))


if __name__=='__main__':unittest.main()
