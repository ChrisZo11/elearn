"""Download materi dari elearning."""

import re
from pathlib import Path
from urllib.parse import unquote

DOWNLOAD_DIR = Path(__file__).resolve().parent / "download"

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
PLUGINFILE = re.compile(r'https://elearning\.umn\.ac\.id/pluginfile\.php/[^"\'<> ]+')

# Cuma dua tipe ini yang isinya file beneran. Sisanya (url, page, assign,
# forum, quiz, zoom) halaman HTML atau aktivitas, bukan lampiran.
FILE_TYPES = {"resource", "folder"}


def safe_name(name, fallback="file"):
    """Bersihin nama file dari karakter yang ilegal di Windows."""
    cleaned = ILLEGAL.sub("_", name).strip().rstrip(".")
    return cleaned or fallback


def _filename(response):
    disposition = response.headers.get("Content-Disposition", "")
    match = re.search(r'filename="([^"]+)"', disposition)
    if match:
        return match.group(1)
    return unquote(response.url.rsplit("/", 1)[-1].split("?")[0])


def _save(response, target_dir):
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / safe_name(_filename(response))
    path.write_bytes(response.content)
    return path, len(response.content)


def download_module(client, module_id, modtype="resource", subdir=""):
    """Download satu modul. Balikin list of (path, ukuran).

    resource -> satu file. folder -> semua file di dalamnya.
    Tipe lain ditolak dengan pesan jelas, bukan gagal diam-diam.
    """
    if modtype not in FILE_TYPES:
        raise ValueError(
            f"modul {module_id} bertipe '{modtype}', bukan file. "
            f"Yang bisa di-download: {', '.join(sorted(FILE_TYPES))}."
        )

    target_dir = DOWNLOAD_DIR / subdir if subdir else DOWNLOAD_DIR
    response = client.get(f"/mod/{modtype}/view.php?id={module_id}")

    if modtype == "resource":
        content_type = response.headers.get("Content-Type", "")
        if "text/html" in content_type:
            raise ValueError(
                f"modul {module_id} balikin HTML, bukan file (Content-Type: {content_type})."
            )
        return [_save(response, target_dir)]

    links = sorted(set(PLUGINFILE.findall(response.text)))
    if not links:
        raise ValueError(f"folder {module_id} nggak punya file.")
    return [_save(client.get(link), target_dir) for link in links]


def download_course(
    client, course_id, shortname=None, limit=None, connection=None, force=False, sections=None
):
    """Download semua resource + folder dalam satu matkul.

    Balikin list dict: {module, saved, error, skipped}.
    Kalau `connection` dikasih, file yang udah ada di db dan masih ada di disk
    bakal di-skip (kecuali force=True).
    Kalau `sections` dikasih, halaman course nggak di-fetch ulang.
    """
    if sections is None:
        from courses import get_contents

        sections = get_contents(client, course_id)

    base = shortname or f"course-{course_id}"
    results = []

    for section in sections:
        for module in section["modules"]:
            if module["type"] not in FILE_TYPES:
                continue
            if limit is not None and len(results) >= limit:
                return results

            if connection is not None and not force:
                rows = connection.execute(
                    "SELECT path FROM files WHERE module_id = ?", (module["id"],)
                ).fetchall()
                if rows and all(Path(row["path"]).exists() for row in rows):
                    results.append(
                        {"module": module, "saved": [], "error": None, "skipped": True}
                    )
                    continue

            subdir = f"{base}/{safe_name(section['name'])}"
            try:
                saved = download_module(client, module["id"], module["type"], subdir)
                results.append(
                    {"module": module, "saved": saved, "error": None, "skipped": False}
                )
            except Exception as error:
                results.append(
                    {"module": module, "saved": [], "error": error, "skipped": False}
                )

    return results
