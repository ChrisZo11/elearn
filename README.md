# elearn

Client buat **elearning.umn.ac.id** (Moodle UMN) — login, tarik materi, ubah jadi
Markdown, index, cari, dan bungkus semuanya jadi tool MCP buat AI agent.

Dibangun tanpa Web Services resmi, karena service-nya dimatikan di server UMN.
Jadi ini hasil reverse-engineering: HTML scraping, AJAX Moodle, dan beberapa
temuan yang nggak kelihatan dari luar.

```
8 MCP tool · SQLite + FTS5 · tes regresi offline · 0 dependency berbayar
```

Riwayat perubahan ada di [CHANGELOG.md](CHANGELOG.md).

---

## Kenapa ini ada

Elearning kampus isinya ratusan PDF, DOCX, dan PPTX yang tersebar di belasan
matkul dan puluhan section. Nyari satu topik berarti buka satu-satu, download,
buka, scroll, ulangi.

`elearn` ngubah itu jadi satu perintah:

```bash
python cli.py search "systematic literature review"
```

Atau, lebih berguna lagi, jadi tool yang bisa dipanggil AI agent langsung.

---

## Arsitektur

```
┌──────────────────────────────────────────────────────────────┐
│  AI agent  (Claude Desktop / Vibe / Cursor)                  │
└───────────────────────────┬──────────────────────────────────┘
                            │  MCP · JSON-RPC over stdio
┌───────────────────────────▼──────────────────────────────────┐
│  mcp_server.py                              8 tools          │
│  list_courses · list_materials · fetch_material              │
│  search_materials · get_deadlines · get_assignments          │
│  sync_course                                                 │
└───────────────────────────┬──────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────┐
│  cli.py                                    10 commands        │
└───────────────────────────┬──────────────────────────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        │                   │                   │
┌───────▼────────┐ ┌────────▼───────┐ ┌─────────▼────────┐
│  courses.py    │ │  activity.py   │ │  download.py     │
│  daftar matkul │ │  deadline      │ │  resource/folder │
│  isi matkul    │ │  tugas, forum  │ │  incremental     │
└───────┬────────┘ └────────┬───────┘ └─────────┬────────┘
        │                   │                   │
        └───────────────────┼───────────────────┘
                            │
                 ┌──────────▼──────────┐
                 │     client.py       │
                 │  rate limit 400ms   │
                 │  retry + backoff    │
                 │  auto re-login      │
                 │  sesskey cache      │
                 └──────────┬──────────┘
                            │  HTTPS
                 ┌──────────▼──────────┐
                 │  elearning.umn.ac.id│
                 └─────────────────────┘

        ┌──────────────────┐        ┌──────────────────┐
        │   extract.py     │        │      db.py       │
        │  PDF  DOCX PPTX  │───────▶│  SQLite + FTS5   │
        │  XLSX CSV   → MD │        │  dedup via sha1  │
        └──────────────────┘        └──────────────────┘
```

### Alur data

```
login  →  .session.json  →  client.py  →  semua modul
                                              │
              ┌───────────────────────────────┤
              │                               │
        daftar matkul                    download file
        (AJAX JSON)                      (pluginfile.php)
              │                               │
        isi matkul                        extract.py
        (HTML parse)                          │
              │                          Markdown .md
        deadline/tugas                        │
        (AJAX + HTML)                     db.py (FTS5)
                                              │
                                          search
```

---

## Temuan reverse-engineering

Bagian ini yang paling banyak makan waktu. Semuanya diverifikasi langsung ke
server, bukan dari dokumentasi.

### 1. Web Services resmi dimatikan

`POST /login/token.php` dengan `service=moodle_mobile_app` balikin:

```json
{"errorcode": "servicenotavailable"}
```

Artinya nggak ada JSON API resmi. Semua harus lewat HTML atau AJAX internal.

> Jebakan: probe pertama kelihatan "lolos" karena Moodle ngecek password
> **sebelum** ngecek service. Error-nya datang dari `auth/ldap/auth.php`, bukan
> dari validasi service. Butuh percobaan dengan akun asli buat tau service-nya
> beneran mati.

### 2. Daftar matkul dari HTML itu bohong

`/my/courses.php` cuma nampilin **N matkul terakhir diakses**. Isinya berubah
tergantung aktivitas — pernah 5, pernah 6, pernah 5 lagi dengan isi berbeda.
Nggak bisa diandelin buat enumerasi.

Yang bener: block course overview ngisi dirinya lewat AJAX.

```http
POST /lib/ajax/service.php?sesskey=<dari HTML>
[{"methodname": "core_course_get_enrolled_courses_by_timeline_classification",
  "args": {"offset": 0, "limit": 0, "classification": "all"}}]
```

Hasilnya **9 matkul**, sementara HTML cuma 5-6. Dua matkul (`English 3`,
`General Course Sistem Informasi`) nggak pernah muncul di halaman mana pun.

`sesskey` diambil dari `"sesskey":"..."` di HTML halaman mana saja, lalu di-cache
per sesi.

### 3. Dokumen RPS namanya RPKPS

Cari string `rps` hasilnya nol — yang ketemu malah potongan base64 di dalam SVG.
Nama aslinya **RPKPS** (Rencana Program Kegiatan Pembelajaran Semester).

### 4. Download cuma butuh satu request

```
GET /mod/resource/view.php?id=5861
  → 302 → /pluginfile.php/11301/mod_resource/content/1/RPKPS-....pdf
```

Nama file asli ada di header `Content-Disposition`, bukan di URL (URL-nya
percent-encoded dan kepotong).

### 5. Cuma dua tipe modul yang isinya file

Dari 437 modul di 9 matkul:

| Tipe | Jumlah | Isinya |
|---|---|---|
| `resource` | 244 | file |
| `assign` | 122 | halaman tugas |
| `url` | 32 | link eksternal |
| `forum` | 29 | diskusi |
| `zoom` | 5 | meeting |
| `folder` | 3 | kumpulan file |
| `quiz` | 2 | kuis |

Sisanya bukan lampiran. `download_module` nolak tipe lain dengan pesan jelas,
bukan gagal diam-diam.

### 6. OCR itu jebakan

`pymupdf4llm` default-nya jalanin OCR di **semua** halaman — 17 detik untuk
RPKPS 17 halaman, padahal PDF-nya udah punya text layer. OCR-nya nggak nambah
apa-apa.

Dengan `use_ocr=False`: **4,1 detik**, hasil sama (30.765 vs 30.870 karakter),
28 heading tetap utuh. OCR sekarang cuma dipakai kalau hasilnya kosong — itu
tanda PDF hasil scan.

### 7. Exception di tool MCP bikin hang, bukan error

Ini yang paling berbahaya. Kalau tool ngelepas exception, SDK **nggak ngirim
respons sama sekali** — client nunggu selamanya. Bukan crash, bukan error,
cuma diam.

Semua tool dibungkus `safe_tool` yang balikin `{"error": "..."}`.

### 8. `pymupdf4llm` nulis ke stdout saat import

Di server MCP, stdout itu kanal JSON-RPC. Satu baris nyasar
(`rapidocr_api using backend: ...`) langsung ngerusak protokol.
`extract.py` membungkamnya lewat `contextlib.redirect_stdout`.

---

## Modul

| File | Tanggung jawab |
|---|---|
| `login.py` | auth: form login, CSRF token, simpen cookie |
| `client.py` | HTTP wrapper: rate limit, retry, auto re-login, sesskey, AJAX |
| `courses.py` | `list_courses()` via AJAX, `get_contents()` via BeautifulSoup |
| `activity.py` | deadline (AJAX kalender), tugas, forum |
| `download.py` | `download_module()`, `download_course()` incremental |
| `extract.py` | PDF/DOCX/PPTX/XLSX/CSV → Markdown |
| `db.py` | SQLite cache + FTS5, dedup via sha1 |
| `cli.py` | 10 command |
| `mcp_server.py` | 8 tool MCP |

---

## CLI

```bash
# auth
python login.py --probe        # cek situs + form login masih bisa diparse
python login.py                # login -> .session.json
python login.py --whoami       # cek sesi masih valid

# data
python cli.py courses                  # daftar matkul
python cli.py courses --verify         # + cek tiap matkul bisa dibuka
python cli.py contents 1198            # section + modul satu matkul
python cli.py get 5861 --subdir IS589  # download satu resource
python cli.py get 24543 --type folder  # download isi folder

# sync + cari
python cli.py sync 536                 # download semua materi satu matkul
python cli.py sync 536 --limit 5       # coba dulu
python cli.py index                    # ekstrak Markdown + index FTS5
python cli.py search "literature review"
python cli.py stats

# aktivitas
python cli.py deadlines                # 30 hari ke depan
python cli.py deadlines --days 7
python cli.py assignments 1198         # tugas + status submit
python cli.py forums 536               # diskusi forum
```

---

## MCP

```bash
python mcp_server.py --check   # daftar tool tanpa jalanin server
python mcp_server.py           # server stdio
```

Config client:

```json
{
  "mcpServers": {
    "elearn": {
      "command": "python",
      "args": ["/absolute/path/to/mcp_server.py"]
    }
  }
}
```

| Tool | Fungsi |
|---|---|
| `list_courses()` | daftar matkul |
| `list_materials(course_id)` | section + modul |
| `fetch_material(module_id, modtype)` | download + balikin Markdown dan status ekstraksi |
| `read_material(module_id, filename, offset, limit)` | baca lanjutan Markdown tanpa download ulang |
| `search_materials(query, limit)` | cari di materi ter-index |
| `get_deadlines(days)` | deadline |
| `get_assignments(course_id)` | tugas + status submit |
| `sync_course(course_id, limit, force)` | download + index; force untuk refresh |

Isi Markdown dipotong `ELEARN_MAX_CHARS` (default 20000) biar nggak banjirin
context window. Kalau kepotong, `truncated` jadi `true`; panggil
`read_material(module_id, filename, offset=next_offset)` sampai `next_offset`
bernilai `null`. `limit` pembacaan maksimal `ELEARN_MAX_CHARS` karakter.

`fetch_material` melaporkan status `indexed`, `unsupported`, `empty`, atau
`error` per file. `sync_course` mengembalikan jumlah download, skip, kegagalan
download, file ter-index, serta rincian masalah di `errors`. File tersimpan
yang ekstraksinya gagal akan dicoba lagi pada sync berikutnya tanpa download.
Batas sync menghitung modul yang dicoba di-download, bukan modul yang di-skip.

Download baru dipisahkan menurut ID modul. Nama file di dalam folder diberi
prefix dari URL sumber supaya nama sama tidak saling menimpa. Cache lama tidak
dipindah otomatis; gunakan `sync_course(course_id, force=True)` atau CLI
`sync COURSE_ID --force` lalu `index` untuk mengambil ulang file lama.
Refresh otomatis saat dosen mengganti file belum tersedia.

Cookie baru menyimpan atribut domain/path/secure/expiry. Format sesi lama tetap
bisa dibaca, dengan cookie dibatasi ke domain LMS dan HTTPS.

Tes lokal tanpa kredensial atau koneksi LMS:

```bash
python -m unittest -v test_regressions
python mcp_server.py --check
```

---

## Setup

```bash
git clone <repo>
cd elearn

cp .env.example .env          # isi NIM + password e-learning
pip install -r requirements.txt

python login.py               # bikin .session.json
python cli.py courses         # cek
```

Butuh Python 3.10+. Dependency: `requests`, `beautifulsoup4`, `python-dotenv`,
`pypdf`, `python-docx`, `python-pptx`, `openpyxl`, `pymupdf4llm`, `mcp`.

---

## Batasan

- **Web Services mati**, jadi semua bergantung pada HTML scraping. Kalau theme
  Moodle di-update, parser bisa rusak.
- **`sync` nggak deteksi file yang diganti dosen** — cuma ngecek ada/nggak di
  disk. Perlu `timemodified` buat incremental beneran.
- **`deadlines` nggak nampilin yang overdue** (`timesortfrom` di-set ke `now`).
- **Format lama nggak didukung**: `.doc`, `.ppt`, `.zip`, `.rar`.
- **Search keyword-only**, tanpa stemming. "review" nggak nemu "reviews".
- **Parser HTML belum punya fixture test.** Tes regresi mencakup cookie, download, sync, search, dan alur MCP dengan data simulasi.
- **`degree=s1` hardcoded** di form login. Mahasiswa S2 perlu ganti manual.

---

## Catatan

- `.env`, `.session.json`, `elearn.db`, `download/` masuk `.gitignore`.
- Isi `.session.json` **setara password** — siapa pun yang punya itu bisa jadi
  lo sampai sesinya mati.
- Auth-nya LDAP: ganti password kampus = sesi mati.
- Rate limit 400 ms jangan dimatikan — ada WAF di depan server.
- Semua request **read-only**, kecuali login. Nggak ada yang nulis ke forum,
  tugas, atau profil.
