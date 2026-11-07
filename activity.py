"""Deadline, tugas, dan forum."""

import html
import re
import time

from bs4 import BeautifulSoup

CALENDAR_METHOD = "core_calendar_get_action_events_by_timesort"
TAG = re.compile(r"<[^>]+>")


def _plain(text):
    """Buang tag HTML dan rapikan spasi.

    `formattedtime` dari Moodle berisi markup lengkap (<a><span>...), bukan
    string biasa. Kalau nggak dibersihin, output CLI jadi HTML mentah.
    """
    text = html.unescape(TAG.sub(" ", text or ""))
    # U+00BB (») jadi pemisah jam mulai/selesai. Diganti biar aman di konsol
    # Windows yang codepage-nya bukan UTF-8.
    return " ".join(text.replace("»", "-").split())


def get_deadlines(client, days=30, limit=50):
    """Event kalender yang mau datang dalam `days` hari ke depan."""
    now = int(time.time())
    data = client.ajax(
        CALENDAR_METHOD,
        {
            "limitnum": limit,
            "timesortfrom": now,
            "limittononsuspendedevents": True,
        },
    )

    cutoff = now + days * 86400
    events = []
    for event in data.get("events", []):
        if event.get("timesort", 0) > cutoff:
            continue
        events.append(
            {
                "name": _plain(event.get("name", "")),
                "course": (event.get("course") or {}).get("shortname", ""),
                "module": event.get("modulename", ""),
                "time": _plain(event.get("formattedtime", "")),
                "timesort": event.get("timesort", 0),
                "action": _plain((event.get("action") or {}).get("name", "")),
                "url": event.get("url", ""),
                "overdue": bool(event.get("overdue")),
            }
        )
    return events


def get_assignments(client, course_id):
    """Daftar tugas satu matkul: nama, due date, status submit."""
    response = client.get(f"/mod/assign/index.php?id={course_id}")
    soup = BeautifulSoup(response.text, "html.parser")

    table = soup.select_one("table")
    if table is None:
        return []

    headers = [th.get_text(" ", strip=True).lower() for th in table.select("thead th")]
    name_col = next((i for i, h in enumerate(headers) if "name" in h), 0)
    due_col = next((i for i, h in enumerate(headers) if "due" in h), 1)
    status_col = next((i for i, h in enumerate(headers) if "status" in h), 2)
    needed = max(name_col, due_col, status_col)

    assignments = []
    for row in table.select("tbody tr"):
        cells = row.select("td")
        if len(cells) <= needed:
            continue

        module_id = 0
        link = row.select_one('a[href*="/mod/assign/view.php"]')
        if link:
            match = re.search(r"id=(\d+)", link.get("href", ""))
            if match:
                module_id = int(match.group(1))

        assignments.append(
            {
                "id": module_id,
                "name": cells[name_col].get_text(" ", strip=True),
                "due": cells[due_col].get_text(" ", strip=True),
                "status": cells[status_col].get_text(" ", strip=True),
            }
        )
    return assignments


COMPLETED_STATUS_KEYWORDS = (
    "submitted",
    "diserahkan",
    "dikumpulkan",
    "graded",
    "dinilai",
)


def is_assignment_completed(status):
    """Cek apakah tugas sudah diserahkan / dinilai."""
    status_lower = (status or "").lower()
    return any(keyword in status_lower for keyword in COMPLETED_STATUS_KEYWORDS)


def get_pending_assignments(client, course_id=None):
    """Ambil tugas yang belum dikumpulkan (pending).

    Jika course_id diberikan, hanya cek matkul tersebut.
    Jika None, cek seluruh matkul yang diikuti.
    """
    import courses

    if course_id is not None:
        raw_assignments = get_assignments(client, course_id)
        return [
            dict(item, course_id=course_id)
            for item in raw_assignments
            if item.get("name") and not is_assignment_completed(item.get("status"))
        ]

    enrolled = courses.list_courses(client)
    pending_all = []
    for course in enrolled:
        cid = course["id"]
        cname = course.get("name", "")
        cshort = course.get("shortname", "")
        for item in get_assignments(client, cid):
            if item.get("name") and not is_assignment_completed(item.get("status")):
                pending_all.append(
                    dict(
                        item,
                        course_id=cid,
                        course_name=cname,
                        course_shortname=cshort,
                    )
                )
    return pending_all



def _forum_discussions(client, forum_id):
    response = client.get(f"/mod/forum/view.php?id={forum_id}")
    soup = BeautifulSoup(response.text, "html.parser")

    discussions = []
    for row in soup.select("tr.discussion"):
        link = row.select_one('a[href*="discuss.php?d="]')
        if link is None:
            continue
        author = row.select_one("td.author")
        cells = row.select("td")
        discussions.append(
            {
                "subject": link.get_text(" ", strip=True),
                "url": link.get("href", ""),
                "author": author.get_text(" ", strip=True) if author else "",
                "replies": cells[3].get_text(" ", strip=True) if len(cells) > 3 else "",
            }
        )
    return discussions


def get_forums(client, course_id):
    """Diskusi di semua forum satu matkul. Forum kosong dilewati."""
    from courses import get_contents

    results = []
    for section in get_contents(client, course_id):
        for module in section["modules"]:
            if module["type"] != "forum":
                continue
            discussions = _forum_discussions(client, module["id"])
            if discussions:
                results.append({"forum": module, "discussions": discussions})
    return results
