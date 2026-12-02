import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from artifact_manifest import package
import test_artifact_manifest
from upload_artifacts import endpoint, publish, send, NoRedirect

class UploadTests(unittest.TestCase):
    def test_endpoint_rejects_credentials_and_non_https(self):
        for value in ('http://cloud.example', 'https://user:secret@cloud.example', 'https://cloud.example?token=x', 'https://cloud.example#fragment'):
            with self.subTest(value=value), self.assertRaises(ValueError): endpoint(value)
        self.assertEqual('http://localhost:5088/local-api/publisher', endpoint('http://localhost:5088/local-api/publisher/', True))
        with self.assertRaises(ValueError): NoRedirect().redirect_request(None)

    def test_package_is_validated_before_upload_and_only_hashes_are_registered(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); runtime = test_artifact_manifest.ArtifactManifestTests().fixture(root)
            package(root, runtime, 'a' * 40)
            with patch('upload_artifacts.send', return_value={'published': True}) as call:
                publish(root, 'a' * 40, 'runtime-v1', 'https://publisher.example', 'token', runtime)
                self.assertEqual(3, call.call_count)
                body = json.loads(call.call_args.args[3])
                self.assertEqual(runtime, body['runtimeArchive'])
                self.assertEqual(json.loads((root/'build-metadata.json').read_text())['buildDate'], body['buildDate'])
                self.assertNotIn('url', body)
                self.assertNotIn('server', body)
            with patch('upload_artifacts.send') as call:
                with self.assertRaises(ValueError): publish(root, 'b' * 40, 'runtime-v1', 'https://publisher.example', 'token', runtime)
                call.assert_not_called()

    def test_invalid_build_date_is_rejected_before_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);runtime=test_artifact_manifest.ArtifactManifestTests().fixture(root)
            package(root,runtime,'a'*40)
            for date in ('2026-02-30','20261202',None):
                (root/'build-metadata.json').write_text(json.dumps({'buildDate':date}))
                with patch('upload_artifacts.send') as call:
                    with self.assertRaises(ValueError):publish(root,'a'*40,'runtime-v1','https://publisher.example','token',runtime)
                    call.assert_not_called()
            (root/'build-metadata.json').unlink()
            with patch('upload_artifacts.send',return_value={}) as call:
                publish(root,'a'*40,'runtime-v1','https://publisher.example','token',runtime)
                self.assertNotIn('buildDate',json.loads(call.call_args.args[3]))

    def test_retry_reopens_the_same_binary_and_does_not_follow_redirect(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'archive'; path.write_bytes(b'archive')
            attempts=[]
            class Response:
                def __enter__(self): return self
                def __exit__(self,*args): pass
                def read(self,*args): return b'{"uploaded":true}'
            class Opener:
                def open(self, request, **kwargs):
                    attempts.append(request.data.read())
                    if len(attempts)==1: raise HTTPError('https://publisher.example',503,'failure',{},None)
                    return Response()
            with patch('upload_artifacts.urllib.request.build_opener',return_value=Opener()),patch('upload_artifacts.time.sleep'):
                self.assertTrue(send('https://publisher.example','token','artifact-content/hash',path,binary=True)['uploaded'])
            self.assertEqual([b'archive', b'archive'],attempts)

if __name__ == '__main__': unittest.main()
