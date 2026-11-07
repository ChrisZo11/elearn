import unittest
import tempfile
import json
from contextlib import ExitStack, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
import db
import download
import login
import activity
import mcp_server as mcp


class RegressionTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(download, 'DOWNLOAD_DIR', self.root / 'download'))
        self.stack.enter_context(patch.object(login, 'SESSION_FILE', self.root / 'session.json'))
        self.database = self.root / 'test.db'
        connect = db.connect
        self.stack.enter_context(patch.object(mcp.db, 'connect', side_effect=lambda: connect(self.database)))
        self.stack.enter_context(patch.object(mcp, 'client', return_value=Mock()))
        self.sections = [{'number': 0, 'name': 'Week 1', 'modules': [
            {'id': n, 'type': 'resource', 'name': 'Material', 'url': f'https://example.invalid/{n}'}
            for n in (1, 2, 3)]}]

    def response(self, content=b'text', filename='material.txt'):
        return SimpleNamespace(headers={'Content-Disposition': f'attachment; filename="{filename}"'},
                               url='https://elearning.umn.ac.id/file', content=content)

    def test_legacy_cookie_stays_on_https_lms(self):
        login.SESSION_FILE.write_text(json.dumps({'cookies': {'MoodleSession': 'fake'}}))
        session = login.load_session()
        for url, expected in [('https://elearning.umn.ac.id/my/', True),
                              ('https://unrelated.invalid/', False),
                              ('http://elearning.umn.ac.id/my/', False)]:
            prepared = session.prepare_request(requests.Request('GET', url))
            self.assertEqual('Cookie' in prepared.headers, expected)

    def test_cookie_roundtrip_preserves_attributes_and_duplicate_names(self):
        session = requests.Session()
        for path in ('/', '/restricted'):
            session.cookies.set('MoodleSession', 'fake', domain='elearning.umn.ac.id',
                                path=path, secure=True, expires=2000000000, rest={'HttpOnly': None})
        login.save_session(session)
        restored = login.load_session()
        self.assertEqual([vars(c) for c in session.cookies], [vars(c) for c in restored.cookies])
        self.assertNotIn('Cookie', restored.prepare_request(requests.Request('GET', 'https://other.invalid')).headers)

    def test_same_filename_different_modules(self):
        client = Mock()
        client.get.side_effect = [self.response(b'first'), self.response(b'second')]
        a = download.download_module(client, 1)[0][0]
        b = download.download_module(client, 2)[0][0]
        self.assertNotEqual(a, b)
        self.assertEqual(a.read_bytes(), b'first')
        self.assertEqual(b.read_bytes(), b'second')

    def test_folder_same_filename_keeps_both_files(self):
        client = Mock()
        client.get.side_effect = [SimpleNamespace(text=' '.join([
            'https://elearning.umn.ac.id/pluginfile.php/a/material.txt',
            'https://elearning.umn.ac.id/pluginfile.php/b/material.txt'])),
            self.response(b'first'), self.response(b'second')]
        files = download.download_module(client, 1, 'folder')
        self.assertNotEqual(files[0][0], files[1][0])
        self.assertEqual([p.read_bytes() for p, _ in files], [b'first', b'second'])

    def test_download_rejects_escaping_subdir(self):
        with self.assertRaises(ValueError):
            download.download_module(Mock(), 1, subdir='../outside')

    def test_skipped_modules_do_not_consume_limit(self):
        with closing(db.connect()) as connection:
            path = self.root / 'existing.txt'
            path.write_text('existing')
            db.record_file(connection, 1, 10, path.name, path, 8)
            with patch.object(download, 'download_module', return_value=[]) as get:
                result = download.download_course(Mock(), 10, limit=1, connection=connection,
                                                  sections=self.sections)
            self.assertEqual([x['module']['id'] for x in result], [1, 2])
            self.assertTrue(result[0]['skipped'])
            self.assertEqual(get.call_args.args[1], 2)

    def test_search_quotes_and_invalid_limit(self):
        with closing(db.connect()) as connection:
            db.index_doc(connection, 10, 1, 'material.txt', 'literature review')
            self.assertEqual(len(db.search(connection, 'review')), 1)
            for query in ('"', '', 'review AND', '"review'):
                self.assertIsInstance(db.search(connection, query), list)
            with self.assertRaises(ValueError):
                db.search(connection, 'review', -1)

    def test_mcp_metadata_and_paged_read_without_network(self):
        path = self.root / 'long.txt'
        content = 'abcdef' * 10
        path.write_text(content)
        with patch.object(mcp, 'get_contents', return_value=self.sections), \
             patch.object(mcp, 'download_module', return_value=[(path, len(content))]), \
             patch.object(mcp, 'MAX_CHARS', 10):
            mcp.list_materials(10)
            result = mcp.fetch_material(1)['files'][0]
            self.assertEqual(result['status'], 'indexed')
            self.assertEqual(result['next_offset'], 10)
            parts = [result['markdown']]
            offset = result['next_offset']
            with patch.object(mcp, 'client', side_effect=AssertionError('network forbidden')):
                while offset is not None:
                    result = mcp.read_material(1, path.name, offset, 10)
                    parts.append(result['markdown'])
                    offset = result['next_offset']
            self.assertEqual(''.join(parts), content)
        with closing(db.connect()) as connection:
            self.assertEqual(connection.execute('SELECT course_id FROM docs').fetchone()[0], 10)
        self.assertIn('error', mcp.read_material(1, path.name, -1))
        self.assertIn('error', mcp.read_material(1, '../session.json'))

    def test_sync_retries_extraction_of_existing_download(self):
        path = self.root / 'material.txt'
        path.write_text('recovered content')
        result = [{'module': self.sections[0]['modules'][0], 'saved': [(path, path.stat().st_size)],
                   'skipped': False, 'error': None}]
        with patch.object(mcp, '_list_courses', return_value=[{'id': 10, 'shortname': 'test'}]), \
             patch.object(mcp, 'get_contents', return_value=self.sections), \
             patch.object(mcp, 'download_course', return_value=result), \
             patch.object(mcp, 'extract_markdown', side_effect=ValueError('broken document')):
            first = mcp.sync_course(10)
            self.assertEqual(first['indexed'], 0)
            self.assertIn('broken document', first['errors'][0]['error'])
        result[0].update(skipped=True, saved=[])
        with patch.object(mcp, '_list_courses', return_value=[]), \
             patch.object(mcp, 'get_contents', return_value=self.sections), \
             patch.object(mcp, 'download_course', return_value=result):
            second = mcp.sync_course(10)
            self.assertEqual(second['indexed'], 1)
            self.assertEqual(second['downloaded'], 0)
            self.assertEqual(second['errors'], [])

    def test_duplicate_refresh_keeps_searchable_copy(self):
        a = self.root / 'a.txt'
        b = self.root / 'b.txt'
        a.write_text('same content')
        b.write_text('same content')
        with closing(db.connect()) as connection:
            for module_id, path in [(1, a), (2, b), (1, a)]:
                mcp._index_file(connection, module_id, 10, path, path.stat().st_size)
            self.assertEqual(len(db.search(connection, 'same')), 1)

    def test_listing_repairs_existing_unknown_course(self):
        path = self.root / 'material.txt'
        path.write_text('content')
        with closing(db.connect()) as connection:
            mcp._index_file(connection, 1, 0, path, path.stat().st_size)
        with patch.object(mcp, 'get_contents', return_value=self.sections):
            mcp.list_materials(10)
        with closing(db.connect()) as connection:
            for table in ('files', 'docs'):
                self.assertEqual(connection.execute(f'SELECT course_id FROM {table}').fetchone()[0], 10)

    def test_extraction_distinguishes_unsupported_and_empty(self):
        path = self.root / 'material.txt'
        path.write_text('content')
        with closing(db.connect()) as connection:
            for output, status in [(None, 'unsupported'), ('  ', 'empty')]:
                with patch.object(mcp, 'extract_markdown', return_value=output):
                    result = mcp._index_file(connection, 1, 10, path, path.stat().st_size)
                self.assertEqual(result['status'], status)
                self.assertIsNone(connection.execute('SELECT text_path FROM files').fetchone()[0])

    def test_failed_refresh_removes_stale_search_and_read(self):
        path = self.root / 'a.txt'
        path.write_text('old content')
        with closing(db.connect()) as connection:
            mcp._index_file(connection, 1, 10, path, path.stat().st_size)
            with patch.object(mcp, 'extract_markdown', side_effect=ValueError('broken')):
                result = mcp._index_file(connection, 1, 10, path, path.stat().st_size)
            self.assertEqual(result['status'], 'error')
            self.assertEqual(db.search(connection, 'old'), [])
        self.assertIn('error', mcp.read_material(1, path.name))

    def test_pending_assignments_filters_submitted(self):
        client = Mock()
        sample_assignments = [
            {"id": 1, "name": "Tugas 1", "due": "Tomorrow", "status": "Submitted for grading"},
            {"id": 2, "name": "Tugas 2", "due": "Next Week", "status": "No submission"},
            {"id": 3, "name": "Tugas 3", "due": "In 3 Days", "status": "Diserahkan untuk dinilai"},
            {"id": 4, "name": "Tugas 4", "due": "Friday", "status": "Belum ada penyerahan"},
        ]
        with patch.object(activity, 'get_assignments', return_value=sample_assignments):
            pending = activity.get_pending_assignments(client, course_id=101)
            self.assertEqual(len(pending), 2)
            self.assertEqual([item["name"] for item in pending], ["Tugas 2", "Tugas 4"])

    def test_pending_assignments_all_courses(self):
        client = Mock()
        sample_courses = [
            {"id": 10, "shortname": "MAT101", "name": "Matematika"},
            {"id": 20, "shortname": "PROG102", "name": "Pemrograman"},
        ]
        def fake_get_assignments(c, course_id):
            if course_id == 10:
                return [{"id": 1, "name": "PR 1", "due": "Mon", "status": "No submission"}]
            return [{"id": 2, "name": "Lab 1", "due": "Tue", "status": "Submitted for grading"}]

        with patch("courses.list_courses", return_value=sample_courses), \
             patch.object(activity, "get_assignments", side_effect=fake_get_assignments):
            pending = activity.get_pending_assignments(client, course_id=None)
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["name"], "PR 1")
            self.assertEqual(pending[0]["course_shortname"], "MAT101")
            self.assertEqual(pending[0]["course_id"], 10)

    def test_mcp_get_pending_assignments(self):
        sample = [{"id": 1, "name": "Tugas Pending", "due": "Soon", "status": "No submission"}]
        with patch.object(mcp, "_get_pending_assignments", return_value=sample):
            res = mcp.get_pending_assignments(101)
            self.assertEqual(res, sample)





if __name__ == '__main__':
    unittest.main()
