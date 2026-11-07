import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import download


class DownloadRefreshTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'download'
        self.patch = patch.object(download, 'DOWNLOAD_DIR', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.sections = [{'name': 'Week 1', 'modules': [
            {'id': 1, 'type': 'resource'}, {'id': 2, 'type': 'resource'}]}]

    def response(self, content=b'original', filename='notes.txt'):
        return SimpleNamespace(headers={'Content-Disposition': f'attachment; filename="{filename}"'},
                               url='https://elearning.umn.ac.id/file', content=content)

    def sync(self, client, **kwargs):
        return download.download_course(client, 10, shortname='Subject',
                                        sections=self.sections, **kwargs)

    def versions(self):
        return [p for p in self.root.rglob('*') if '.versions' in p.parts and p.is_file()]

    def test_repeat_checks_remote_without_rewriting_or_duplicating(self):
        client = Mock()
        client.get.return_value = self.response()
        first = self.sync(client)
        paths = [item['saved'][0][0] for item in first]
        timestamps = [p.stat().st_mtime_ns for p in paths]
        second = self.sync(client, connection=Mock())
        self.assertEqual(client.get.call_count, 4)
        self.assertTrue(all(item['skipped'] for item in second))
        self.assertTrue(all(item['changed'] == [] for item in second))
        self.assertEqual([item['saved'][0][0] for item in second], paths)
        self.assertEqual([p.stat().st_mtime_ns for p in paths], timestamps)
        self.assertEqual(len(list(self.root.rglob('notes.txt'))), 2)
        self.assertEqual(self.versions(), [])

    def test_changed_content_archives_every_distinct_previous_version(self):
        client = Mock()
        client.get.return_value = self.response()
        path = self.sync(client, limit=1)[0]['saved'][0][0]
        for content in (b'new', b'newer', b'original'):
            client.get.return_value = self.response(content)
            result = self.sync(client, force=True, limit=1)[0]
            self.assertEqual(result['changed'], [(path, len(content))])
            self.assertFalse(result['skipped'])
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual({p.read_bytes() for p in self.versions()}, {b'original', b'new', b'newer'})
        self.sync(client, force=True, limit=1)
        self.assertEqual(len(self.versions()), 3)

    def test_replacement_failure_keeps_original_and_reports_per_module(self):
        client = Mock()
        client.get.return_value = self.response()
        original = self.sync(client)
        failing_path = original[0]['saved'][0][0]
        client.get.return_value = self.response(b'changed')
        replace = download.os.replace

        def fail_current(source, target):
            if target == failing_path:
                raise OSError('replacement denied')
            return replace(source, target)

        with patch.object(download.os, 'replace', side_effect=fail_current):
            result = self.sync(client)
        self.assertIn('replacement denied', str(result[0]['error']))
        self.assertIsNone(result[1]['error'])
        self.assertEqual(failing_path.read_bytes(), b'original')
        self.assertIn(b'original', [p.read_bytes() for p in self.versions()])
        self.assertFalse(list(self.root.rglob('.download-*')))

    def test_archive_failure_keeps_current_bytes(self):
        client = Mock()
        client.get.return_value = self.response()
        path = self.sync(client, limit=1)[0]['saved'][0][0]
        client.get.return_value = self.response(b'changed')
        with patch.object(download.os, 'replace', side_effect=OSError('archive denied')):
            result = self.sync(client, limit=1)[0]
        self.assertIn('archive denied', str(result['error']))
        self.assertEqual(path.read_bytes(), b'original')
        self.assertFalse(list(self.root.rglob('.download-*')))

    def test_staging_failure_keeps_current_bytes_and_cleans_temp_files(self):
        client = Mock()
        client.get.return_value = self.response()
        path = self.sync(client, limit=1)[0]['saved'][0][0]
        client.get.return_value = self.response(b'changed')
        with patch.object(download.os, 'fsync', side_effect=OSError('disk full')):
            result = self.sync(client, limit=1)[0]
        self.assertIn('disk full', str(result['error']))
        self.assertEqual(path.read_bytes(), b'original')
        self.assertFalse(list(self.root.rglob('.download-*')))

    def test_folder_same_name_sources_and_partial_failure_remain_visible(self):
        links = ['https://elearning.umn.ac.id/pluginfile.php/a/notes.txt',
                 'https://elearning.umn.ac.id/pluginfile.php/b/notes.txt',
                 'https://elearning.umn.ac.id/pluginfile.php/c/notes.txt']
        self.sections[0]['modules'] = [{'id': 1, 'type': 'folder'}, {'id': 2, 'type': 'resource'}]
        client = Mock()
        client.get.side_effect = [SimpleNamespace(text=' '.join(links)), self.response(b'a'),
                                  OSError('unavailable'), self.response(b'c'), self.response(b'other')]
        result = self.sync(client)
        self.assertIn('unavailable', str(result[0]['error']))
        saved = result[0]['saved']
        self.assertEqual([path.read_bytes() for path, _ in saved], [b'a', b'c'])
        self.assertNotEqual(saved[0][0], saved[1][0])
        self.assertEqual(result[0]['changed'], saved)
        self.assertIsNone(result[1]['error'])
        self.assertEqual(client.get.call_count, 5)

    def test_folder_refresh_changes_only_updated_source(self):
        links = ['https://elearning.umn.ac.id/pluginfile.php/a/notes.txt',
                 'https://elearning.umn.ac.id/pluginfile.php/b/notes.txt']
        self.sections[0]['modules'] = [{'id': 1, 'type': 'folder'}]
        client = Mock()
        client.get.side_effect = [SimpleNamespace(text=' '.join(links)), self.response(b'a'),
                                  self.response(b'b'), SimpleNamespace(text=' '.join(links)),
                                  self.response(b'a'), self.response(b'new-b')]
        before = self.sync(client)[0]['saved']
        after = self.sync(client)[0]
        self.assertEqual([path for path, _ in before], [path for path, _ in after['saved']])
        self.assertEqual(after['changed'], [after['saved'][1]])
        self.assertEqual([p.read_bytes() for p in self.versions()], [b'b'])

    def test_existing_archive_mismatch_never_overwrites_current_or_archive(self):
        client = Mock()
        client.get.return_value = self.response()
        path = self.sync(client, limit=1)[0]['saved'][0][0]
        client.get.return_value = self.response(b'new')
        self.sync(client, limit=1)
        archive = self.versions()[0]
        archive.write_bytes(b'corrupt archive')
        client.get.return_value = self.response()
        self.sync(client, limit=1)
        client.get.return_value = self.response(b'new')
        result = self.sync(client, limit=1)[0]
        self.assertIn('arsip versi tidak cocok', str(result['error']))
        self.assertEqual(path.read_bytes(), b'original')
        self.assertEqual(archive.read_bytes(), b'corrupt archive')

    def test_remote_failure_does_not_trust_existing_cached_file(self):
        client = Mock()
        client.get.return_value = self.response()
        path = self.sync(client, limit=1)[0]['saved'][0][0]
        client.get.side_effect = OSError('offline')
        result = self.sync(client, connection=Mock(), limit=1)[0]
        self.assertIn('offline', str(result['error']))
        self.assertFalse(result['skipped'])
        self.assertEqual(path.read_bytes(), b'original')

    def test_limit_counts_previously_cached_modules(self):
        client = Mock()
        client.get.return_value = self.response()
        self.sync(client, limit=1)
        result = self.sync(client, limit=1)
        self.assertEqual([item['module']['id'] for item in result], [1])
        self.assertTrue(result[0]['skipped'])
        self.assertEqual(client.get.call_count, 2)

    def test_renamed_resource_keeps_original_copy(self):
        client = Mock()
        client.get.side_effect = [self.response(), self.response(b'new', 'renamed.txt')]
        old_path = download.download_module(client, 1)[0][0]
        new_path = download.download_module(client, 1)[0][0]
        self.assertEqual(old_path.read_bytes(), b'original')
        self.assertEqual(new_path.read_bytes(), b'new')

    def test_folder_html_response_does_not_replace_material(self):
        link = 'https://elearning.umn.ac.id/pluginfile.php/a/notes.txt'
        client = Mock()
        client.get.side_effect = [SimpleNamespace(text=link),
                                  SimpleNamespace(headers={'Content-Type': 'text/html'})]
        with self.assertRaisesRegex(download.DownloadError, 'HTML'):
            download.download_module(client, 1, 'folder')
        self.assertFalse(self.root.exists())

    def test_path_escape_is_rejected_before_network(self):
        client = Mock()
        with self.assertRaises(ValueError):
            download.download_module(client, 1, subdir='../outside')
        client.get.assert_not_called()


if __name__ == '__main__':
    unittest.main()
