import unittest
from datetime import datetime, timezone
from html import escape
from types import SimpleNamespace
from unittest.mock import Mock, patch

from activity import JAKARTA, get_assignments, get_assignment_overview


def assignment_page(rows, headers=("Name", "Due date", "Submission")):
    body = "".join(
        f'<tr><td><a href="/mod/assign/view.php?id={index}">{escape(name)}</a></td>'
        f'<td>{due}</td><td>{escape(status)}</td></tr>'
        for index, (name, due, status) in enumerate(rows, 1)
    )
    return SimpleNamespace(
        text='<table><thead><tr>' + ''.join(f'<th>{header}</th>' for header in headers)
        + '</tr></thead><tbody>' + body + '</tbody></table>',
        url='https://example.invalid/mod/assign/index.php?id=10',
    )


def machine_date(value):
    return f'<time datetime="{value}">{value}</time>'


class AssignmentTests(unittest.TestCase):
    def test_live_moodle_utc_offset_dates(self):
        client = Mock()
        client.get.return_value = assignment_page([
            ('Live format', 'Tuesday, 3 November 2026, 00:00 UTC+0700', 'No submission'),
            ('Other offset', 'Sunday, 8 November 2026, 18:00 UTC+0000', 'Submitted for grading'),
            ('Colon offset', 'Monday, 9 November 2026, 01:00 UTC+07:00', 'No submission'),
            ('Invalid offset', 'Monday, 9 November 2026, 01:00 UTC+2500', 'No submission'),
        ])
        self.assertEqual([item['due_at'] for item in get_assignments(client, 10)], [
            '2026-11-03T00:00:00+07:00', '2026-11-09T01:00:00+07:00',
            '2026-11-09T01:00:00+07:00', None,
        ])

    def test_legacy_fields_and_localised_dates(self):
        client = Mock()
        client.get.return_value = assignment_page([
            ('English', 'Tuesday, 10 November 2026, 11:59 PM', 'Submitted for grading'),
            ('Indonesia', 'Selasa, 10 November 2026, 23.59', 'Belum dikirim'),
            ('Midnight', '10 November 2026, 12:00 AM', 'Draft (not submitted)'),
        ])
        items = get_assignments(client, 10)
        self.assertEqual(items[0]['due_at'], '2026-11-10T23:59:00+07:00')
        self.assertEqual(items[1]['due_at'], items[0]['due_at'])
        self.assertEqual(items[2]['due_at'], '2026-11-10T00:00:00+07:00')
        self.assertEqual([item['submitted'] for item in items], [True, False, False])
        self.assertEqual(items[0]['name'], 'English')
        self.assertEqual(items[0]['due'], 'Tuesday, 10 November 2026, 11:59 PM')
        self.assertEqual(items[0]['status'], 'Submitted for grading')
        self.assertEqual(items[0]['id'], 1)
        self.assertEqual(items[0]['url'], 'https://example.invalid/mod/assign/view.php?id=1')

    def test_machine_dates_precede_display_text(self):
        client = Mock()
        stamp = int(datetime(2026, 11, 9, tzinfo=JAKARTA).timestamp())
        client.get.return_value = assignment_page([
            ('ISO', '<time datetime="2026-11-08T17:00:00Z">unknown text</time>', 'No submission'),
            ('Epoch', f'<span data-timestamp="{stamp}">unknown text</span>', 'No submission'),
            ('Naive', '<time datetime="2026-11-09T00:00:00">unknown text</time>', 'No submission'),
        ])
        self.assertEqual([item['due_at'] for item in get_assignments(client, 10)],
                         ['2026-11-09T00:00:00+07:00'] * 3)

    def test_unknown_values_stay_unknown(self):
        client = Mock()
        client.get.return_value = assignment_page([
            ('No due', '-', '-'),
            ('Invalid', '31 November 2026, 23:59', 'Reopened'),
            ('Ambiguous', '11/10/2026 23:59', 'Unrecognised'),
            ('No time', '10 November 2026', 'Pending'),
            ('No timestamp', '<span data-timestamp="0">-</span>', '-'),
        ])
        for item in get_assignments(client, 10):
            self.assertIsNone(item['due_at'])
            self.assertIsNone(item['submitted'])

    def test_indonesian_headers_and_unrelated_table(self):
        client = Mock()
        page = assignment_page([('Tugas', '10 November 2026, 23:59', 'Belum dikirim')],
                               ('Nama', 'Batas waktu', 'Status pengiriman'))
        page.text = '<table><tr><th>Unrelated</th></tr></table>' + page.text
        client.get.return_value = page
        self.assertEqual(len(get_assignments(client, 10)), 1)

    def test_missing_or_broken_table_is_failure(self):
        client = Mock()
        for text in ('<form>Login</form>', '<table><tr><th>Name</th></tr></table>',
                     assignment_page([('A', '-', '-')]).text.replace('<td>-</td>', '', 1),
                     assignment_page([('A', '-', '-')]).text.replace('/mod/assign/view.php', '/other.php')):
            with self.subTest(text=text):
                client.get.return_value = SimpleNamespace(text=text)
                with self.assertRaisesRegex(ValueError, 'course 10'):
                    get_assignments(client, 10)

    def test_explicit_empty_state_and_empty_recognised_table(self):
        client = Mock()
        for page in (SimpleNamespace(text='<div class="notification">There are no assignments.</div>'),
                     assignment_page([])):
            client.get.return_value = page
            self.assertEqual(get_assignments(client, 10), [])

    def test_week_boundaries_and_disjoint_unsubmitted_buckets(self):
        client = Mock()
        client.get.return_value = assignment_page([
            ('Old', machine_date('2026-10-01T12:00:00+07:00'), 'No submission'),
            ('Before start', machine_date('2026-11-08T23:59:59+07:00'), 'No submission'),
            ('Monday start', machine_date('2026-11-09T00:00:00+07:00'), 'No submission'),
            ('Earlier today', machine_date('2026-11-11T10:00:00+07:00'), 'No submission'),
            ('Due now', machine_date('2026-11-11T12:00:00+07:00'), 'No submission'),
            ('Submitted', machine_date('2026-11-12T12:00:00+07:00'), 'Submitted for grading'),
            ('Sunday end', machine_date('2026-11-15T23:59:59+07:00'), 'No submission'),
            ('Next Monday', machine_date('2026-11-16T00:00:00+07:00'), 'No submission'),
        ])
        report = get_assignment_overview(client, 10, datetime(2026, 11, 11, 5, tzinfo=timezone.utc))
        self.assertEqual(report['week_start'], '2026-11-09T00:00:00+07:00')
        self.assertEqual(report['week_end'], '2026-11-16T00:00:00+07:00')
        self.assertEqual(report['checked_at'], '2026-11-11T12:00:00+07:00')
        self.assertTrue(report['complete'])
        self.assertEqual([item['name'] for item in report['overview']],
                         ['Monday start', 'Earlier today', 'Due now', 'Submitted', 'Sunday end'])
        self.assertEqual([item['name'] for item in report['unsubmitted']['this_week']], ['Due now', 'Sunday end'])
        self.assertEqual([item['name'] for item in report['unsubmitted']['overdue']],
                         ['Old', 'Before start', 'Monday start', 'Earlier today'])
        self.assertEqual(report['overview'][0]['course_id'], 10)
        self.assertEqual(report['overview'][0]['course_name'], 'course-10')

    def test_sunday_and_monday_start_new_week_in_jakarta(self):
        client = Mock()
        client.get.return_value = assignment_page([])
        for now, expected in [(datetime(2026, 11, 8, 16, 59, 59, tzinfo=timezone.utc), '2026-11-02'),
                              (datetime(2026, 11, 8, 17, tzinfo=timezone.utc), '2026-11-09')]:
            self.assertTrue(get_assignment_overview(client, 10, now)['week_start'].startswith(expected))

    def test_partial_failure_preserves_other_courses_and_unknown(self):
        client = Mock()
        client.get.side_effect = [assignment_page([
            ('Known due unknown status', machine_date('2026-11-10T12:00:00+07:00'), 'New status'),
            ('Unknown due', '-', 'No submission'),
        ]), ValueError('Assignment table missing'), assignment_page([])]
        courses = [{'id': n, 'name': f'Subject {n}', 'shortname': f'S{n}'} for n in range(1, 4)]
        with patch('courses.list_courses', return_value=courses) as discover:
            report = get_assignment_overview(client, now=datetime(2026, 11, 9, tzinfo=JAKARTA))
        discover.assert_called_once_with(client, strict=True)
        self.assertEqual(client.get.call_count, 3)
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'][0]['course_id'], 2)
        self.assertEqual(len(report['overview']), 1)
        self.assertEqual(report['overview'][0]['course_name'], 'Subject 1')
        self.assertEqual(report['overview'][0]['course_shortname'], 'S1')
        self.assertEqual([item['reasons'] for item in report['unknown']],
                         [['unknown_submission_status'], ['unknown_due_date']])
        self.assertEqual(report['unsubmitted'], {'this_week': [], 'overdue': []})

    def test_discovery_failure_is_incomplete(self):
        with patch('courses.list_courses', side_effect=RuntimeError('unavailable')):
            report = get_assignment_overview(Mock())
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'], [{'course_id': None, 'course_name': '', 'error': 'unavailable'}])

    def test_successive_calls_fetch_changed_moodle_status(self):
        client = Mock()
        client.get.side_effect = [assignment_page([('A', '10 November 2026, 23:59', status)])
                                  for status in ('No submission', 'Submitted for grading')]
        now = datetime(2026, 11, 9, tzinfo=JAKARTA)
        first = get_assignment_overview(client, 10, now)
        second = get_assignment_overview(client, 10, now)
        self.assertEqual(len(first['unsubmitted']['this_week']), 1)
        self.assertEqual(second['unsubmitted']['this_week'], [])
        self.assertEqual(client.get.call_count, 2)

    def test_invalid_course_id_and_naive_time_rejected(self):
        for course_id in (0, -1, '10', True):
            with self.assertRaises(ValueError):
                get_assignments(Mock(), course_id)
            with self.assertRaises(ValueError):
                get_assignment_overview(Mock(), course_id)
        with self.assertRaisesRegex(ValueError, 'timezone'):
            get_assignment_overview(Mock(), 10, datetime(2026, 11, 9))


if __name__ == '__main__':
    unittest.main()
