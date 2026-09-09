# CV Generator — Wizard

Generator CV berbasis web: wizard 7 langkah, live preview, ekspor PDF & .docx.
Tanpa dependensi frontend — satu file `index.html` (HTML+CSS+JS vanilla) + server Python stdlib.

## Fitur

- **Wizard 7 langkah**: Data diri → Profil → Pengalaman Kerja (multi-entry) → Pendidikan → Sertifikat → Keahlian → Selesai
- **Live preview** di panel kanan, update real-time saat mengetik
- **Auto-save** ke localStorage (refresh aman, data tidak hilang)
- **Ekspor**: Cetak/Simpan PDF (A4, print CSS) & Download .docx (dibuat manual via OOXML, tanpa python-docx)
- **✨ Rapikan Kapital & Grammar** (opsional): 1x panggilan AI untuk merapikan kapitalisasi & grammar seluruh isian
- **Muat Contoh**: isi form dengan contoh CV demo (Kelas Karirku)
- **Simpan/Muat Data**: backup & restore via JSON
- Bahasa judul section bisa **ID / EN**

## Menjalankan

Server butuh key Gemini (gratis tier) untuk fitur AI, disimpan di `~/.hermes/.env`:

```
GEMINI_API_KEY=...
```

```bash
python3 server.py        # port 8000, bind 0.0.0.0
# atau tanpa AI: cukup serve static index.html
python3 -m http.server 8000
```

Buka http://localhost:8000

## Endpoint API

| Endpoint | Fungsi |
|---|---|
| `GET /` | file statis (index.html) |
| `POST /api/enhance` | tulis ulang ringkasan profil berdasarkan kata kunci |
| `POST /api/grammar` | perbaiki kapitalisasi & grammar per field |
| `POST /api/export-docx` | ekspor data CV → file .docx |

Fallback model: `gemini-3.5-flash` → `gemini-3.5-flash-lite` → `gemini-3.1-flash-lite`.
Model thinking perlu `thinkingConfig.thinkingBudget=0` agar output tidak terpotong.

## Struktur

```
index.html   — seluruh UI + logika wizard (vanilla JS, tanpa build step)
server.py    — static server + endpoint AI + ekspor DOCX (stdlib only)
```
