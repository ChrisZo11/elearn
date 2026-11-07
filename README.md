# elearn

Client Python untuk **elearning.umn.ac.id (Moodle UMN)**: lihat mata kuliah dan
aktivitas, download materi, lalu ubah menjadi Markdown yang bisa dicari melalui
CLI atau dibaca AI agent melalui MCP.

Akses LMS memakai sesi login, HTML, dan AJAX internal Moodle. Tool yang tersedia
tidak mengirim tugas, menulis forum, atau mengubah profil.

## Kemampuan saat ini

- Melihat mata kuliah, section, dan modul.
- Mengunduh modul `resource` dan `folder`, per modul atau per mata kuliah.
- Mengekstrak PDF, DOCX, PPTX, XLSX, CSV, TXT, dan Markdown; mencari teks lokal
  dengan SQLite FTS5.
- Melihat deadline mendatang, status submit tugas per mata kuliah, dan daftar
  diskusi forum melalui CLI.
- Merekap tugas minggu Senin–Minggu zona Jakarta, termasuk tugas yang sudah
  dikumpulkan, dengan kelompok terpisah untuk tugas mendatang dan overdue.
- Menyediakan 8 tool MCP untuk agent, termasuk membaca materi panjang bertahap.

## Setup

Jalankan dari folder repository. Contoh berikut menggunakan PowerShell dan
virtual environment agar CLI dan server MCP memakai dependency yang sama.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Isi `.env` dengan akun e-learning:

```dotenv
ELEARN_USERNAME=nim_anda
ELEARN_PASSWORD=password_anda
```

Kemudian login dan periksa daftar mata kuliah:

```powershell
.\.venv\Scripts\python.exe login.py
.\.venv\Scripts\python.exe cli.py courses
```

Login menyimpan cookie ke `.session.json`. Kredensial juga bisa disediakan
melalui environment variable. Client mencoba login ulang ketika sesi kedaluwarsa.
Untuk memeriksa sesi yang tersimpan, jalankan `login.py --whoami`.

Pada macOS/Linux, gunakan `.venv/bin/python` dan `cp .env.example .env`.
Contoh CLI di bawah memakai `python`; gunakan interpreter virtual environment
tersebut atau aktifkan environment terlebih dahulu.

## Menghubungkan AI agent melalui MCP

Server memakai transport **stdio**. Pada client yang menggunakan format
`mcpServers`, tambahkan konfigurasi berikut dan ganti kedua path absolut sesuai
lokasi repository:

```json
{
  "mcpServers": {
    "elearn": {
      "command": "C:/path/to/Elearn/.venv/Scripts/python.exe",
      "args": ["C:/path/to/Elearn/mcp_server.py"],
      "env": {
        "ELEARN_MAX_CHARS": "20000"
      }
    }
  }
}
```

Untuk client dengan format konfigurasi berbeda, gunakan executable Python dan
argumen yang sama. Di macOS/Linux, arahkan `command` ke path absolut
`.venv/bin/python`. Client MCP yang menjalankan server; `python mcp_server.py`
menjalankannya secara manual. `python mcp_server.py --check` mencetak daftar tool
tanpa login atau menghubungi LMS.

| Tool | Fungsi |
|---|---|
| `list_courses()` | Daftar mata kuliah beserta ID. |
| `list_materials(course_id)` | Section dan modul beserta ID dan tipenya. |
| `fetch_material(module_id, modtype="resource")` | Download, ekstrak, index, dan baca materi. Gunakan `modtype="folder"` untuk folder. |
| `read_material(module_id, filename, offset=0, limit=20000)` | Baca Markdown tersimpan tanpa download ulang. |
| `search_materials(query, limit=10)` | Cari materi yang sudah di-index secara lokal. |
| `get_deadlines(days=30)` | Event kalender dan deadline mendatang. |
| `get_assignments(course_id=None, this_week=False)` | Tanpa ID: rekap mingguan semua matkul. Dengan ID: daftar tugas matkul; tambahkan `this_week=True` untuk rekap matkul itu. |
| `sync_course(course_id, limit=None, force=False)` | Periksa, download, dan index semua materi satu mata kuliah; simpan versi sebelumnya jika berubah. |

Alur baca: `list_courses` → `list_materials` → `fetch_material`. Jalankan
`list_materials` terlebih dahulu agar file terhubung ke mata kuliahnya di cache.
Untuk menyiapkan pencarian satu mata kuliah, gunakan `sync_course`.

`fetch_material` mengembalikan status per file: `indexed`, `unsupported`, `empty`,
atau `error`. Jika `truncated=true`, teruskan ke `read_material` dengan
`module_id`, `filename`, dan `offset=next_offset` dari hasil sebelumnya sampai
`next_offset=null`. Batas potongan teks mengikuti `ELEARN_MAX_CHARS` (default
20.000 karakter); nilai tersebut juga menjadi default dan maksimum `limit`
untuk `read_material`. Atur lewat environment server MCP.

Untuk "apa tugas minggu ini?", panggil `get_assignments()`; data diambil langsung
dari Moodle pada setiap panggilan. `overview` mencakup semua tugas yang jatuh
tempo Senin 00:00 sampai sebelum Senin berikutnya, dalam zona Asia/Jakarta.
`unsubmitted.this_week` berisi tugas yang belum dikumpulkan dengan deadline yang
belum lewat minggu ini; `unsubmitted.overdue` berisi semua yang sudah lewat.
Status atau tanggal yang tidak dikenali masuk `unknown`. Periksa `complete` dan
`errors`: kegagalan suatu matkul tidak berarti matkul tersebut tidak punya tugas.

`sync_course` memeriksa semua modul file secara default. Hasilnya melaporkan
`downloaded` (file baru/berubah), `unchanged` (file sama), `skipped` (modul yang
seluruh filenya sama), `indexed`, `failed`, dan rincian `errors`. Periksa
`complete`; jika `limited=true`, masih ada modul yang belum diperiksa.
`limit` menghitung semua modul yang diperiksa, termasuk modul dengan file lokal.
Ekstraksi yang gagal dicoba lagi pada sync berikutnya. `force=True` juga memaksa
index ulang; byte file yang sama tetap tidak ditulis ulang.

## Alur CLI

Gunakan ID dari hasil `courses` dan `contents`; angka berikut hanya contoh.

```bash
# Temukan mata kuliah dan modul
python cli.py courses
python cli.py contents 1198

# Download materi satu mata kuliah, lalu ekstrak dan index
python cli.py sync 1198
python cli.py index
python cli.py search "literature review"
python cli.py stats

# Download satu modul saja
python cli.py get 5861 --subdir IS589
python cli.py get 24543 --type folder

# Aktivitas
python cli.py deadlines --days 7
python cli.py assignments
python cli.py assignments 1198
python cli.py assignments 1198 --this-week
python cli.py forums 1198
```

**CLI `sync` perlu dilanjutkan dengan `index`; MCP `sync_course` mengerjakan
keduanya.** CLI `get` hanya menyimpan file, tanpa mendaftarkannya ke database
untuk `index`. Gunakan `sync` atau MCP `fetch_material` jika materi perlu dicari.

CLI `assignments` tanpa ID menampilkan rekap mingguan sebagai JSON. Dengan ID,
format daftar tugas lama tetap tersedia; `--this-week` memilih rekap matkul itu.

CLI `sync` tidak membatasi jumlah modul secara default. Tambahkan `--limit 5`
untuk percobaan kecil. Setiap sync memeriksa file remote; `--force` juga
mendaftarkan ulang file untuk di-index. Lanjutkan dengan `index`. Lihat opsi dengan
`python cli.py --help` atau `python cli.py sync --help`.

## File dan penyimpanan

| Lokasi | Isi |
|---|---|
| `cli.py`, `mcp_server.py` | Antarmuka CLI dan tool MCP. |
| `login.py`, `client.py` | Login, sesi, rate limit, dan retry HTTP. |
| `courses.py`, `activity.py` | Mata kuliah, modul, deadline, tugas, dan forum. |
| `download.py`, `extract.py`, `db.py` | Download, konversi Markdown, dan index pencarian. |
| `test_regressions.py` | Tes regresi offline. |
| `download/` | File materi dan hasil ekstraksi `.md`. |
| `elearn.db` | Metadata file dan index SQLite FTS5. |
| `.env`, `.session.json` | Kredensial lokal dan cookie sesi. |

Hasil sync berada di `download/<matkul>/<section>/<module_id>/`. Download satu
modul berada di `download/[subdir/]<module_id>/`. File dari modul `folder`
mendapat prefix berdasarkan URL sumber agar nama sama tidak saling menimpa.
Saat isi file berubah, versi sebelumnya disimpan dalam `.versions/` di folder
modul sebelum penggantian. File dengan isi sama tidak ditulis ulang. Jika sebagian
lampiran gagal, file yang berhasil tetap disimpan dan kegagalannya dilaporkan.

`.env`, `.session.json`, `elearn.db`, dan `download/` diabaikan Git. Jangan
membagikan kredensial atau cookie sesi; cookie memberikan akses ke akun selama
sesi masih berlaku.

## Batasan

- Parser bergantung pada HTML dan AJAX Moodle; perubahan situs dapat merusaknya.
- Sync mengambil byte remote untuk membandingkan isi. File yang tidak berubah
  tidak digandakan secara lokal, tetapi tetap memakai bandwidth download.
  Belum ada validator perubahan server yang terverifikasi.
- Belum ada pemilihan section untuk sync, meskipun hasil download dikelompokkan
  per section. Cache dari struktur folder lama tidak dipindahkan otomatis.
- `get_deadlines` / CLI `deadlines` tetap memakai rentang hari mulai sekarang,
  maksimal 50 event tanpa pagination. Gunakan rekap `get_assignments()` untuk
  minggu kalender dan tugas overdue.
- Tanggal tanpa zona waktu ditafsirkan sebagai waktu Jakarta. Tanggal/status
  Moodle yang tidak dikenali dilaporkan sebagai unknown, bukan ditebak.
- Pencarian hanya mencakup teks yang sudah di-index, berbasis kata kunci tanpa
  stemming. Format seperti DOC, PPT, ZIP, dan RAR tidak diekstrak.
- Form login menetapkan `degree=s1`; akun S2 belum didukung tanpa perubahan kode.
- Pemeriksaan berjalan saat tool dipanggil; belum ada scheduler atau notifikasi.
- Tes memakai respons Moodle simulasi; kompatibilitas situs langsung masih perlu
  diperiksa saat markup atau bahasa Moodle berubah.

## Pemeriksaan lokal

Tanpa kredensial atau koneksi LMS:

```bash
python -m unittest discover -v
python mcp_server.py --check
```

Riwayat perubahan ada di [CHANGELOG.md](CHANGELOG.md).
