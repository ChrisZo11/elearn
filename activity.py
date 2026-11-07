"""Deadline, tugas, dan forum."""

import html
import re
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

from bs4 import BeautifulSoup

CALENDAR_METHOD = "core_calendar_get_action_events_by_timesort"
TAG = re.compile(r"<[^>]+>")
JAKARTA = timezone(timedelta(hours=7), "Asia/Jakarta")
MONTHS = {
    name: number
    for number, names in enumerate((
        "january januari", "february februari", "march maret", "april",
        "may mei", "june juni", "july juli", "august agustus",
        "september", "october oktober", "november", "december desember",
    ), 1)
    for name in names.split()
}


def _assignment_due(cell):
    """Prefer machine dates; ambiguous or unrecognised text stays unknown."""
    for element in [cell, *cell.select("[datetime], [data-timestamp]")]:
        stamp = element.get("data-timestamp")
        if stamp:
            try:
                if int(stamp) > 0:
                    return datetime.fromtimestamp(int(stamp), JAKARTA).isoformat()
            except (ValueError, OverflowError, OSError):
                pass
        value = element.get("datetime")
        if value:
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if "T" in value or " " in value:
                    return parsed.replace(tzinfo=parsed.tzinfo or JAKARTA).astimezone(JAKARTA).isoformat()
            except ValueError:
                pass
    text = cell.get_text(" ", strip=True).lower()
    match = re.fullmatch(
        r"(?:(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
        r"senin|selasa|rabu|kamis|jumat|jum'at|sabtu|minggu),?\s+)?"
        r"(\d{1,2})\s+([a-z]+)\s+(\d{4}),?\s+(\d{1,2})[:.](\d{2})"
        r"(?:\s*(am|pm))?(?:\s+((?:utc|gmt)(?:[+-]\d{2}:?\d{2})?))?", text,
    )
    if not match:
        return None
    day, month, year, hour, minute, period, zone = match.groups()
    hour = int(hour)
    if period:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if period == "pm" else 0)
    try:
        tz = datetime.strptime(zone[3:] or "+0000", "%z").tzinfo if zone else JAKARTA
        return datetime(int(year), MONTHS[month], int(day), hour, int(minute),
                        tzinfo=tz).astimezone(JAKARTA).isoformat()
    except (KeyError, ValueError):
        return None


def _assignment_submitted(status):
    status = " ".join(status.lower().split())
    if status in {
        "no submission", "no submissions", "nothing submitted", "not submitted",
        "draft (not submitted)", "draft (not submitted for grading)",
        "belum dikumpulkan", "belum dikirim", "tidak ada pengiriman",
        "belum ada pengiriman", "draf (belum dikirim)",
    }:
        return False
    if status in {
        "submitted", "submitted for grading", "submitted for assessment",
        "dikumpulkan", "dikirim untuk dinilai", "diserahkan untuk dinilai",
    }:
        return True
    return None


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
    """Fresh assignments; retain raw due/status alongside nullable parsed values."""
    if isinstance(course_id, bool) or not isinstance(course_id, int) or course_id <= 0:
        raise ValueError("course_id must be a positive integer")
    response = client.get(f"/mod/assign/index.php?id={course_id}")
    soup = BeautifulSoup(response.text, "html.parser")

    table = None
    for candidate in soup.select("table"):
        headers = [th.get_text(" ", strip=True).lower() for th in candidate.select("thead th")]
        name_col = next((i for i, h in enumerate(headers) if h in {"name", "assignment", "nama", "tugas"}), None)
        due_col = next((i for i, h in enumerate(headers) if h in {"due date", "due", "batas waktu", "tanggal jatuh tempo", "tenggat waktu"}), None)
        status_col = next((i for i, h in enumerate(headers) if h in {"submission", "submission status", "status", "status pengiriman", "pengiriman"}), None)
        if all(i is not None for i in (name_col, due_col, status_col)):
            table = candidate
            break
    if table is None:
        empty = {"there are no assignments", "there are no assignments in this course", "tidak ada tugas", "tidak ada tugas dalam kursus ini"}
        if any(node.get_text(" ", strip=True).lower().rstrip(".") in empty
               for node in soup.select(".notification, .alert, .box")):
            return []
        raise ValueError(f"Assignment table missing or unrecognised for course {course_id}")
    needed = max(name_col, due_col, status_col)

    assignments = []
    for row in table.select("tr"):
        cells = row.find_all("td", recursive=False)
        if not cells:
            continue
        if len(cells) <= needed:
            raise ValueError(f"Malformed assignment row for course {course_id}")

        module_id = 0
        link = row.select_one('a[href*="/mod/assign/view.php"]')
        if link:
            match = re.search(r"id=(\d+)", link.get("href", ""))
            if match:
                module_id = int(match.group(1))
        if not link or not module_id:
            raise ValueError(f"Assignment link missing for course {course_id}")

        assignments.append(
            {
                "id": module_id,
                "name": cells[name_col].get_text(" ", strip=True),
                "due": cells[due_col].get_text(" ", strip=True),
                "status": cells[status_col].get_text(" ", strip=True),
                "due_at": _assignment_due(cells[due_col]),
                "submitted": _assignment_submitted(cells[status_col].get_text(" ", strip=True)),
                "url": urljoin(getattr(response, "url", ""), link.get("href", "")),
            }
        )
    return assignments


def get_assignment_overview(client, course_id=None, now=None):
    """Weekly overview; upcoming this week and overdue before now are disjoint."""
    from courses import list_courses

    if course_id is not None and (isinstance(course_id, bool) or not isinstance(course_id, int) or course_id <= 0):
        raise ValueError("course_id must be a positive integer")
    now = now or datetime.now(JAKARTA)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must include a timezone")
    now = now.astimezone(JAKARTA)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=now.weekday())
    end = start + timedelta(days=7)
    result = {
        "week_start": start.isoformat(), "week_end": end.isoformat(),
        "timezone": "Asia/Jakarta", "checked_at": now.isoformat(),
        "complete": True, "overview": [],
        "unsubmitted": {"this_week": [], "overdue": []}, "unknown": [], "errors": [],
    }
    try:
        courses = list_courses(client, strict=True) if course_id is None else [
            {"id": course_id, "name": f"course-{course_id}", "shortname": ""}
        ]
    except Exception as error:
        result["errors"].append({"course_id": None, "course_name": "", "error": str(error)})
        result["complete"] = False
        return result
    for course in courses:
        try:
            assignments = get_assignments(client, course["id"])
        except Exception as error:
            result["errors"].append({"course_id": course["id"], "course_name": course.get("name", ""), "error": str(error)})
            result["complete"] = False
            continue
        for assignment in assignments:
            item = {**assignment, "course_id": course["id"], "course_name": course.get("name", ""), "course_shortname": course.get("shortname", "")}
            reasons = []
            if item["due_at"] is None:
                reasons.append("unknown_due_date")
            if item["submitted"] is None:
                reasons.append("unknown_submission_status")
            if reasons:
                result["unknown"].append({**item, "reasons": reasons})
                result["complete"] = False
            if item["due_at"] is None:
                continue
            due = datetime.fromisoformat(item["due_at"])
            if start <= due < end:
                result["overview"].append(item)
                if item["submitted"] is False and due >= now:
                    result["unsubmitted"]["this_week"].append(item)
            if due < now and item["submitted"] is False:
                result["unsubmitted"]["overdue"].append(item)
    for items in [result["overview"], *result["unsubmitted"].values()]:
        items.sort(key=lambda item: (item["due_at"], item["course_id"], item["id"]))
    return result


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
