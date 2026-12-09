"""Offline GitHub adapter tests; no GitHub/Entra requests are sent."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('adapter', Path(__file__).with_name('github_adapter.py'))
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class AdapterTests(unittest.TestCase):
    def identity(self):
        return dict(BENCHMARK_TENANT='10000000-0000-0000-0000-000000000001', BENCHMARK_CLIENT='10000000-0000-0000-0000-000000000002', BENCHMARK_AUDIENCE='10000000-0000-0000-0000-000000000003', ACTIONS_ID_TOKEN_REQUEST_URL='https://vstoken.actions.githubusercontent.com/idtoken?api-version=2', ACTIONS_ID_TOKEN_REQUEST_TOKEN='github-secret')

    def test_exchange_is_tenant_and_audience_bound(self):
        with patch.object(adapter, 'fetch', side_effect=[{'value':'oidc'}, {'access_token':'entra-token'}]) as fetch:
            self.assertEqual('entra-token', adapter.credential(self.identity()))
            self.assertIn('audience=api%3A%2F%2FAzureADTokenExchange', fetch.call_args_list[0].args[0])
            self.assertEqual('https://login.microsoftonline.com/10000000-0000-0000-0000-000000000001/oauth2/v2.0/token', fetch.call_args_list[1].args[0])
            self.assertIn(b'scope=10000000-0000-0000-0000-000000000003%2F.default', fetch.call_args_list[1].args[2])

    def test_token_endpoint_cannot_redirect_credentials(self):
        for url in ['http://vstoken.actions.githubusercontent.com/x', 'https://evil.example/x', 'https://user@vstoken.actions.githubusercontent.com/x', 'https://vstoken.actions.githubusercontent.com:443/x']:
            with self.subTest(url=url), patch.object(adapter, 'fetch', side_effect=AssertionError):
                with self.assertRaises(ValueError):
                    adapter.credential(dict(self.identity(), ACTIONS_ID_TOKEN_REQUEST_URL=url))

    def test_configuration_is_data_and_matrix_source_is_preserved(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); file = root / 'benchmark/configs/unary.json'; file.parent.mkdir(parents=True); file.write_text('{"schemaVersion":1}')
            env = dict(BENCHMARK_CONFIG_ROOT=temp, BENCHMARK_CONFIG_PATH='benchmark/configs/unary.json', BENCHMARK_CONFIG_COMMIT='b'*40, BENCHMARK_TARGET_COMMIT='a'*40, GITHUB_REPOSITORY='Cysharp/Actions', GITHUB_RUN_ID='123', GITHUB_RUN_ATTEMPT='2', BENCHMARK_JOB_KEY='matrix-0')
            request = adapter.request(env)
            self.assertEqual('Cysharp/Actions', request['source']['repository'])
            self.assertEqual(2, request['source']['runAttempt'])
            self.assertNotIn('branch', request['target'])
            labeled = adapter.request(dict(env, BENCHMARK_TARGET_BRANCH='release/7.0'))
            self.assertEqual({'repository': 'Cysharp/MagicOnion', 'commit': 'a'*40, 'branch': 'release/7.0'}, labeled['target'])
            self.assertNotEqual(request['source']['jobKey'], adapter.request(dict(env, BENCHMARK_JOB_KEY='matrix-1'))['source']['jobKey'])
            for key, value in [('BENCHMARK_CONFIG_PATH','../secret.json'), ('BENCHMARK_CONFIG_COMMIT','main'), ('GITHUB_REPOSITORY','external/repo'), ('BENCHMARK_TARGET_BRANCH','main,legend:forged')]:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    adapter.request(dict(env, **{key:value}))
            file.write_text('{"schemaVersion":1,"schemaVersion":2}')
            with self.assertRaises(ValueError):
                adapter.request(env)

    def test_credential_replacement_is_atomic(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'token'
            adapter.write_token(path, 'first'); adapter.write_token(path, 'second')
            self.assertEqual('second', path.read_text())
            self.assertFalse(path.with_suffix('.new').exists())


if __name__ == '__main__':
    unittest.main()
