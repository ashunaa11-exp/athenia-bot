# Railway memakai Dockerfile ini untuk build (Railpack mengabaikan nixpacks.toml).
# Musik ditangani server Lavalink terpisah (service "lavalink"); container
# ini hanya menjalankan bot (discord.py + wavelink). Tidak butuh ffmpeg
# maupun libopus di container ini (audio tidak diputar lewat discord.py).
FROM python:3.13-slim

# Font DejaVu (untuk render music card dengan Pillow — /musiccard).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# -u = output Python tanpa buffer, supaya print() langsung muncul di log Railway
CMD ["python", "-u", "main.py"]
