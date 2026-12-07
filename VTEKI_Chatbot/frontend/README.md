# V-TEKI Frontend — React + TypeScript

Frontend ini berada pada folder `frontend/` di dalam project lengkap VTEKI_Chatbot.

## Menjalankan di Windows / VS Code
1. Jalankan backend seperti biasa dari folder `backend`:
   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
   ```
2. Buka terminal kedua pada folder `frontend`.
3. Jalankan:
   ```bash
   npm install
   npm run dev
   ```
4. Buka `http://localhost:5173`.

## Integrasi API
- Backend tetap berada di folder `backend` dan tidak diubah.
- Vite meneruskan request `/api` ke `http://127.0.0.1:8000`.
- Frontend asli dipertahankan utuh pada `public/legacy/`.
- React menampilkan frontend lama melalui iframe. Ini merupakan migrasi kompatibilitas, bukan pemecahan semua tampilan menjadi komponen React murni.

## Build untuk server
Di folder `frontend`:
```bash
npm install
npm run build
```
Deploy isi `frontend/dist/` ke web server. Konfigurasikan reverse proxy `/api/` ke backend FastAPI port 8000 dan pastikan `/legacy/` serta `/assets/` disajikan dari hasil build.

Contoh Nginx:
```nginx
server {
    listen 80;
    server_name domain-anda;

    root /var/www/vteki/frontend;
    index index.html;

    location /api/ {
        proxy_pass http://127.0.0.1:8000/api/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
```
Sesuaikan domain dan lokasi deployment dengan server Anda.
