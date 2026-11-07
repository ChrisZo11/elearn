"""Exercise the MCP workflows with real parsing/storage and a simulated LMS."""

import asyncio
import json
import tempfile
import io
import unittest
from contextlib import ExitStack, redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import activity
import cli
import courses
import db
import download
import mcp_server as mcp


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(download, "DOWNLOAD_DIR", self.root / "download"))
        connect = db.connect
        self.stack.enter_context(patch.object(db, "connect", side_effect=lambda: connect(self.root / "test.db")))
        self.client = Mock()
        self.stack.enter_context(patch.object(mcp, "client", return_value=self.client))
        self.course = {"id": 10, "name": "Study", "shortname": "STUDY"}
        self.sections = [{"number": 0, "name": "Week 1", "modules": [
            {"id": n, "type": "resource", "name": "Same name", "url": f"/mod/resource/view.php?id={n}"}
            for n in range(1, 24)
        ]}]

    def response(self, content):
        return SimpleNamespace(content=content, headers={"Content-Disposition": 'attachment; filename="notes.txt"'},
                               url="https://elearning.umn.ac.id/pluginfile.php/notes.txt")

    def test_full_sync_repeat_refresh_and_fetch_share_storage(self):
        contents = {n: f"material {n}".encode() for n in range(1, 24)}
        self.client.get.side_effect = lambda url: self.response(contents[int(url.split("id=")[1])])
        with patch.object(mcp, "_list_courses", return_value=[self.course]), \
             patch.object(mcp, "get_contents", return_value=self.sections):
            first = mcp.sync_course(10)
            self.assertTrue(first["complete"], first)
            self.assertEqual((first["downloaded"], first["indexed"]), (23, 23))
            second = mcp.sync_course(10)
            self.assertTrue(second["complete"], second)
            self.assertEqual((second["downloaded"], second["unchanged"], second["indexed"]), (0, 23, 0))
            contents[1] = b"updated study notes"
            third = mcp.sync_course(10)
            self.assertEqual((third["downloaded"], third["indexed"]), (1, 1))
            limited = mcp.sync_course(10, limit=1)
            self.assertFalse(limited["complete"])
            self.assertTrue(limited["limited"])
        current = self.root / "download" / "STUDY" / "Week 1" / "1" / "notes.txt"
        self.assertEqual(current.read_bytes(), contents[1])
        history = [p for p in current.parent.glob(".versions/**/*") if p.is_file()]
        self.assertEqual([p.read_bytes() for p in history], [b"material 1"])
        fetched = mcp.fetch_material(1)
        self.assertTrue(fetched["complete"], fetched)
        self.assertEqual(Path(fetched["files"][0]["path"]), current)
        self.assertEqual(len(list((self.root / "download").rglob("notes.txt"))), 23)
        self.assertEqual(mcp.read_material(1, "notes.txt")["markdown"], "updated study notes")
        self.assertTrue(mcp.search_materials("updated"))

    def test_partial_folder_keeps_and_indexes_successes(self):
        modules = self.sections[0]["modules"][:2]
        modules[0]["type"] = "folder"
        urls = [f"https://elearning.umn.ac.id/pluginfile.php/{name}/notes.txt" for name in ("a", "b")]

        def get(url):
            if url == "/mod/folder/view.php?id=1":
                return SimpleNamespace(text=" ".join(urls))
            if url == urls[1]:
                raise OSError("simulated failed attachment")
            return self.response(b"successful material")

        self.client.get.side_effect = get
        with patch.object(mcp, "_list_courses", return_value=[self.course]), \
             patch.object(mcp, "get_contents", return_value=[{**self.sections[0], "modules": modules}]):
            result = mcp.sync_course(10)
        self.assertFalse(result["complete"])
        self.assertEqual((result["failed"], result["downloaded"], result["indexed"]), (1, 2, 2))
        self.assertIn("simulated failed", result["errors"][0]["error"])
        self.assertTrue(mcp.search_materials("successful"))

    def test_fetch_after_listing_and_sync_use_one_subject_directory(self):
        self.client.ajax.return_value = {"courses": [{"id": 10, "fullname": "Study", "shortname": "STUDY"}]}
        self.client.get.return_value = self.response(b"same material")
        sections = [{**self.sections[0], "modules": self.sections[0]["modules"][:1]}]
        with patch.object(mcp, "get_contents", return_value=sections):
            mcp.list_materials(10)
            fetched = mcp.fetch_material(1)
            self.assertTrue(fetched["complete"], fetched)
            synced = mcp.sync_course(10)
        self.assertTrue(synced["complete"], synced)
        self.assertEqual(synced["downloaded"], 0)
        paths = list((self.root / "download").rglob("notes.txt"))
        self.assertEqual(paths, [self.root / "download" / "STUDY" / "Week 1" / "1" / "notes.txt"])

    def test_sync_discovery_failure_does_not_fallback_to_another_subject_path(self):
        self.client.ajax.side_effect = OSError("authoritative discovery unavailable")
        result = mcp.sync_course(10)
        self.assertIn("error", result)
        self.client.get.assert_not_called()
        self.assertFalse((self.root / "download").exists())

    def test_fetch_resolves_empty_subject_from_cached_fallback(self):
        self.client.ajax.return_value = {"courses": [{"id": 10, "fullname": "Study", "shortname": "STUDY"}]}
        self.client.get.return_value = self.response(b"same material")
        with patch.object(mcp, "_list_courses", return_value=[{**self.course, "shortname": ""}]):
            mcp.list_courses()
        with patch.object(mcp, "get_contents", return_value=self.sections):
            mcp.list_materials(10)
        result = mcp.fetch_material(1)
        self.assertTrue(result["complete"], result)
        self.assertEqual(Path(result["files"][0]["path"]),
                         self.root / "download" / "STUDY" / "Week 1" / "1" / "notes.txt")

    def test_cli_total_failure_is_not_counted_as_downloaded(self):
        failure = [{"module": self.sections[0]["modules"][0], "saved": [], "changed": [],
                    "skipped": False, "error": OSError("offline")}]
        output = io.StringIO()
        with patch.object(cli, "list_courses", return_value=[self.course]), \
             patch.object(cli, "get_contents", return_value=self.sections), \
             patch.object(cli, "download_course", return_value=failure), redirect_stdout(output):
            cli.cmd_sync(self.client, SimpleNamespace(course_id=10, limit=None, force=False))
        self.assertIn("download: 0, skip: 0, gagal: 1", output.getvalue())

    def test_assignment_mcp_checks_real_parser_and_fresh_course_discovery(self):
        self.client.ajax.return_value = {"courses": [{"id": 10, "fullname": "Study", "shortname": "STUDY"}]}
        now = datetime.now(activity.JAKARTA)
        page = f'''<table><thead><tr><th>Name</th><th>Due date</th><th>Submission</th></tr></thead>
        <tbody><tr><td><a href="/mod/assign/view.php?id=8">Weekly task</a></td>
        <td><time datetime="{now.isoformat()}">Today</time></td><td>Submitted for grading</td></tr></tbody></table>'''
        self.client.get.return_value = SimpleNamespace(text=page, url="https://elearning.umn.ac.id/mod/assign/index.php?id=10")
        for _ in range(2):
            result = mcp.get_assignments()
            self.assertTrue(result["complete"], result)
            self.assertEqual(result["overview"][0]["course_name"], "Study")
            self.assertTrue(result["overview"][0]["submitted"])
            self.assertEqual(result["unsubmitted"], {"this_week": [], "overdue": []})
        self.assertEqual(self.client.ajax.call_count, 2)
        self.assertEqual(self.client.get.call_count, 2)
        self.assertIsInstance(mcp.get_assignments(10), list)
        self.client.ajax.return_value = {"courses": {}}
        incomplete = mcp.get_assignments()
        self.assertFalse(incomplete["complete"])
        self.assertTrue(incomplete["errors"])
        self.client.get.return_value = SimpleNamespace(text="<html>Login or broken page</html>")
        self.assertIn("error", mcp.get_assignments(10))

    def test_unrecognised_course_structure_is_not_an_empty_success(self):
        self.client.get.return_value = SimpleNamespace(text="<html>Unexpected Moodle layout</html>")
        with self.assertRaises(ValueError):
            courses.get_contents(self.client, 10)

    def test_registered_mcp_calls_accept_optional_assignment_and_sync_arguments(self):
        self.client.ajax.return_value = {"courses": [{"id": 10, "fullname": "Study", "shortname": "STUDY"}]}
        self.client.get.return_value = SimpleNamespace(text='<div class="notification">There are no assignments</div>')
        result = asyncio.run(mcp.server.call_tool("get_assignments", {"course_id": None}))
        self.assertFalse(result.is_error)
        self.assertTrue(json.loads(result.content[0].text)["complete"])
        self.client.get.return_value = self.response(b"material")
        with patch.object(mcp, "get_contents", return_value=self.sections):
            result = asyncio.run(mcp.server.call_tool("sync_course", {"course_id": 10, "limit": 1}))
        self.assertFalse(result.is_error)
        summary = json.loads(result.content[0].text)
        self.assertEqual(summary["checked"], 1)
        self.assertFalse(summary["complete"])


if __name__ == "__main__":
    unittest.main()
