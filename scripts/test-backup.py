"""Offline integrity tests; no network, credentials or live data."""
import importlib.util
import json
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timezone
from urllib.error import HTTPError
import zipfile
from pathlib import Path

def module(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value

pack = module('pack', 'backup-package.py')
check = module('check', 'backup-verify.py')
preserve = module('preserve', 'backup-preserve.py')
external = module('external', 'backup-external-media.py')

class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'payload'
        self.root.mkdir()
        for name in check.REQUIRED:
            (self.root / name).write_bytes(b'[]' if name.endswith('.json') else b'test')
        self.zip = Path(self.temp.name) / 'backup.zip'
    def make(self):
        pack.package(self.root, self.zip)
    def rewrite(self, transform):
        with zipfile.ZipFile(self.zip) as z:
            records = [(x.filename, z.read(x)) for x in z.infolist()]
        with zipfile.ZipFile(self.zip, 'w') as z:
            for name, data in records:
                name, data = transform(name, data)
                z.writestr(name, data)
    def test_key_rotation_does_not_reuse_lost_key_records(self):
        old = preserve.preservation_prefix('old-test-recipient')
        new = preserve.preservation_prefix('new-test-recipient')
        record = 'articles/same-content-hash.age'
        self.assertNotEqual(old, new)
        self.assertFalse((new + record).startswith(old))
        self.assertEqual(new, preserve.preservation_prefix('new-test-recipient'))
        self.assertTrue(new.startswith('editorial/key-'))
    def test_repeated_content_verified_once_and_new_first(self):
        prefix = 'editorial/test/'
        previous = prefix + 'media/' + preserve.sha256(b'old') + '.age'
        new = prefix + 'media/' + preserve.sha256(b'new') + '.age'
        keys = list(preserve.ordered_unique_records([('media',b'old'),('media',b'old'),('media',b'new'),('media',b'new')],prefix,{previous}))
        self.assertEqual(keys,[(new,b'new'),(previous,b'old')])
    def test_embedded_image_captured_without_network(self):
        (self.root/'articles.json').write_text(json.dumps([{'id':'embedded','image':'data:image/jpeg;base64,/9j/2Q=='}]))
        def fail(url): raise AssertionError('must not fetch embedded data')
        report=external.collect(self.root, fail)
        self.assertTrue(report['complete_for_scope'])
        self.assertEqual(report['records'][0]['capture_source'],'embedded_data')
        self.assertEqual((self.root/report['records'][0]['path']).read_bytes(),bytes.fromhex('ffd8ffd9'))
    def test_exact_local_repaired_asset_captured_without_network(self):
        asset=self.root/'assets'/'editorial'/'iraq-oil-dollar-money-laundering-2026-12-31.webp'
        asset.parent.mkdir(parents=True)
        asset.write_bytes(b'repaired')
        url=next(u for u in external.LOCAL_ASSETS if '48f7f7' in u)
        (self.root/'articles.json').write_text(json.dumps([{'id':'repaired','image':url}]))
        with patch.object(external,'REPO_ROOT',self.root):
            report=external.collect(self.root,lambda url: (_ for _ in ()).throw(AssertionError('network called')))
        self.assertTrue(report['complete_for_scope'])
        self.assertEqual(report['records'][0]['capture_source'],'repository_display_copy')
    def test_disallowed_or_invalid_embedded_image(self):
        for value in ['data:text/html;base64,YQ==','data:image/png;base64,@@@@']:
            with self.assertRaises(ValueError): external.local_media(value)

    def test_roundtrip_and_repackage(self):
        self.make()
        self.assertEqual(check.verify(self.zip), len(check.REQUIRED))
        self.make()
        self.assertEqual(check.verify(self.zip), len(check.REQUIRED))
    def test_corruption_rejected(self):
        self.make()
        self.rewrite(lambda n,b: (n, b'evil' if n == 'database.dump' else b))
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_missing_media_rejected(self):
        (self.root/'objects.json').write_text(json.dumps([{'bucket_id':'newsroom-media','name':'missing.jpg','metadata':{'size':4}}]))
        with self.assertRaises(ValueError): self.make()
    def test_media_roundtrip(self):
        image = self.root/'storage'/'newsroom-media'/'photo.jpg'
        image.parent.mkdir(parents=True)
        image.write_bytes(b'photo')
        (self.root/'objects.json').write_text(json.dumps([{'bucket_id':'newsroom-media','name':'photo.jpg','metadata':{'size':5}}]))
        self.make()
        self.assertEqual(check.verify(self.zip),len(check.REQUIRED)+1)
    def test_unsafe_path_rejected(self):
        self.make()
        self.rewrite(lambda n,b: ('../database.dump' if n=='database.dump' else n,b))
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_unlisted_entry_rejected(self):
        self.make()
        with zipfile.ZipFile(self.zip,'a') as z: z.writestr('unexpected',b'bad')
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_symlink_rejected(self):
        (self.root/'unsafe').symlink_to(self.root/'database.dump')
        with self.assertRaises(ValueError): self.make()
    def test_output_inside_payload_rejected(self):
        with self.assertRaises(ValueError): pack.package(self.root,self.root/'backup.zip')
    def test_external_images_archive_roundtrip_and_preservation(self):
        (self.root/'articles.json').write_text(json.dumps([{'id':'example','image':'https://images.pexels.com/a'}]))
        report=external.collect(self.root, lambda url: (b'image-bytes','image/jpeg'))
        self.assertTrue(report['complete_for_scope'])
        self.make()
        self.assertEqual(check.verify(self.zip),len(check.REQUIRED)+2)
        records=list(preserve.records(self.root))
        self.assertTrue(any(k=='external-media-metadata' for k,v in records))
        image=self.root/report['records'][0]['path']
        image.write_bytes(b'changed')
        with self.assertRaises(ValueError): list(preserve.records(self.root))
    def test_external_failure_is_not_silently_complete(self):
        (self.root/'articles.json').write_text(json.dumps([{'id':'example','image':'https://images.pexels.com/a'}]))
        def fail(url): raise TimeoutError()
        report=external.collect(self.root,fail)
        self.assertFalse(report['complete_for_scope'])
        self.assertFalse(report['records'][0]['captured'])
    def test_external_origins_and_redirects_are_restricted(self):
        for url in ['http://images.pexels.com/a','https://127.0.0.1/a','https://images.pexels.com@localhost/a', 'https://evil.p.clickup-attachments.com/a', 'https://t1100310000009723.p.clickup-attachments.com.evil.test/a']:
            with self.assertRaises(ValueError): external.download(url)
        self.assertIsNone(external.NoRedirect().redirect_request(None,None,302,'',{},'https://localhost'))
    def test_provider_retry_after_seconds_and_date(self):
        self.assertEqual(external.retry_delay({'Retry-After':'12'}),12)
        now=datetime(2026,10,5,15,0,0,tzinfo=timezone.utc)
        self.assertEqual(external.retry_delay({'Retry-After':'Mon, 05 Oct 2026 15:00:20 GMT'},now),20)
        self.assertIsNone(external.retry_delay({'Retry-After':'90'}))
        self.assertIsNone(external.retry_delay({'Retry-After':'invalid'}))
    def test_rate_limit_retries_once_after_provider_delay(self):
        error=HTTPError('https://upload.wikimedia.org/a',429,'Limited',{'Retry-After':'12'},None)
        with patch.object(external,'download_once',side_effect=[error,(b'image','image/jpeg')]) as fetch, patch.object(external.time,'sleep') as sleep:
            self.assertEqual(external.download('https://upload.wikimedia.org/a'),(b'image','image/jpeg'))
            sleep.assert_called_once_with(12)
            self.assertEqual(fetch.call_count,2)
    def test_long_cooldown_is_not_shortened(self):
        error=HTTPError('https://upload.wikimedia.org/a',429,'Limited',{'Retry-After':'90'},None)
        with patch.object(external,'download_once',side_effect=error) as fetch, patch.object(external.time,'sleep') as sleep:
            with self.assertRaises(HTTPError): external.download('https://upload.wikimedia.org/a')
            sleep.assert_not_called()
            self.assertEqual(fetch.call_count,1)
    def test_second_rate_limit_stops(self):
        error=HTTPError('https://upload.wikimedia.org/a',429,'Limited',{'Retry-After':'1'},None)
        with patch.object(external,'download_once',side_effect=error) as fetch, patch.object(external.time,'sleep') as sleep:
            with self.assertRaises(HTTPError): external.download('https://upload.wikimedia.org/a')
            self.assertEqual(fetch.call_count,2)
            sleep.assert_called_once_with(1)
    def test_duplicate_zip_entry_rejected(self):
        self.make()
        with zipfile.ZipFile(self.zip,'a') as z: z.writestr('database.dump',b'test')
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_duplicate_manifest_key_rejected(self):
        self.make()
        self.rewrite(lambda n,b:(n,b'{"database.dump":{},"database.dump":{}}' if n=='manifest.json' else b))
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_manifest_size_tampering_rejected(self):
        self.make()
        def change(n,b):
            if n=='manifest.json':
                m=json.loads(b);m['database.dump']['bytes']+=1;b=json.dumps(m).encode()
            return n,b
        self.rewrite(change)
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_required_dump_missing_rejected(self):
        self.make()
        with zipfile.ZipFile(self.zip) as z: rows=[(n,z.read(n)) for n in z.namelist() if n!='database.dump']
        with zipfile.ZipFile(self.zip,'w') as z:
            for n,b in rows:z.writestr(n,b)
        with self.assertRaises(ValueError): check.verify(self.zip)
    def test_storage_size_mismatch_rejected(self):
        image=self.root/'storage'/'newsroom-media'/'photo.jpg';image.parent.mkdir(parents=True);image.write_bytes(b'photo')
        (self.root/'objects.json').write_text(json.dumps([{'bucket_id':'newsroom-media','name':'photo.jpg','metadata':{'size':9}}]))
        with self.assertRaises(ValueError): self.make()
    def test_external_preservation_escape_rejected(self):
        (self.root/'external-media.json').write_text(json.dumps({'records':[{'captured':True,'path':'database.dump','sha256':preserve.sha256(self.root/'database.dump')}]}))
        with self.assertRaises(ValueError): list(preserve.external_records(self.root))
    def test_unrelated_http_error_not_retried(self):
        error=HTTPError('https://upload.wikimedia.org/a',403,'Forbidden',{},None)
        with patch.object(external,'download_once',side_effect=error) as fetch,patch.object(external.time,'sleep') as sleep:
            with self.assertRaises(HTTPError):external.download('https://upload.wikimedia.org/a')
            self.assertEqual(fetch.call_count,1);sleep.assert_not_called()
    def test_gallery_credit_and_duplicate_references(self):
        refs=external.references([{'id':'a','image':'https://images.pexels.com/a','cover_image_url':'https://images.pexels.com/a','cover_image_credit':'cover','gallery':[{'url':'https://images.pexels.com/b','credit':'gallery'}]}])
        self.assertEqual(len(refs['https://images.pexels.com/a']),1)
        self.assertEqual(refs['https://images.pexels.com/b'][0]['source_metadata']['credit'],'gallery')

if __name__=='__main__':
    unittest.main()
