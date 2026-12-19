# KopiPass.id — Aplikasi Pemesanan Kopi & E-Ticket Mandiri

Aplikasi web pemesanan mandiri (*self-order*) untuk berbagai gerai *coffee shop* populer di Indonesia yang dilengkapi pembayaran QRIS, E-Ticket digital, notifikasi status pesanan, serta dashboard barista/admin berbasis Python Flask dan SQLite3.

## 1. Cara Menjalankan Aplikasi di Laptop
1. Instal library yang dibutuhkan:
   ```bash
   pip install -r requirements.txt
   ```
2. Jalankan server lokal:
   ```bash
   python app.py
   ```
3. Buka browser dan kunjungi: `http://127.0.0.1:5000`

## 2. Cara Membuka Aplikasi di HP (Cloudflare Tunnel)
Pastikan server `app.py` sedang menyala di terminal pertama, lalu buka terminal baru dan jalankan:
```bash
& "C:\Program Files (x86)\cloudflared\cloudflared.exe" tunnel --url http://127.0.0.1:5000
```
Salin link berakhiran `.trycloudflare.com` yang muncul dan buka di browser HP.

## 3. Cara Cek Isi Database (`kopipass.db`) Lewat Terminal
Jalankan perintah berikut di terminal VS Code untuk melihat daftar akun terdaftar dan riwayat pesanan:
```bash
python -c "import sqlite3; conn=sqlite3.connect('kopipass.db'); print('=== DAFTAR PENGGUNA ==='); print('\n'.join(str(r) for r in conn.execute('SELECT id, name, email, role FROM users').fetchall())); print('\n=== RIWAYAT PESANAN ==='); print('\n'.join(str(r) for r in conn.execute('SELECT * FROM orders').fetchall()))"
```
*(Catatan: Jika perintah `python` mengarah ke versi lain di Windows, ganti `python` dengan jalur lengkap `C:\Users\user\AppData\Local\Programs\Python\Python312\python.exe`).*

## 4. Akun Pengujian (Demo)
- **Pelanggan:** `demo@kopipass.id` | Password: `demo123` (atau daftar akun baru di halaman Register)
- **Barista / Admin:** `barista@kopipass.id` | Password: `barista123`
