"""Daftar matkul dan isi matkul."""

import re

import requests
from bs4 import BeautifulSoup

ENROLLED_METHOD = "core_course_get_enrolled_courses_by_timeline_classification"

COURSE_LINK = re.compile(r'href="[^"]*course/(?:view|index)\.php\?id=(\d+)')

# Dipakai cuma kalau AJAX gagal. Halaman-halaman ini nggak lengkap: course
# overview block cuma nampilin N matkul terakhir diakses, jadi hasilnya
# berubah-ubah tergantung aktivitas.
FALLBACK_SOURCES = (
    "/my/courses.php",
    "/dashboard",
    "/calendar/view.php?view=upcoming",
    "/grade/report/overview/index.php",
)


def _enrolled_courses(client):
    """Daftar matkul dari AJAX course overview block. Ini sumber otoritatif."""
    data = client.ajax(
        ENROLLED_METHOD,
        {
            "offset": 0,
            "limit": 0,
            "classification": "all",
            "sort": "fullname",
            "customfieldname": "",
            "customfieldvalue": "",
        },
    )
    if not isinstance(data, dict) or not isinstance(data.get("courses"), list):
        raise ValueError("Respons daftar matkul Moodle tidak valid.")
    if any(not isinstance(course, dict) or not isinstance(course.get("id"), int)
           or course["id"] <= 0 for course in data["courses"]):
        raise ValueError("Identitas matkul Moodle tidak valid.")
    return [
        {
            "id": course["id"],
            "name": course.get("fullname", ""),
            "shortname": course.get("shortname", ""),
        }
        for course in data["courses"]
    ]


def _fallback_courses(client):
    """Gabung id dari beberapa halaman HTML, lalu verifikasi satu-satu."""
    ids = set()
    for path in FALLBACK_SOURCES:
        try:
            response = client.get(path)
        except Exception:
            continue
        ids.update(int(match) for match in COURSE_LINK.findall(response.text))

    courses = []
    for course_id in sorted(ids):
        response = client.get(f"/course/view.php?id={course_id}")
        soup = BeautifulSoup(response.text, "html.parser")
        title = soup.title.get_text(strip=True) if soup.title else ""
        courses.append(
            {
                "id": course_id,
                "name": re.sub(r"^Course:\s*", "", title).split("|")[0].strip(),
                "shortname": "",
            }
        )
    return courses


def list_courses(client, *, strict=False):
    if strict:
        return _enrolled_courses(client)
    try:
        return _enrolled_courses(client)
    except Exception:
        return _fallback_courses(client)


def _section_name(section, index):
    element = (
        section.select_one(".sectionname")
        or section.select_one("h3")
        or section.select_one("h4")
    )
    if element:
        # .sectionbadges isinya badge "Highlighted"/"Hidden", bukan bagian nama.
        for junk in element.select(".sectionbadges, .accesshide"):
            junk.decompose()
        text = element.get_text(" ", strip=True)
        if text:
            return text
    return f"Section {index}"


def _module_name(activity):
    element = activity.select_one(".instancename")
    if element is None:
        return ""
    for hidden in element.select(".accesshide"):
        hidden.decompose()
    return element.get_text(" ", strip=True)


def get_contents(client, course_id):
    """Struktur satu matkul: list section, tiap section berisi list modul."""
    try:
        response = client.get(f"/course/view.php?id={course_id}")
    except requests.HTTPError as error:
        raise ValueError(
            f"course {course_id} nggak bisa dibuka (HTTP {error.response.status_code})."
        ) from error
    soup = BeautifulSoup(response.text, "html.parser")

    sections = []
    for index, section in enumerate(soup.select("li.section")):
        modules = []
        for activity in section.select("li.activity"):
            link = activity.select_one('a[href*="/mod/"]')
            if link is None:
                continue
            classes = activity.get("class") or []
            modtype = next((c[len("modtype_"):] for c in classes if c.startswith("modtype_")), "")
            modules.append(
                {
                    "id": int(activity.get("data-id") or 0),
                    "type": modtype,
                    "name": _module_name(activity),
                    "url": link.get("href", ""),
                }
            )
        sections.append(
            {
                "number": index,
                "name": _section_name(section, index),
                "modules": modules,
            }
        )
    if not sections:
        raise ValueError(f"Struktur section course {course_id} tidak ditemukan; hasil belum terverifikasi.")
    return sections
