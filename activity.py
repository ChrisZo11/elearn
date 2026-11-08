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
    """Daftar tugas satu matkul: nama, due date, status submit, dan grade (bila ada)."""
    response = client.get(f"/mod/assign/index.php?id={course_id}")
    soup = BeautifulSoup(response.text, "html.parser")

    table = soup.select_one("table")
    if table is None:
        text_lower = response.text.lower()
        if any(msg in text_lower for msg in ("no assignments", "tidak ada tugas", "tidak ada penugasan", "nothing to display")) or soup.select_one(".box.generalbox, .alert"):
            return []
        raise ValueError(f"Halaman tugas course {course_id} tidak memiliki tabel tugas dan bukan halaman kosong yang valid.")

    headers = [th.get_text(" ", strip=True).lower() for th in table.select("thead th")]
    name_col = next((i for i, h in enumerate(headers) if any(k in h for k in ("name", "tugas", "assignment"))), 0)
    due_col = next((i for i, h in enumerate(headers) if any(k in h for k in ("due", "batas", "tenggat"))), 1)

    # Pisahkan status pengumpulan dari status penilaian (grade)
    status_col = next(
        (i for i, h in enumerate(headers) if any(k in h for k in ("submission", "penyerahan", "pengajuan", "status")) and not any(g in h for g in ("grade", "nilai"))),
        2
    )
    grade_col = next((i for i, h in enumerate(headers) if any(k in h for k in ("grade", "nilai"))), None)
    needed = max(c for c in (name_col, due_col, status_col, grade_col) if c is not None)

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

        status_text = cells[status_col].get_text(" ", strip=True) if len(cells) > status_col else ""
        item = {
            "id": module_id,
            "name": cells[name_col].get_text(" ", strip=True),
            "due": cells[due_col].get_text(" ", strip=True) if len(cells) > due_col else "",
            "status": status_text,
        }
        if grade_col is not None and len(cells) > grade_col:
            item["grade"] = cells[grade_col].get_text(" ", strip=True)
        assignments.append(item)
    return assignments


# Kata kunci negatif: jika status mengandung kata-kata ini, tugas PASTI pending / belum selesai
NEGATIVE_STATUS_INDICATORS = (
    "draft",
    "draf",
    "not submitted",
    "no submission",
    "belum",
    "tidak ada",
    "reopened",
    "dibuka kembali",
    "no attempt",
)

# Status pengumpulan yang valid selesai
EXPLICIT_COMPLETED_STATUSES = {
    "submitted",
    "submitted for grading",
    "diserahkan",
    "diserahkan untuk dinilai",
    "sudah dikumpulkan",
    "sudah diserahkan",
}


def normalize_status(status):
    """Normalisasi string status: strip whitespace ganda dan lowercase."""
    return " ".join((status or "").lower().strip().split())


def is_assignment_completed(status):
    """Cek apakah tugas sudah diserahkan / selesai.

    Tugas draft, reopened, no submission, atau status negatif lainnya
    dianggap BELUM selesai (pending).
    """
    norm = normalize_status(status)
    if not norm:
        return False

    # Jika mengandung indikator negatif/draft, tugas belum selesai
    if any(neg in norm for neg in NEGATIVE_STATUS_INDICATORS):
        return False

    # Cocokkan dengan status selesai eksplisit
    if norm in EXPLICIT_COMPLETED_STATUSES:
        return True

    # Prefiks positif umum jika ada keterangan tambahan setelahnya
    if norm.startswith("submitted") or norm.startswith("diserahkan") or norm.startswith("sudah"):
        return True

    return False


def get_pending_assignments(client, course_id=None):
    """Ambil tugas yang belum dikumpulkan (pending), jumlah matkul dipindai, dan rincian error.

    Jika course_id diberikan, hanya cek matkul tersebut.
    Jika None, cek seluruh matkul yang diikuti.

    Mengembalikan dict:
      {
          "assignments": [...],
          "scanned_courses": int,
          "errors": [{"course_id": int, "course_name": str, "error": str}, ...]
      }
    """
    import courses

    if course_id is not None:
        try:
            raw_assignments = get_assignments(client, course_id)
            pending = [
                dict(item, course_id=course_id)
                for item in raw_assignments
                if item.get("name") and not is_assignment_completed(item.get("status"))
            ]
            return {
                "assignments": pending,
                "scanned_courses": 1,
                "errors": [],
            }
        except Exception as error:
            return {
                "assignments": [],
                "scanned_courses": 1,
                "errors": [{"course_id": course_id, "course_name": "", "error": str(error)}],
            }

    enrolled = courses.list_courses(client)
    pending_all = []
    errors = []
    for course in enrolled:
        cid = course["id"]
        cname = course.get("name", "")
        cshort = course.get("shortname", "")
        try:
            raw = get_assignments(client, cid)
            for item in raw:
                if item.get("name") and not is_assignment_completed(item.get("status")):
                    pending_all.append(
                        dict(
                            item,
                            course_id=cid,
                            course_name=cname,
                            course_shortname=cshort,
                        )
                    )
        except Exception as error:
            errors.append({"course_id": cid, "course_name": cname, "error": str(error)})

    return {
        "assignments": pending_all,
        "scanned_courses": len(enrolled),
        "errors": errors,
    }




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
