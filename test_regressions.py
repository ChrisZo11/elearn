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
import cli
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

    def _make_assignment_html(self, rows, include_grade=False):
        grade_th = "<th>Grade</th>" if include_grade else ""
        tr_rows = []
        for r in rows:
            name, due, status = r[0], r[1], r[2]
            grade_td = f"<td>{r[3]}</td>" if include_grade and len(r) > 3 else ""
            mod_id = r[4] if len(r) > 4 else 99
            tr_rows.append(
                f'<tr><td>Week 1</td><td><a href="/mod/assign/view.php?id={mod_id}">{name}</a></td>'
                f'<td>{due}</td><td>{status}</td>{grade_td}</tr>'
            )
        return (
            f'<html><body><table><thead><tr><th>Week</th><th>Assignment name</th><th>Due date</th><th>Submission status</th>{grade_th}</tr></thead>'
            f'<tbody>{"".join(tr_rows)}</tbody></table></body></html>'
        )

    def test_pending_assignments_classification_and_html_pipeline(self):
        client = Mock()
        rows = [
            ("Tugas 1", "Tomorrow", "Submitted for grading", "100", 1),
            ("Tugas 2", "Next Week", "Draft (not submitted)", "-", 2),
            ("Tugas 3", "In 3 Days", "No submission", "-", 3),
            ("Tugas 4", "Friday", "Belum dikumpulkan", "-", 4),
            ("Tugas 5", "Yesterday", "Diserahkan untuk dinilai", "85", 5),
            ("Tugas 6", "Saturday", "Reopened", "-", 6),
        ]
        client.get.return_value = SimpleNamespace(text=self._make_assignment_html(rows, include_grade=True))

        assignments = activity.get_assignments(client, course_id=101)
        self.assertEqual(len(assignments), 6)
        self.assertEqual(assignments[0]["grade"], "100")
        self.assertEqual(assignments[0]["status"], "Submitted for grading")

        res = activity.get_pending_assignments(client, course_id=101)
        self.assertEqual(res["scanned_courses"], 1)
        self.assertEqual(res["errors"], [])
        pending_names = [item["name"] for item in res["assignments"]]
        self.assertEqual(pending_names, ["Tugas 2", "Tugas 3", "Tugas 4", "Tugas 6"])

    def test_pending_assignments_all_courses_with_draft(self):
        client = Mock()
        courses_list = [
            {"id": 10, "shortname": "CS1", "name": "Algoritma"},
            {"id": 20, "shortname": "CS2", "name": "Basis Data"},
        ]
        html_cs1 = self._make_assignment_html([("Tugas Draft", "Sunday", "Draft (not submitted)", "-", 11)])
        html_cs2 = self._make_assignment_html([("Tugas Selesai", "Monday", "Submitted for grading", "90", 22)], include_grade=True)
        client.get.side_effect = [SimpleNamespace(text=html_cs1), SimpleNamespace(text=html_cs2)]

        with patch("courses.list_courses", return_value=courses_list):
            res = activity.get_pending_assignments(client, course_id=None)
            self.assertEqual(res["scanned_courses"], 2)
            self.assertEqual(res["errors"], [])
            self.assertEqual(len(res["assignments"]), 1)
            self.assertEqual(res["assignments"][0]["name"], "Tugas Draft")
            self.assertEqual(res["assignments"][0]["course_id"], 10)
            self.assertEqual(res["assignments"][0]["course_shortname"], "CS1")

    def test_get_assignments_html_without_table_valid_vs_invalid(self):
        client = Mock()
        # Valid empty dengan teks Moodle standar
        client.get.return_value = SimpleNamespace(text="<html><body><div class='box generalbox'>There are no assignments</div></body></html>")
        self.assertEqual(activity.get_assignments(client, 10), [])

        # Valid empty dengan alert Indonesian
        client.get.return_value = SimpleNamespace(text="<html><body><div class='alert alert-info'>Tidak ada tugas</div></body></html>")
        self.assertEqual(activity.get_assignments(client, 10), [])

        # Invalid HTML tanpa tabel dan tanpa notifikasi kosong yang valid
        client.get.return_value = SimpleNamespace(text="<html><body><h1>Error 500</h1></body></html>")
        with self.assertRaises(ValueError):
            activity.get_assignments(client, 10)

    def test_pending_assignments_incomplete_scan_and_error_handling(self):
        client = Mock()
        courses_list = [
            {"id": 10, "shortname": "CS1", "name": "Algoritma"},
            {"id": 20, "shortname": "CS2", "name": "Basis Data"},
        ]
        html_valid = self._make_assignment_html([("Tugas 1", "Mon", "No submission", "-", 1)])
        html_corrupt = "<html><body>Error page tanpa tabel</body></html>"
        client.get.side_effect = [SimpleNamespace(text=html_valid), SimpleNamespace(text=html_corrupt)]

        with patch("courses.list_courses", return_value=courses_list):
            res = activity.get_pending_assignments(client, course_id=None)
            self.assertEqual(res["scanned_courses"], 2)
            self.assertEqual(len(res["errors"]), 1)
            self.assertEqual(res["errors"][0]["course_id"], 20)
            self.assertEqual(len(res["assignments"]), 1)
            self.assertEqual(res["assignments"][0]["name"], "Tugas 1")

        # Discovery kosong (0 course)
        with patch("courses.list_courses", return_value=[]):
            res = activity.get_pending_assignments(client, course_id=None)
            self.assertEqual(res["scanned_courses"], 0)
            self.assertEqual(res["assignments"], [])
            self.assertEqual(res["errors"], [])

    def test_cli_cmd_todo_output_and_error_reporting(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr

        # 1. Output dengan tugas pending
        out = io.StringIO()
        args = SimpleNamespace(course_id=None)
        fake_result = {
            "assignments": [{"name": "Tugas 1", "due": "Besok", "status": "Draft (not submitted)", "course_shortname": "CS1", "course_id": 10}],
            "scanned_courses": 1,
            "errors": [],
        }
        with patch("cli.get_pending_assignments", return_value=fake_result), redirect_stdout(out):
            cli.cmd_todo(Mock(), args)
        self.assertIn("Tugas 1", out.getvalue())
        self.assertIn("Draft (not submitted)", out.getvalue())

        # 2. Output 0 tugas selesai tanpa error
        out = io.StringIO()
        fake_result = {"assignments": [], "scanned_courses": 3, "errors": []}
        with patch("cli.get_pending_assignments", return_value=fake_result), redirect_stdout(out):
            cli.cmd_todo(Mock(), args)
        self.assertIn("Semua tugas dari 3 mata kuliah sudah dikumpulkan!", out.getvalue())

        # 3. Output 0 course terdeteksi
        out = io.StringIO()
        fake_result = {"assignments": [], "scanned_courses": 0, "errors": []}
        with patch("cli.get_pending_assignments", return_value=fake_result), redirect_stdout(out):
            cli.cmd_todo(Mock(), args)
        self.assertIn("Tidak ada mata kuliah yang terdeteksi.", out.getvalue())
        self.assertNotIn("Semua tugas", out.getvalue())

        # 4. Output dengan error pemindaian
        out = io.StringIO()
        err_out = io.StringIO()
        fake_result = {
            "assignments": [],
            "scanned_courses": 2,
            "errors": [{"course_id": 99, "course_name": "Broken Course", "error": "Tabel tidak ditemukan"}],
        }
        with patch("cli.get_pending_assignments", return_value=fake_result), redirect_stdout(out), redirect_stderr(err_out):
            cli.cmd_todo(Mock(), args)
        self.assertIn("Peringatan: Gagal memindai", err_out.getvalue())
        self.assertIn("1 matkul gagal", out.getvalue())
        self.assertNotIn("Semua tugas", out.getvalue())

    def test_mcp_get_pending_assignments_forwarding(self):
        with patch.object(mcp, "_get_pending_assignments", return_value={"assignments": [], "scanned_courses": 0, "errors": []}) as mock_func:
            # Tanpa argumen (default None)
            res = mcp.get_pending_assignments()
            mock_func.assert_called_with(mcp.client(), None)
            self.assertEqual(res["assignments"], [])

            # Dengan course_id
            mcp.get_pending_assignments(101)
            mock_func.assert_called_with(mcp.client(), 101)






if __name__ == '__main__':
    unittest.main()
