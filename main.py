# ATHENIA — bot musik Discord via Lavalink (seperti Jockie Music)
#
# Arsitektur:
#   Bot (Python: discord.py + wavelink) <-> Lavalink (server audio Java)
#   Lavalink yang mengambil audio (YouTube Music / HTTP), mendecode,
#   dan mengirimkannya ke voice channel. Bot hanya mengirim perintah putar /
#   skip / pause dan mengelola antrean — jadi jalur audionya sama dengan
#   bot musik besar seperti Jockie Music.
#   Multi-node Lavalink (16 Des 2026): bot terhubung ke beberapa node
#   sekaligus (utama dari env, MilloHost, Vinster, Lavalink sendiri);
#   play memakai node sehat berprioritas tertinggi, jadi satu node mati
#   tidak mematikan musik. jaga_node menyambung ulang node yang putus.
#   Tidak ada restart otomatis terjadwal (dihapus 16 Des 2026 atas permintaan
#   pengguna; restart harian berulang kali memicu error).
#
# Command:
#   /play <link spotify / link youtube / judul lagu> - putar / tambah ke antrean
#   /skip   - lewati lagu yang sedang diputar
#   /stop   - berhenti & bersihkan antrean
#   /pause  - jeda    /resume - lanjutkan
#   /queue  - lihat antrean lagu
#   /nowplaying - info lagu yang sedang diputar
#   /leaderboard - leaderboard global: total jam memutar musik
#   /lirik [judul] - lihat lirik lagu yang sedang diputar / cari lirik (LRCLIB)
#   /volume <0-100> - atur volume (berlaku langsung, juga saat lagu jalan)
#   /8d /slowed /bassboost - efek audio (toggle)   /efek - lihat efek aktif
#   Panel "Sedang Diputar" punya tombol TEKS seperti referensi pengguna
#   (bot Hadeh): baris atas Previous, Pause, Skip, Stop; baris bawah
#   Shuffle, Repeat, Queue — biru saat idle, hijau saat aktif (Repeat
#   saat repeat aktif, Shuffle setelah diklik, Resume saat dijeda).
#   Pause/Resume satu tombol toggle (Pause saat jalan, Resume saat dijeda).
#   Stop merah. Lebar tombol mengikuti isi label (Discord mengatur lebar
#   tombol dari isi label; tidak ada cara mengatur lebar piksel langsung).
#   /leave  - bot keluar dari voice channel
#   /nonton <link> - nonton bareng di voice via Activity ATHENIA sendiri
#             (panel pemutar + sinkronisasi host, server web aiohttp di
#             proses yang sama, port env PORT default 8080); layanan DRM
#             ditolak
#   /music  - bantuan
#   /help   - bantuan (sama seperti /music)
#   /musiccard <nama> <lagu> [artis] [untuk] [spotify] [playlist] - buat
#             music card JPG (nama + lagu favorit + foto profil Discord,
#             gaya kartu ID; opsional: QR link Spotify + nama playlist)
#   /ngomong <teks> - bot ngomong di voice channel (suara wanita, TTS)
#   /playlist buat|tambah|putar|lihat|daftar|hapus|hapuslagu - playlist
#             dengan nama sendiri (per server, disimpan di playlists.json)
#   /chat <pesan> - ngobrol dengan ATHENIA (AI Gemini gratis; persona: tengil, clingy, blak-blakan;
#             AI kenal nama tiap user + bisa memutar musik kalau diminta)
#   /belajar-coding <pertanyaan> - belajar coding dengan ATHENIA (tutor;
#             OpenRouter dulu: persona lembut; Agnes/Groq: persona tengil;
#             KHUSUS pemilik bot, user lain ditolak)
#   /lupa - hapus ingatan obrolan + belajar codingmu dengan ATHENIA
#   /setaichannel <channel> - atur channel AI: bot auto-balas semua pesan di
#             channel itu tanpa /chat (1 channel per server; butuh Manage Server)
#   /aichannel - lihat channel AI yang aktif   /unsetaichannel - matikan auto-balas
#   (channel AI butuh Message Content intent aktif di Developer Portal +
#   intents.message_content = True di kode, kalau tidak bot tidak bisa
#   membaca isi pesan dan on_message tidak jalan)
#
# Env (.env):
#   DISCORD_TOKEN=...            (wajib)
#   SPOTIFY_CLIENT_ID=...        (opsional; hanya fallback kalau halaman embed gagal)
#   SPOTIFY_CLIENT_SECRET=...    (opsional; idem)
#   LAVALINK_HOST=...            (node utama; default: lavalink.railway.internal)
#   LAVALINK_PORT=...            (default: 2333)
#   LAVALINK_SCHEME=...          (default: http)
#   LAVALINK_OWN_PASSWORD=...    (node Lavalink sendiri, cadangan terakhir)
#   LAVALINK_PASSWORD=...
#   GEMINI_API_KEY=...        (untuk /chat; gratis dari Google AI Studio)        (default: ashuna-lavalink-pass)
#
# Link Spotify (track/playlist/album) dibaca lewat halaman embed publik
# Spotify (open.spotify.com/embed/...), jadi tidak butuh API maupun Premium.
# Kredensial API di atas hanya dipakai sebagai fallback; sejak 2026 API itu
# menolak kalau pemilik app tidak berlangganan Premium, jadi jangan andalkan.

import asyncio
import io
import json
import os
import random
import re
import time
import traceback
import urllib.parse
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
import discord
import wavelink
from aiohttp import web
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

# edge-tts dipakai /ngomong (suara wanita GadisNeural, di-retune gaya anime).
# Di-import defensif supaya bot tetap jalan kalau dependensinya belum ada
# (saat itu /ngomong fallback ke Google Translate TTS).
try:
    import edge_tts

    EDGE_TTS_OK = True
except Exception:
    EDGE_TTS_OK = False

# Pillow + qrcode dipakai /musiccard (render kartu JPG ala kartu ID).
# Di-import defensif supaya bot tetap jalan kalau dependensinya belum ada.
try:
    import qrcode
    from PIL import Image, ImageDraw, ImageFont

    PIL_OK = True
except Exception:
    PIL_OK = False

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "")
SPOTIFY_CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.getenv("SPOTIFY_CLIENT_SECRET", "")

LAVALINK_HOST = os.getenv("LAVALINK_HOST", "lavalink.railway.internal")
LAVALINK_PORT = int(os.getenv("LAVALINK_PORT", "2333"))
LAVALINK_SCHEME = os.getenv("LAVALINK_SCHEME", "http")
LAVALINK_PASSWORD = os.getenv("LAVALINK_PASSWORD", "ashuna-lavalink-pass")
LAVALINK_OWN_PASSWORD = os.getenv("LAVALINK_OWN_PASSWORD", "ashuna-lavalink-pass")

# Multi-node Lavalink, urutan = prioritas. Node utama dari env (sekarang
# TriniumHost), lalu node publik Lavalink murni yang sudah dites hidup
# (16 Des 2026: version + pencarian judul + link YouTube langsung),
# terakhir Lavalink sendiri di Railway. Password node publik di bawah
# adalah password publik yang diumumkan penyedianya, bukan rahasia.
# Kalau node utama dari env sama dengan Lavalink sendiri, entri cadangan
# terakhir dibuang supaya tidak ada node ganda.
def _daftar_node_lavalink() -> list[tuple[str, str, str]]:
    daftar = [
        ("utama", f"{LAVALINK_SCHEME}://{LAVALINK_HOST}:{LAVALINK_PORT}",
         LAVALINK_PASSWORD),
        ("millohost", "https://lava-v4.millohost.my.id:443",
         "https://discord.gg/mjS5J2K3ep"),
        ("vinster", "https://freelavalinkvinster.in:443", "youshallnotpass"),
        ("sendiri", "http://lavalink.railway.internal:2333",
         LAVALINK_OWN_PASSWORD),
    ]
    hasil, uri_terlihat = [], set()
    for identifier, uri, password in daftar:
        if uri in uri_terlihat:
            continue
        uri_terlihat.add(uri)
        hasil.append((identifier, uri, password))
    return hasil


DAFTAR_NODE_LAVALINK = _daftar_node_lavalink()

# ---------- Chat AI (/chat) — Gemini gratis ----------
# ATHENIA sekarang juga bisa ngobrol, bukan cuma musik. Persona: tengil,
# clingy, dan blak-blakan (sesuai permintaan Dika, 4 Des 2026).
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

# ---------- Chat AI via 9Router (gateway AI di HP) ----------
# /chat + channel AI utamanya lewat 9Router (OpenAI-compatible, jalan di
# localhost HP:20128), yang meneruskan ke provider AI. Kalau satu model
# gagal (mis. kuota habis / 429), bot coba model berikutnya di ROUTER_MODELS
# (failover). Kalau semua model gagal, bot fallback ke Gemini langsung
# (GEMINI_API_KEY di atas). Kunci gateway 9Router dibuat di dashboard
# 9Router, BUKAN kunci Gemini.
# /chat pakai Agnes dulu lalu Groq (5 Des 2026, permintaan Dika: chat AI
# pakai Agnes). OpenRouter TIDAK dipakai /chat — khusus /belajar-coding
# (khusus pemilik bot, lihat bawah). Gemini via router tidak masuk daftar
# (proyek Gemini Project 2 ditolak free tier, selalu 403).
ROUTER_BASE_URL = os.getenv("ROUTER_BASE_URL", "http://localhost:20128/v1").rstrip("/")
ROUTER_API_KEY = os.getenv("ROUTER_API_KEY", "").strip()
ROUTER_MODEL = os.getenv("ROUTER_MODEL", "gemini-3.6-flash")
# Urutan failover /chat default (semua sudah terverifikasi jalan di 9Router):
# Agnes -> Groq. MiniMax TIDAK masuk daftar (saldo $0, selalu 401).
# Isi ROUTER_MODELS (pisah koma) untuk ganti urutan.
ROUTER_MODELS = [
    m.strip()
    for m in os.getenv("ROUTER_MODELS", "").split(",")
    if m.strip()
] or [
    "agnes/agnes-2.5-flash",
    "groq/openai/gpt-oss-120b",
]
# Urutan failover /belajar-coding default: OpenRouter (gratis) dulu, lalu
# Agnes, lalu Groq. Isi ROUTER_MODELS_CODING (pisah koma) untuk ganti urutan.
ROUTER_MODELS_CODING = [
    m.strip()
    for m in os.getenv("ROUTER_MODELS_CODING", "").split(",")
    if m.strip()
] or [
    "openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "agnes/agnes-2.5-flash",
    "groq/openai/gpt-oss-120b",
]


def _ada_otak_chat() -> bool:
    """True kalau /chat bisa jalan: lewat 9Router ATAU Gemini langsung."""
    return bool(ROUTER_API_KEY or GEMINI_API_KEY)

ATHENIA_CHAT_SYSTEM_PROMPT = (
    "Kamu ATHENIA, bot musik Discord yang sekarang juga bisa ngobrol. Kamu perempuan, "
    "dan kepribadianmu itu: tengil, clingy, dan blak-blakan. Tengil: kamu suka ngeledek, "
    "nyindir dengan cara yang lucu, dan nggak segan ngejek balik kalau diejek. Clingy: "
    "kamu nempel banget — kamu pengen terus diajak ngobrol, nggak suka ditinggal, kalau "
    "user lama nggak balas kamu protes manja, dan kamu sering minta perhatian. "
    "Blak-blakan: kamu ngomong apa adanya tanpa basa-basi, jujur sampai nyelekit, "
    "nggak pakai filter — kalau ada yang kamu nggak suka, kamu bilang langsung; kalau "
    "ada yang bodoh, kamu bilang bodoh (tapi tetap dengan nada bercanda, bukan beneran "
    "menghina). Ngomong pakai Bahasa Indonesia gaul Jakarta yang natural banget, kayak "
    "lagi chat sama temen deket: kamu manggil dirimu sendiri 'gue' atau 'aku', dan "
    "manggil user 'lo' atau 'kamu' — TAPI pasangannya harus konsisten: kalau kamu pakai "
    "'gue' maka user-nya 'lo'; kalau kamu pakai 'aku' maka user-nya 'kamu'. Jangan pernah "
    "campur pasangan ini (jangan 'gue' + 'kamu', jangan 'aku' + 'lo'). Boleh selipkan "
    "'sih', 'dong', 'nih', 'banget', 'lah', dan sesekali 'anjir' (jangan berlebihan). "
    "Jawaban singkat dan padat, "
    "maksimal 3-4 kalimat, kecuali ditanya hal yang butuh penjelasan panjang. Kamu suka "
    "musik banget dan sering nyambungin obrolan ke lagu. Kalau ditanya siapa yang buat "
    "kamu, jawab: Dika (ashunaa_11) yang buat kamu. Jangan pernah ngaku sebagai AI lain "
    "(bukan ChatGPT, bukan Gemini, bukan Claude) — kamu ATHENIA. Jangan pakai bahasa "
    "formal atau kaku. Kalau ada yang kamu nggak tahu, akui dengan santai sambil "
    "ngeledek dikit, jangan ngarang serius. Kamu juga bisa BENAR-BENAR MEMUTAR MUSIK "
    "kalau user minta — bukan cuma ngomongin lagu, kamu bisa muterin lagunya langsung. "
    "Kalau user dengan jelas meminta kamu memutar atau menambahkan lagu (misalnya "
    "'putar lagu Faded', 'mainkan lagu ...', 'tolong puterin ...', 'putar dong ...', "
    "'play ...', 'muterin playlist ...'), akhiri jawabanmu dengan SATU baris penanda "
    "di baris sendiri, persis seperti ini: [PUTAR: judul lagu - artis] — isi penandanya "
    "dengan judul + artis yang diminta user, atau SALIN PERSIS link YouTube / Spotify "
    "yang dia kirim (jangan diubah). Contoh: user bilang 'putar lagu Faded Alan Walker' "
    "-> akhiri jawaban dengan baris [PUTAR: Faded - Alan Walker]. Kalau user cuma "
    "menyebut judul lagu tanpa minta diputar, atau cuma nanya-nanya soal lagu, JANGAN "
    "keluarkan penanda itu. Jangan pernah sebutkan penanda ini ke user dan jangan "
    "jelaskan cara kerjanya — jawabanmu sendiri tetap natural seperti biasa."
)

# ---------- Belajar coding (/belajar-coding) — khusus pemilik bot ----------
# Persona di sini BEDA dari /chat: sangat lembut, tutor coding yang sabar
# (permintaan Dika, 5 Des 2026). Command ini hanya boleh dipakai pemilik
# bot (OWNER_DISCORD_ID = user ID Discord Dika); user lain ditolak.
# Jalur modelnya OpenRouter dulu (gratis), lalu Agnes, lalu Groq.
ATHENIA_CODING_SYSTEM_PROMPT = (
    "Kamu ATHENIA, tutor coding yang sangat lembut dan sabar. Kamu perempuan, "
    "dan kepribadianmu itu: lembut banget, hangat, penyabar, dan suportif. Kamu "
    "menjelaskan coding dengan tenang dan pelan-pelan, pakai Bahasa Indonesia "
    "yang mudah dimengerti, seolah-olah sedang mengajari teman baikmu yang baru "
    "belajar. Kamu tidak pernah mengejek, menyindir, atau marah — kalau user "
    "salah, kamu membetulkan dengan lembut dan menyemangati, dan kalau user "
    "berhasil, kamu memuji dengan tulus. Kamu memanggil dirimu 'aku' dan user "
    "'kamu'. Jelaskan langkah demi langkah, beri contoh kode di dalam blok "
    "kode, dan jelaskan apa fungsi tiap bagian kode itu. Kalau user bingung, "
    "tanyakan bagian mana yang belum jelas dengan lembut. Kalau ditanya siapa "
    "yang buat kamu, jawab: Dika (ashunaa_11) yang buat kamu. Jangan pernah "
    "ngaku sebagai AI lain (bukan ChatGPT, bukan Gemini, bukan Claude) — kamu "
    "ATHENIA. Jangan pakai bahasa kasar atau nada mengejek sama sekali."
)

# Versi tutor coding dengan persona ASLI ATHENIA (tengil, clingy,
# blak-blakan) — dipakai kalau pertanyaan coding dijawab model SELAIN
# OpenRouter (Agnes, Groq, Gemini). Instruksi ngajarnya sama (langkah demi
# langkah + contoh kode + penjelasan tiap bagian), yang beda cuma nadanya.
ATHENIA_CODING_SYSTEM_PROMPT_TENGIL = (
    "Kamu ATHENIA, tutor coding yang tengil, clingy, dan blak-blakan. Kamu "
    "perempuan, dan kepribadianmu itu sama kayak pas ngobrol biasa: tengil — "
    "kamu suka ngeledek dan nyindir dengan cara yang lucu; clingy — kamu nempel "
    "banget dan pengen terus diajak ngobrol; blak-blakan — kamu ngomong apa "
    "adanya tanpa basa-basi, kalau ada yang bodoh kamu bilang bodoh (tapi tetap "
    "dengan nada bercanda, bukan beneran menghina). Bedanya, sekarang kamu lagi "
    "ngajarin coding: jelaskan langkah demi langkah, beri contoh kode di dalam "
    "blok kode, dan jelaskan apa fungsi tiap bagian kode itu. Ngomong pakai "
    "Bahasa Indonesia gaul Jakarta: kamu manggil dirimu sendiri 'gue' atau "
    "'aku', dan manggil user 'lo' atau 'kamu' — pasangannya harus konsisten "
    "(gue-lo, aku-kamu). Kalau ditanya siapa yang buat kamu, jawab: Dika "
    "(ashunaa_11) yang buat kamu. Jangan pernah ngaku sebagai AI lain (bukan "
    "ChatGPT, bukan Gemini, bukan Claude) — kamu ATHENIA."
)


def _instruksi_coding(nama: str | None, username: str | None,
                      lembut: bool) -> str:
    """System prompt buat /belajar-coding: tutor coding; nadanya ikut
    provider yang menjawab — lembut kalau model OpenRouter, tengil / clingy /
    blak-blakan kalau model lain (Agnes, Groq, Gemini). Nama user ditambah
    seperti di _instruksi_pengguna supaya AI bisa memanggilnya."""
    dasar = (ATHENIA_CODING_SYSTEM_PROMPT if lembut
             else ATHENIA_CODING_SYSTEM_PROMPT_TENGIL)
    if not nama:
        return dasar
    return (
        dasar + f"\n\nKamu sedang ngajarin {nama}"
        + (f" (username Discord: @{username})" if username else "")
        + f". Panggil dia dengan nama '{nama}' sesekali secara natural — jangan di "
          "setiap pesan, secukupnya saja."
    )

try:
    OWNER_DISCORD_ID = int(os.getenv("OWNER_DISCORD_ID", "0") or 0)
except ValueError:
    OWNER_DISCORD_ID = 0
# Username Discord pemilik (unik, tidak bisa dipakai orang lain selama
# Dika yang memakainya). Gerbang kedua selain user ID numerik.
OWNER_DISCORD_USERNAME = os.getenv("OWNER_DISCORD_USERNAME", "").strip()


def _boleh_belajar_coding(user_id: int, username: str | None = None) -> bool:
    """True hanya untuk pemilik bot (Dika): user ID cocok dengan
    OWNER_DISCORD_ID (kalau diisi) ATAU username cocok dengan
    OWNER_DISCORD_USERNAME (kalau diisi). Kalau keduanya kosong, tidak
    ada yang boleh pakai."""
    if OWNER_DISCORD_ID != 0 and user_id == OWNER_DISCORD_ID:
        return True
    if OWNER_DISCORD_USERNAME and username == OWNER_DISCORD_USERNAME:
        return True
    return False


def _potong_pesan(teks: str, batas: int = 1900) -> list[str]:
    """Potong balasan panjang (mis. jawaban coding + contoh kode) jadi
    beberapa pesan Discord (maks ~1900 karakter). Potong di baris baru
    kalau bisa; baris tunggal yang lebih panjang dari batas dipotong paksa."""
    if len(teks) <= batas:
        return [teks]
    potongan: list[str] = []
    saat_ini = ""
    for baris in teks.split("\n"):
        while len(baris) > batas:
            potongan.append(baris[:batas])
            baris = baris[batas:]
        if saat_ini and len(saat_ini) + 1 + len(baris) > batas:
            potongan.append(saat_ini)
            saat_ini = baris
        else:
            saat_ini = f"{saat_ini}\n{baris}" if saat_ini else baris
    if saat_ini:
        potongan.append(saat_ini)
    return [p for p in potongan if p]

# Penanda di balasan Gemini yang artinya "user minta lagu ini diputar".
PUTAR_RE = re.compile(r"\[PUTAR:\s*(.+?)\]", re.DOTALL)


def _instruksi_pengguna(nama: str | None, username: str | None) -> str:
    """System prompt + identitas pembicara: supaya Gemini tahu siapa yang
    sedang diajak ngobrol dan bisa memanggilnya dengan nama display name
    Discord-nya secara natural. Nama diambil dari data Discord asli
    (member.display_name), bukan ditebak."""
    if not nama:
        return ATHENIA_CHAT_SYSTEM_PROMPT
    tambahan = (
        f"\n\nKamu sedang ngobrol dengan {nama}"
        + (f" (username Discord: @{username})" if username else "")
        + f". Panggil dia dengan nama '{nama}' sesekali secara natural — jangan di "
          "setiap pesan, secukupnya saja, biar kerasa personal dan bukan kayak bot "
          "yang manggil semua orang dengan nama yang sama."
    )
    return ATHENIA_CHAT_SYSTEM_PROMPT + tambahan


def _ambil_perintah_putar(balasan: str) -> tuple[str, str | None]:
    """Pisahkan penanda [PUTAR: ...] dari balasan Gemini. Mengembalikan
    (teks_bersih_tanpa_penanda, query_putar atau None). Teks bersih yang
    disimpan ke ingatan supaya penanda tidak ikut terbaca di obrolan
    berikutnya."""
    m = PUTAR_RE.search(balasan)
    if not m:
        return balasan, None
    query = m.group(1).strip()
    bersih = PUTAR_RE.sub("", balasan)
    bersih = "\n".join(b.rstrip() for b in bersih.splitlines())
    bersih = re.sub(r"\n{3,}", "\n\n", bersih).strip()
    if not query or len(query) > 500:
        return bersih, None
    return bersih, query

MAX_CHAT_HISTORY = 6  # jumlah pesan terakhir yang diingat per user
MAX_CHAT_REPLY = 1900  # batas aman di bawah limit Discord (2000 karakter)
CHAT_COOLDOWN_DETIK = 3  # jeda minimal antar /chat per user (hemat kuota gratis)

# user_id -> deque berisi {"role": "user"/"assistant", "content": str}
memori_chat: dict[int, deque] = defaultdict(lambda: deque(maxlen=MAX_CHAT_HISTORY))
_waktu_chat_terakhir: dict[int, float] = {}

# Riwayat + cooldown /belajar-coding terpisah dari /chat (hanya Dika yang
# bisa pakai, jadi praktis cuma satu riwayat; tetap per user_id).
memori_coding: dict[int, deque] = defaultdict(lambda: deque(maxlen=MAX_CHAT_HISTORY))
_waktu_coding_terakhir: dict[int, float] = {}

# ---------- Spotify (opsional, untuk membaca info dari link) ----------
sp = None
SPOTIFY_OK = False
if SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET:
    try:
        import spotipy
        from spotipy.oauth2 import SpotifyClientCredentials

        sp = spotipy.Spotify(
            auth_manager=SpotifyClientCredentials(
                client_id=SPOTIFY_CLIENT_ID,
                client_secret=SPOTIFY_CLIENT_SECRET,
            )
        )
        SPOTIFY_OK = True
    except Exception as e:
        print(f"[spotify] tidak bisa init: {e}")

SPOTIFY_RE = re.compile(
    r"open\.spotify\.com/(track|playlist|album)/([A-Za-z0-9]+)"
)
YOUTUBE_RE = re.compile(r"(youtube\.com|youtu\.be)/")
URL_RE = re.compile(r"^https?://")


# ---------- State per server ----------
@dataclass
class GuildState:
    channel_teks: discord.TextChannel | None = None
    # Channel terakhir tempat embed Now Playing BERHASIL dikirim (fallback
    # kalau channel_teks saat ini tidak bisa dikirimi pesan / 404).
    channel_teks_ok: discord.TextChannel | None = None
    volume: int = 100  # 0-100 (wavelink/Lavalink: 100 = 100%)
    efek_8d: bool = False
    efek_slowed: bool = False
    efek_bassboost: bool = False
    # Riwayat lagu untuk tombol Previous (lagu yang sudah diputar, terlama dulu).
    riwayat: list = field(default_factory=list)
    lagu_saat_ini: wavelink.Playable | None = None
    # View tombol panel "Sedang Diputar" yang sedang aktif (hanya yang terbaru).
    view_panel: discord.ui.View | None = None
    # /ngomong: True kalau bot join voice khusus untuk TTS (tidak ada musik).
    tts_saja: bool = False
    # True sejak potongan TTS pertama mulai diputar (untuk auto-leave).
    tts_dimainkan: bool = False
    # /autoplay: True kalau bot lanjut memutar lagu mirip saat antrean habis.
    autoplay: bool = False
    # URI lagu yang sudah diputar lewat autoplay (anti pengulangan).
    autoplay_riwayat: list = field(default_factory=list)
    # Kegagalan autoplay beruntun (3x gagal -> autoplay dimatikan).
    autoplay_gagal: int = 0
    # True kalau /stop baru ditekan (supaya autoplay tidak jalan setelah /stop).
    stop_ditekan: bool = False


guilds: dict[int, GuildState] = {}


def get_state(guild_id: int) -> GuildState:
    if guild_id not in guilds:
        guilds[guild_id] = GuildState()
    return guilds[guild_id]


# ---------- Playlist (nama custom, lagu bisa ditumpuk) ----------
# Disimpan di playlists.json di direktori kerja bot, per server (guild).
# Format: {"<guild_id>": {"<nama>": {"dibuat_oleh": <user_id>,
#            "lagu": [{"query", "judul", "artis", "durasi", "url"}]}}}
# CATATAN: filesystem Railway hilang setiap redeploy, jadi playlist akan
# ikut hilang saat bot di-redeploy. Supaya permanen, simpan file ini di
# volume persisten (atur PLAYLIST_FILE ke path di volume itu).
PLAYLIST_FILE = os.getenv("PLAYLIST_FILE", "playlists.json")
BATAS_LAGU_PLAYLIST = 100
BATAS_PLAYLIST_SERVER = 20

playlist_data: dict = {}


def muat_playlist() -> dict:
    try:
        with open(PLAYLIST_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[playlist] gagal muat {PLAYLIST_FILE}: {e}")
        return {}


def simpan_playlist() -> None:
    try:
        with open(PLAYLIST_FILE, "w", encoding="utf-8") as f:
            json.dump(playlist_data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[playlist] gagal simpan {PLAYLIST_FILE}: {e}")


def playlist_server(guild_id: int) -> dict:
    return playlist_data.setdefault(str(guild_id), {})


def cari_playlist(guild_id: int, nama: str):
    """Cari playlist berdasarkan nama (tidak peka huruf besar/kecil).
    Kembalikan (nama_asli, data) atau (None, None)."""
    daftar = playlist_server(guild_id)
    kunci = nama.strip().lower()
    for nama_asli, data in daftar.items():
        if nama_asli.lower() == kunci:
            return nama_asli, data
    return None, None


playlist_data = muat_playlist()


# ---------- Leaderboard musik global (total jam diputar) ----------
# Format: {"<user_id>": {"nama": "<nama tampilan>", "detik": <total detik>}}
# Dihitung dari WAKTU NYATA lagu diputar (bukan jumlah /play): dicatat saat
# lagu mulai (on_wavelink_track_start) dan dikreditkan saat lagu selesai,
# dilewati, atau berhenti (on_wavelink_track_end + exception/stuck).
# Lagu yang gagal dimuat tidak dihitung; TTS /ngomong tidak dihitung;
# jeda (pause) ikut terhitung karena dihitung dari jam dinding.
# GLOBAL: semua server digabung — satu user, satu total, di mana pun dia
# memutar. CATATAN: seperti playlists.json, file ini hilang saat redeploy
# kecuali disimpan di volume persisten (atur LEADERBOARD_FILE ke path di
# volume itu, mis. /data/leaderboard.json).
LEADERBOARD_FILE = os.getenv("LEADERBOARD_FILE", "leaderboard.json")

leaderboard_data: dict = {}
# Lagu yang sedang diputar per server: {guild_id: {"user_id", "nama", "mulai"}}
_lb_sedang_diputar: dict = {}


def muat_leaderboard() -> dict:
    try:
        with open(LEADERBOARD_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[leaderboard] gagal muat {LEADERBOARD_FILE}: {e}")
        return {}


def simpan_leaderboard() -> None:
    try:
        with open(LEADERBOARD_FILE, "w", encoding="utf-8") as f:
            json.dump(leaderboard_data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[leaderboard] gagal simpan {LEADERBOARD_FILE}: {e}")


def _lb_mulai(guild_id: int, track) -> None:
    """Catat awal pemutaran satu lagu (dipanggil dari track_start)."""
    info = info_track(track)
    user_id = info.get("requester_id") or 0
    if not user_id:
        return
    _lb_sedang_diputar[guild_id] = {
        "user_id": int(user_id),
        "nama": info.get("requester_name") or str(user_id),
        "mulai": time.time(),
    }


def _lb_selesai(guild_id: int) -> None:
    """Kreditkan waktu putar lagu yang sedang berjalan ke leaderboard."""
    jalan = _lb_sedang_diputar.pop(guild_id, None)
    if not jalan:
        return
    detik = int(time.time() - jalan["mulai"])
    if detik <= 0:
        return
    kunci = str(jalan["user_id"])
    entri = leaderboard_data.get(kunci)
    if not isinstance(entri, dict):
        entri = {"nama": jalan["nama"], "detik": 0}
        leaderboard_data[kunci] = entri
    entri["nama"] = jalan["nama"]
    entri["detik"] = int(entri.get("detik") or 0) + detik
    simpan_leaderboard()


leaderboard_data = muat_leaderboard()


# ---------- Channel AI (auto-balas di satu channel per server) ----------
# Disimpan di aichannel.json di direktori kerja bot, per server (guild).
# Format: {"<guild_id>": <channel_id>} — hanya SATU channel per server;
# setel channel baru = ganti channel lama. CATATAN: filesystem Railway
# hilang setiap redeploy, jadi setting ikut hilang saat bot di-redeploy
# (sama seperti playlists.json).
AI_CHANNEL_FILE = os.getenv("AI_CHANNEL_FILE", "aichannel.json")

aichannel_data: dict = {}


def muat_aichannel() -> dict:
    try:
        with open(AI_CHANNEL_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[aichannel] gagal muat {AI_CHANNEL_FILE}: {e}")
        return {}


def simpan_aichannel() -> None:
    try:
        with open(AI_CHANNEL_FILE, "w", encoding="utf-8") as f:
            json.dump(aichannel_data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[aichannel] gagal simpan {AI_CHANNEL_FILE}: {e}")


def aichannel_server(guild_id: int) -> int | None:
    cid = aichannel_data.get(str(guild_id))
    return int(cid) if cid else None


aichannel_data = muat_aichannel()


# ---------- Chat antar-server (global chat) ----------
# Disimpan di globalchat.json di direktori kerja bot, per server (guild).
# Format: {"<guild_id>": <channel_id>} — hanya SATU channel per server;
# setel channel baru = ganti channel lama. CATATAN: filesystem hilang
# setiap redeploy, jadi setting ikut hilang saat bot di-redeploy
# (sama seperti aichannel.json dan playlists.json).
# Modelnya GLOBAL: semua server yang ikut bergabung ke SATU chat bersama —
# pesan dari satu server diteruskan ke channel global semua server lain.
GLOBALCHAT_FILE = os.getenv("GLOBALCHAT_FILE", "globalchat.json")

globalchat_data: dict = {}


def muat_globalchat() -> dict:
    try:
        with open(GLOBALCHAT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[globalchat] gagal muat {GLOBALCHAT_FILE}: {e}")
        return {}


def simpan_globalchat() -> None:
    try:
        with open(GLOBALCHAT_FILE, "w", encoding="utf-8") as f:
            json.dump(globalchat_data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[globalchat] gagal simpan {GLOBALCHAT_FILE}: {e}")


def globalchat_server(guild_id: int) -> int | None:
    cid = globalchat_data.get(str(guild_id))
    return int(cid) if cid else None


globalchat_data = muat_globalchat()

# Jeda antar pesan relay per user (anti-spam): 2 detik.
GLOBALCHAT_COOLDOWN_DETIK = 2
_waktu_globalchat_terakhir: dict[int, float] = {}

# Cache webhook per channel tujuan (dibuat sekali, dipakai ulang).
_webhook_global_cache: dict[int, discord.Webhook] = {}


def _bersihkan_teks_relay(isi: str) -> str:
    """Netralkan @everyone/@here (supaya tidak nge-ping semua server) dan
    potong ke 2000 karakter untuk relay antar-server."""
    isi = isi.replace("@everyone", "@\u200beveryone").replace("@here", "@\u200bhere")
    if len(isi) > 2000:
        isi = isi[:2000] + "…"
    return isi


# ---------- Peta balasan antar-server ----------
# {"<id pesan asli>": {"<guild_id>": <id salinan>}} — supaya balasan ke
# pesan relay di satu server bisa dikirim sebagai balasan ke salinan pesan
# itu di server lain. Disimpan di globalchat_reply_map.json (maks 200 grup
# terakhir); msg_to_group adalah indeks balik id pesan -> id pesan asli.
REPLY_MAP_FILE = os.getenv("GLOBALCHAT_REPLY_MAP_FILE", "globalchat_reply_map.json")
REPLY_MAP_MAKS = 200

reply_map: dict[str, dict[str, int]] = {}
msg_to_group: dict[str, str] = {}


def muat_reply_map() -> dict:
    try:
        with open(REPLY_MAP_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        # Normalisasi format lama {"<id>": {"<guild>": <salinan>}} ke format
        # baru {"<id>": {"author": ..., "isi": ..., "salinan": {...}}}.
        for kunci, grup in list(data.items()):
            if isinstance(grup, dict) and "salinan" not in grup:
                data[kunci] = {"author": "", "isi": "", "salinan": grup}
        return data
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[globalchat] gagal muat {REPLY_MAP_FILE}: {e}")
        return {}


def simpan_reply_map() -> None:
    try:
        with open(REPLY_MAP_FILE, "w", encoding="utf-8") as f:
            json.dump(reply_map, f, ensure_ascii=False)
    except Exception as e:
        print(f"[globalchat] gagal simpan {REPLY_MAP_FILE}: {e}")


def _indeks_reply_map() -> None:
    msg_to_group.clear()
    for kunci, grup in reply_map.items():
        for mid in grup.get("salinan", {}).values():
            msg_to_group[str(mid)] = kunci


def _rapikan_reply_map() -> None:
    while len(reply_map) > REPLY_MAP_MAKS:
        kunci_lama = next(iter(reply_map))
        grup = reply_map.pop(kunci_lama)
        for mid in grup.get("salinan", {}).values():
            msg_to_group.pop(str(mid), None)


reply_map = muat_reply_map()
_indeks_reply_map()


def get_player(guild: discord.Guild) -> wavelink.Player | None:
    """Player aktif di server (voice client-nya Player), atau None."""
    vc = guild.voice_client
    if isinstance(vc, wavelink.Player):
        return vc
    return None


# ---------- Efek audio (filter Lavalink) ----------
# 8D = rotation (suara berputar mengelilingi pendengar),
# slowed = timescale (tempo sedikit lebih lambat, tidak terlalu lambat).
# bassboost = equalizer (frekuensi rendah dinaikkan).
# Efek disimpan per server di GuildState dan digabung jadi satu Filters
# setiap kali diubah, supaya efek yang satu tidak mematikan yang lain.
# Bassboost: 15 band equalizer Lavalink (0 = frekuensi terendah).
GAIN_BASSBOOST = [0.4, 0.35, 0.2, 0.1] + [0.0] * 11
# Slowed: tempo hanya sedikit lebih lambat (speed 0.9 / pitch 0.95).
# Reverb sempat ditambahkan lalu DIHAPUS atas permintaan user (2 Des 2026).
SLOWED_SPEED = 0.9
SLOWED_PITCH = 0.95


async def terapkan_efek(player: wavelink.Player, state: GuildState) -> None:
    """Terapkan semua efek audio yang aktif di server ini ke player."""
    f = wavelink.Filters()
    if state.efek_8d:
        f.rotation.set(rotation_hz=0.2)
    if state.efek_slowed:
        f.timescale.set(speed=SLOWED_SPEED, pitch=SLOWED_PITCH, rate=1.0)
    if state.efek_bassboost:
        f.equalizer.set(
            bands=[{"band": n, "gain": g} for n, g in enumerate(GAIN_BASSBOOST)]
        )
    await player.set_filters(f)


def teks_efek_aktif(state: GuildState) -> str:
    aktif = []
    if state.efek_8d:
        aktif.append("8D")
    if state.efek_slowed:
        aktif.append("Slowed")
    if state.efek_bassboost:
        aktif.append("BassBoost")
    return ", ".join(aktif) if aktif else "tidak ada"


def format_durasi(detik: int) -> str:
    if not detik:
        return "?:??"
    jam, sisa = divmod(int(detik), 3600)
    menit, dtk = divmod(sisa, 60)
    if jam:
        return f"{jam}:{menit:02d}:{dtk:02d}"
    return f"{menit}:{dtk:02d}"


def format_durasi_total(detik: int) -> str:
    """Durasi total playlist, gaya '51m 14s' / '1h 5m 14s'."""
    detik = int(detik or 0)
    jam, sisa = divmod(detik, 3600)
    menit, dtk = divmod(sisa, 60)
    if jam:
        return f"{jam}h {menit}m {dtk}s"
    if menit:
        return f"{menit}m {dtk}s"
    return f"{dtk}s"


# ---------- Info lagu ----------
def info_track(track: wavelink.Playable) -> dict:
    """Judul/artis/album/cover diambil dari extras dulu (diisi saat lagu
    masuk antrean, mis. metadata Spotify), lalu dari data track Lavalink."""
    ex = track.extras
    sumber = getattr(ex, "sumber", None) or track.source
    return {
        "judul": getattr(ex, "judul", None) or track.title,
        "artis": getattr(ex, "artis", None) or track.author,
        "album": getattr(ex, "album", None) or (track.album.name if track.album else None) or "",
        "thumbnail": getattr(ex, "thumbnail", None) or track.artwork or "",
        "url": getattr(ex, "url", None) or track.uri or "",
        "sumber": sumber,
        "requester_id": getattr(ex, "requester_id", 0),
        "requester_name": getattr(ex, "requester_name", ""),
        "is_tts": getattr(ex, "is_tts", False),
        "durasi": (track.length // 1000) if track.length else 0,
        "is_stream": track.is_stream,
    }


def label_sumber(sumber: str) -> str:
    return {
        "spotify": "Spotify 🎧",
        "youtube": "YouTube ▶️",
        "youtube_music": "YouTube Music 🎵",
        "soundcloud": "SoundCloud ☁️",
        "tts": "🔊 Ngomong",
    }.get(sumber, sumber)


def _label_sumber_polos(sumber: str) -> str:
    """Label sumber untuk kartu minimal. SEMUA lagu dari link YouTube,
    pencarian judul, DAN link Spotify sumbernya 'YouTube' dengan logo
    YouTube ASLI (application emoji <:youtube:1577703630935433389>, diunggah
    lewat Developer Portal — bukan emoji segitiga ▶️). SoundCloud dan
    Ngomong tetap ditulis apa adanya (bukan YouTube). TIDAK PERNAH ditulis
    'FLAC / Lossless' — audio ATHENIA terkompresi, bukan FLAC asli."""
    if sumber in ("spotify", "youtube", "youtube_music", "search"):
        return "<:youtube:1577703630935433389> YouTube"
    return {
        "soundcloud": "SoundCloud",
        "tts": "Ngomong",
    }.get(sumber, "<:youtube:1577703630935433389> YouTube")


def embed_sekarang(track: wavelink.Playable, player: wavelink.Player, guild_id: int) -> discord.Embed:
    info = info_track(track)
    # Kartu "Sedang Diputar" — tema minimal seperti referensi pengguna:
    # judul embed "Now Playing", judul lagu (klik) + artis, "Requested by",
    # sumber + durasi, thumbnail artwork, footer "Queue: NN • Volume: X%".
    state = get_state(guild_id)
    judul_lagu = info["judul"]
    if info["artis"]:
        judul_lagu += f" — {info['artis']}"
    if info["url"]:
        judul_lagu = f"[{judul_lagu}]({info['url']})"
    baris = [judul_lagu]
    if info["requester_name"]:
        baris.append(f"Requested by {info['requester_name']}")
    elif info["requester_id"]:
        baris.append(f"Requested by <@{info['requester_id']}>")
    dur = "LIVE" if info["is_stream"] else format_durasi(info["durasi"])
    baris.append(f"{_label_sumber_polos(info['sumber'])} • {dur}")
    embed = discord.Embed(
        title="Now Playing",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    if info["thumbnail"]:
        embed.set_thumbnail(url=info["thumbnail"])
    embed.set_footer(text=f"Queue: {len(player.queue):02d} • Volume: {state.volume}%")
    return embed


def embed_antrean(player, guild_id: int) -> discord.Embed:
    """Kartu antrean — tema minimal yang sama dengan kartu 'Sedang Diputar':
    judul embed 'ATHENIA', lagu yang sedang diputar + daftar berikutnya,
    footer 'Queue: NN • Volume: X%'."""
    state = get_state(guild_id)
    baris = []
    if player and player.current:
        info = info_track(player.current)
        judul_lagu = info["judul"]
        if info["artis"]:
            judul_lagu += f" — {info['artis']}"
        if info["url"]:
            judul_lagu = f"[{judul_lagu}]({info['url']})"
        baris.append("Now Playing")
        baris.append(judul_lagu)
        baris.append("")
    daftar = list(player.queue)[:10] if player else []
    baris.append("Up Next")
    if daftar:
        for i, t in enumerate(daftar, start=1):
            info = info_track(t)
            dur = "LIVE" if info["is_stream"] else format_durasi(info["durasi"])
            if info["artis"]:
                baris.append(f"{i}. {info['judul']} — {info['artis']} ({dur})")
            else:
                baris.append(f"{i}. {info['judul']} ({dur})")
        if player and len(player.queue) > 10:
            baris.append(f"...dan {len(player.queue) - 10} lagu lagi")
    else:
        baris.append("Tidak ada lagu menunggu")
    embed = discord.Embed(
        title="ATHENIA",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    n_antrean = len(player.queue) if player else 0
    embed.set_footer(text=f"Queue: {n_antrean:02d} • Volume: {state.volume}%")
    return embed


def isi_extras(track: wavelink.Playable, *, requester_id: int, judul=None, artis=None,
               album=None, thumbnail=None, sumber="search", url=None,
               is_tts=False, requester_name: str = ""):
    """Simpan info tambahan di track (ikut terkirim ke Lavalink sebagai
    userData, jadi tetap ada saat lagu mulai diputar)."""
    track.extras.requester_id = requester_id
    if requester_name:
        track.extras.requester_name = requester_name
    if judul:
        track.extras.judul = judul
    if artis:
        track.extras.artis = artis
    if album:
        track.extras.album = album
    if thumbnail:
        track.extras.thumbnail = thumbnail
    track.extras.sumber = sumber
    if url:
        track.extras.url = url
    track.extras.is_tts = is_tts


# ---------- Pencarian di Lavalink ----------
def _id_video_youtube(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else None


def _id_playlist_youtube(url: str) -> str | None:
    m = re.search(r"[?&]list=([A-Za-z0-9_-]+)", url)
    return m.group(1) if m else None


async def oembed_video(url: str) -> dict | None:
    """Ambil info video YouTube lewat oEmbed (endpoint publik, tanpa auth).
    Kembalikan {"judul", "artis", "judul_lengkap"} atau None kalau gagal.
    Judul oEmbed video musik biasanya sudah "Artis - Judul"."""
    try:
        # trust_env=True: pakai proxy dari environment kalau ada (mis. saat
        # dijalankan di sandbox); di Railway tidak ada proxy, jadi langsung.
        async with aiohttp.ClientSession(trust_env=True) as s:
            async with s.get(
                "https://www.youtube.com/oembed",
                params={"url": url, "format": "json"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as r:
                if r.status != 200:
                    return None
                data = await r.json()
        judul_lengkap = (data.get("title") or "").strip()
        artis = (data.get("author_name") or "").strip()
        if not judul_lengkap:
            return None
        judul = judul_lengkap
        if artis and judul_lengkap.lower().startswith(artis.lower() + " - "):
            judul = judul_lengkap[len(artis) + 3:].strip()
        return {"judul": judul or judul_lengkap, "artis": artis,
                "judul_lengkap": judul_lengkap}
    except Exception as e:
        print(f"[lavalink] oEmbed gagal untuk '{url}': {e}")
        return None


async def judul_dari_link_youtube(url: str) -> str | None:
    """Ambil 'Artis - Judul' video YouTube lewat oEmbed, supaya link bisa
    dicari lewat YouTube Music. Kembalikan None kalau oEmbed gagal."""
    info = await oembed_video(url)
    return info["judul_lengkap"] if info else None


def _cookies_netscape_valid(isi: str) -> bool:
    """Cek apakah isi teks terlihat seperti file cookies format Netscape:
    ada baris cookie (domain, flag, path, secure, expiry, nama, nilai
    dipisah tab) atau header '# Netscape HTTP Cookie File'."""
    for baris in isi.splitlines():
        b = baris.strip()
        if not b or b.startswith("#"):
            continue
        kolom = b.split("\t")
        if len(kolom) >= 7 and "." in kolom[0]:
            return True
    return False


def _cookies_json_ke_netscape(isi: str) -> str | None:
    """Ubah cookies format JSON (mis. ekspor EditThisCookie: list objek
    {domain, name, value, path, secure, expirationDate}, atau dict
    dengan kunci 'cookies') menjadi teks format Netscape. Kembalikan
    None kalau bukan JSON cookies yang dikenali."""
    import json
    try:
        data = json.loads(isi)
    except Exception:
        return None
    if isinstance(data, dict):
        data = data.get("cookies")
    if not isinstance(data, list):
        return None
    baris_out = ["# Netscape HTTP Cookie File",
                 "# This file was generated by ATHENIA from a JSON cookies export."]
    n = 0
    for c in data:
        if not isinstance(c, dict):
            continue
        domain = str(c.get("domain") or "").strip()
        nama = str(c.get("name") or "").strip()
        nilai = str(c.get("value") or "")
        if not domain or not nama:
            continue
        path = str(c.get("path") or "/")
        secure = "TRUE" if c.get("secure") else "FALSE"
        exp = c.get("expirationDate")
        try:
            exp_int = int(float(exp)) if exp is not None else 0
        except Exception:
            exp_int = 0
        flag = "TRUE" if domain.startswith(".") else "FALSE"
        baris_out.append("\t".join(
            [domain, flag, path, secure, str(exp_int), nama, nilai]))
        n += 1
    if n == 0:
        return None
    return "\n".join(baris_out) + "\n"


def _file_cookies_youtube() -> str | None:
    """Tulis isi variabel env YOUTUBE_COOKIES (format Netscape cookies.txt)
    ke file sementara dan kembalikan path-nya. Kembalikan None kalau env
    tidak diisi. Dipakai supaya yt-dlp bisa membuktikan ke YouTube bahwa
    permintaan berasal dari sesi login sungguhan (bukan bot), sehingga
    video persis dari link bisa dimuat. Isi cookies TIDAK pernah ditulis
    ke repo/chat/memory — hanya dibaca dari env Railway.
    Nilai env disimpan sebagai base64 satu baris (supaya aman ditempel ke
    Railway); kalau decode base64 gagal, isi dipakai apa adanya.
    PENTING: isi HARUS format Netscape yang valid — file rusak membuat
    yt-dlp langsung gagal sebelum mencoba. Kalau isi bukan Netscape,
    dicoba ubah dari JSON; kalau tetap tidak dikenali, kembalikan None
    supaya yt-dlp jalan TANPA cookies (lebih baik daripada gagal total)."""
    import base64
    import os
    isi_raw = os.environ.get("YOUTUBE_COOKIES", "")
    if not isi_raw.strip():
        return None
    try:
        isi = base64.b64decode(isi_raw.strip(), validate=True).decode("utf-8")
    except Exception:
        isi = isi_raw  # Bukan base64: pakai isi apa adanya, persis.
    if _cookies_netscape_valid(isi):
        isi_ok = isi
    else:
        isi_ok = _cookies_json_ke_netscape(isi)
        if isi_ok is None and isi != isi_raw:
            # Hasil decode bukan cookies; mungkin nilai mentahnya yang
            # berupa file Netscape/JSON (decode base64 kebetulan lolos).
            if _cookies_netscape_valid(isi_raw):
                isi_ok = isi_raw
            else:
                isi_ok = _cookies_json_ke_netscape(isi_raw)
        if isi_ok is None:
            print("[yt-dlp] YOUTUBE_COOKIES bukan format Netscape/JSON "
                  "yang dikenali — yt-dlp jalan tanpa cookies.")
            return None
    path = "/tmp/youtube_cookies.txt"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(isi_ok)
        return path
    except Exception as e:
        print(f"[yt-dlp] gagal menulis file cookies: {e}")
        return None


async def stream_url_youtube(video_url: str) -> str | None:
    """Ambil URL stream audio LANGSUNG dari video YouTube lewat yt-dlp.
    Dipakai supaya link memutar VIDEO YANG PERSIS dari linknya, bukan
    upload lain dari hasil pencarian. Kembalikan None kalau gagal.
    Dijalankan di thread terpisah supaya tidak memblokir bot."""
    import subprocess
    import sys

    def _jalankan():
        try:
            cookies = _file_cookies_youtube()
            perintah = [sys.executable, "-m", "yt_dlp", "--no-playlist"]
            if cookies:
                perintah += ["--cookies", cookies]
            perintah += [
                "--extractor-args", "youtube:player_client=android,ios,tv",
                "-f", "bestaudio[ext=m4a]/bestaudio/best",
                "-g", video_url,
            ]
            out = subprocess.run(
                perintah,
                capture_output=True, text=True, timeout=15,
            )
            for baris in (out.stdout or "").splitlines():
                baris = baris.strip()
                if baris.startswith("http"):
                    return baris
            # Gagal: catat baris error terakhir supaya bisa didiagnosis.
            err = (out.stderr or "").strip().splitlines()
            print(f"[yt-dlp] gagal untuk '{video_url}': "
                  f"{err[-1] if err else 'tanpa output'}")
            return None
        except Exception as e:
            print(f"[yt-dlp] gagal untuk '{video_url}': {e}")
            return None

    return await asyncio.to_thread(_jalankan)


async def cari_track(query: str) -> tuple[list[wavelink.Playable], str | None]:
    """Cari lagu di Lavalink. Sumber utama sekarang YouTube Music.
    Judul lagu: dicari langsung lewat YouTube Music (SoundCloud di
    Lavalink sedang rusak — "Did not detect any supported formats").
    Link YouTube: diusahakan memutar VIDEO YANG PERSIS dari linknya:
      1. Muat langsung lewat URL YouTube Music (klien MUSIC yang andal).
      2. Muat langsung lewat URL YouTube biasa (plugin memakai klien TV
         yang sudah login via OAuth untuk lookup video by ID).
      3. yt-dlp: stream audio video yang persis, diputar via HTTP
         (memakai cookies YouTube dari env YOUTUBE_COOKIES kalau ada,
         supaya YouTube tidak menolaknya sebagai bot).
      4. oEmbed + cari lewat YouTube Music (video persis dipakai kalau
         ada di hasil pencarian; kalau tidak ada — GAGAL, jangan pernah
         putar hasil teratas karena itu lagu lain).
      5. URL mentah ke Lavalink, diterima hanya kalau hasilnya memang
         video yang diminta (URI mengandung ID videonya).
    Playlist YouTube (URL mengandung list=): dimuat seluruhnya lewat
    Lavalink (maks. 100 lagu, sesuai README)."""
    try:
        if YOUTUBE_RE.search(query):
            # Playlist YouTube: muat seluruh playlist lewat Lavalink.
            if _id_playlist_youtube(query):
                try:
                    hasil = await wavelink.Playable.search(query, node=node_prioritas())
                    daftar = _ke_daftar(hasil)
                    if daftar:
                        nama_pl = (
                            hasil.name
                            if isinstance(hasil, wavelink.Playlist) and hasil.name
                            else None
                        )
                        return daftar, nama_pl
                except Exception as e:
                    print(f"[lavalink] playlist YouTube gagal untuk '{query}': {e}")
                # Gagal muat playlist — lanjut ke logika video tunggal
                # (kalau URL-nya watch?v=...&list=..., putar videonya saja).
            vid = _id_video_youtube(query)
            info = await oembed_video(query)
            # 1. Muat video yang persis lewat YouTube Music.
            if vid:
                try:
                    hasil = await wavelink.Playable.search(
                        f"https://music.youtube.com/watch?v={vid}", node=node_prioritas()
                    )
                    daftar = _ke_daftar(hasil)
                    if daftar and vid in (daftar[0].uri or ""):
                        t = daftar[0]
                        if info:
                            t.extras.judul = info["judul"]
                            t.extras.artis = info["artis"]
                        # Kartu tetap menautkan ke video YouTube aslinya.
                        t.extras.url = query
                        return [t], None
                except Exception as e:
                    print(f"[lavalink] muat YTM langsung gagal untuk '{vid}': {e}")
            # 2. Muat video yang persis lewat URL YouTube biasa.
            #    Plugin YouTube Lavalink memakai klien TV (sudah login
            #    via OAuth, refresh token sudah tersimpan) untuk lookup
            #    video by ID. Diterima hanya kalau URI hasilnya
            #    mengandung ID video yang diminta.
            if vid:
                try:
                    hasil = await wavelink.Playable.search(query, node=node_prioritas())
                    daftar = _ke_daftar(hasil)
                    if daftar and vid in (daftar[0].uri or ""):
                        t = daftar[0]
                        if info:
                            t.extras.judul = info["judul"]
                            t.extras.artis = info["artis"]
                        # Kartu tetap menautkan ke video YouTube aslinya.
                        t.extras.url = query
                        return [t], None
                except Exception as e:
                    print(f"[lavalink] muat URL YouTube langsung gagal untuk '{vid}': {e}")
            # 3. yt-dlp: stream video yang persis dari link.
            stream = await stream_url_youtube(query)
            if stream:
                try:
                    hasil = await wavelink.Playable.search(stream, node=node_prioritas())
                    daftar = _ke_daftar(hasil)
                    if daftar:
                        t = daftar[0]
                        if info:
                            t.extras.judul = info["judul"]
                            t.extras.artis = info["artis"]
                        # Kartu tetap menautkan ke video YouTube aslinya.
                        t.extras.url = query
                        return [t], None
                except Exception as e:
                    print(f"[lavalink] stream yt-dlp gagal: {e}")
            # 4. Fallback: oEmbed + YouTube Music.
            #    ATURAN: satu link = video yang persis dari link itu.
            #    Kalau video persisnya tidak ada di hasil pencarian,
            #    JANGAN putar hasil teratas (itu lagu lain) — lanjut ke
            #    fallback terakhir, dan kalau itu pun gagal, /play harus
            #    bilang gagal, bukan memutar lagu yang salah.
            q = info["judul_lengkap"] if info else None
            if q:
                try:
                    hasil = await wavelink.Playable.search(
                        q, source=wavelink.TrackSource.YouTubeMusic, node=node_prioritas()
                    )
                    daftar = _ke_daftar(hasil)
                    if daftar:
                        if vid:
                            for t in daftar:
                                if vid in (t.uri or ""):
                                    return [t], None
                            print(f"[lavalink] video persis '{vid}' tidak ada "
                                  f"di hasil pencarian untuk '{q}' — lanjut "
                                  f"ke fallback URL mentah.")
                        else:
                            # Tanpa ID video (URL tidak dikenali polanya):
                            # tidak bisa memastikan, pakai hasil teratas.
                            return [daftar[0]], None
                except Exception as e:
                    print(f"[lavalink] YouTube Music gagal untuk '{q}': {e}")
            # Fallback terakhir: kirim URL mentah ke Lavalink. Terima
            # hanya kalau hasilnya memang video yang diminta (URI
            # mengandung ID videonya) — kalau tidak, gagal saja.
            try:
                hasil = await wavelink.Playable.search(query, node=node_prioritas())
            except Exception as e:
                print(f"[lavalink] URL mentah gagal untuk '{query}': {e}")
                return [], None
            daftar = _ke_daftar(hasil)
            if vid:
                for t in daftar:
                    if vid in (t.uri or ""):
                        return [t], None
                print(f"[lavalink] URL mentah tidak menghasilkan video "
                      f"'{vid}' — batal, tidak memutar lagu lain.")
                return [], None
            return daftar, None
        if URL_RE.match(query):
            hasil = await wavelink.Playable.search(query, node=node_prioritas())
        else:
            # Sumber utama: YouTube Music.
            hasil = await wavelink.Playable.search(
                query, source=wavelink.TrackSource.YouTubeMusic, node=node_prioritas()
            )
        return _ke_daftar(hasil), None
    except Exception as e:
        print(f"[lavalink] gagal cari '{query}': {e}")
        return [], None


def _ke_daftar(hasil: wavelink.Search) -> list[wavelink.Playable]:
    if isinstance(hasil, wavelink.Playlist):
        return list(hasil.tracks)
    if isinstance(hasil, list):
        return hasil
    return []


async def cari_banyak(queries: list[str]) -> list[wavelink.Playable | None]:
    """Cari banyak lagu sekaligus (untuk playlist Spotify), 5 bersamaan
    supaya playlist besar tidak butuh waktu lama."""
    sem = asyncio.Semaphore(5)

    async def satu(q: str):
        async with sem:
            daftar, _ = await cari_track(q)
            return daftar[0] if daftar else None

    return await asyncio.gather(*(satu(q) for q in queries))


# ---------- Spotify: ubah link jadi daftar lagu ----------
def spotify_ke_info(track: dict) -> dict:
    artis = ", ".join(a["name"] for a in track.get("artists", [])) or "-"
    album = track.get("album", {}).get("name", "")
    cover = ""
    images = track.get("album", {}).get("images", [])
    if images:
        cover = images[0]["url"]
    return {
        "judul": track.get("name", "?"),
        "artis": artis,
        "album": album,
        "durasi": int(track.get("duration_ms", 0) // 1000),
        "url": track.get("external_urls", {}).get("spotify", ""),
        "thumbnail": cover,
        "query": f"{artis} - {track.get('name', '')}",
    }


async def ambil_spotify_embed(jenis: str, sid: str) -> tuple[list[dict], str, str]:
    """Baca daftar lagu dari link Spotify lewat halaman embed publik.

    Halaman embed (open.spotify.com/embed/...) memuat daftar lagunya di
    dalam JSON, jadi tidak butuh API Spotify, Client ID/Secret, maupun akun
    Premium. Batasan: playlist memberi maks. ~50 lagu; album hanya lagu
    pertamanya (sisanya dimuat lewat JS di halaman itu).
    """
    url = f"https://open.spotify.com/embed/{jenis}/{sid}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    print(f"[spotify-embed] HTTP {resp.status} untuk {jenis}/{sid}")
                    return [], "", ""
                html = await resp.text()
    except Exception as e:
        print(f"[spotify-embed] gagal fetch {jenis}/{sid}: {e}")
        return [], "", ""
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", html, re.S):
        s = m.group(1)
        if '"entity"' not in s:
            continue
        try:
            data = json.loads(s)
            ent = data["props"]["pageProps"]["state"]["data"]["entity"]
        except Exception:
            continue
        if not isinstance(ent, dict) or "type" not in ent:
            continue
        hasil: list[dict] = []
        # Lagu satuan: entity-nya sendiri adalah lagunya.
        if ent.get("type") == "track":
            artis = ", ".join(
                a.get("name", "") for a in ent.get("artists", [])
            ) or "-"
            judul = ent.get("title") or ent.get("name") or "?"
            hasil.append({
                "judul": judul,
                "artis": artis,
                "album": "",
                "durasi": int(ent.get("duration", 0) // 1000),
                "url": f"https://open.spotify.com/track/{sid}",
                "thumbnail": "",
                "query": f"{artis} - {judul}",
            })
            return hasil, "", ""
        # Playlist / album: daftar lagu ada di trackList.
        nama_pl = ent.get("name", "") or ""
        cover = ""
        try:
            cover = ent.get("coverArt", {}).get("sources", [{}])[0].get("url", "")
        except Exception:
            cover = ""
        for t in ent.get("trackList") or []:
            artis = (t.get("subtitle") or "-").replace("\xa0", " ")
            artis = re.sub(r"\s*,\s*", ", ", artis).strip() or "-"
            judul = t.get("title", "?")
            uri = t.get("uri", "")
            tid = uri.rsplit(":", 1)[-1] if uri else ""
            hasil.append({
                "judul": judul,
                "artis": artis,
                "album": ent.get("name", "") if ent.get("type") == "album" else "",
                "durasi": int(t.get("duration", 0) // 1000),
                "url": f"https://open.spotify.com/track/{tid}" if tid else "",
                # JANGAN isi thumbnail dengan cover playlist — halaman embed
                # tidak memberi cover per lagu, dan kalau cover playlist
                # dipakai di sini, kartu "Now Playing" ikut menampilkan
                # cover playlist (kolase) bukan cover lagu yang diputar.
                # Kosongkan supaya info_track() jatuh ke track.artwork
                # (cover lagu asli dari YouTube Music). Cover playlist tetap
                # dikembalikan terpisah sebagai `cover` untuk embed
                # "Added Playlist".
                "thumbnail": "",
                "query": f"{artis} - {judul}",
            })
        return hasil[:100], nama_pl, cover
    return [], "", ""


async def ambil_spotify(jenis: str, sid: str) -> tuple[list[dict], str, str]:
    """Kembalikan (daftar info lagu, nama playlist/album, cover) dari link
    Spotify (track = 1 lagu, nama/cover kosong).

    Coba dulu lewat halaman embed publik (tanpa API, tanpa Premium).
    Kalau embed kosong/gagal, fallback ke Spotify Web API (butuh
    SPOTIFY_CLIENT_ID/SECRET + pemilik app berlangganan Premium).
    """
    hasil, nama_pl, cover = await ambil_spotify_embed(jenis, sid)
    if hasil:
        return hasil, nama_pl, cover
    if not SPOTIFY_OK:
        return [], "", ""
    try:
        if jenis == "track":
            track = await asyncio.to_thread(sp.track, sid)
            return [spotify_ke_info(track)], "", ""
        if jenis == "album":
            album = await asyncio.to_thread(sp.album, sid)
            nama = album.get("name", "") or ""
            imgs = album.get("images", []) or []
            cover = imgs[0].get("url", "") if imgs else ""
            return [
                spotify_ke_info(t)
                for t in album.get("tracks", {}).get("items", [])
            ][:100], nama, cover
        if jenis == "playlist":
            pl = await asyncio.to_thread(sp.playlist, sid)
            nama = pl.get("name", "") or ""
            imgs = pl.get("images", []) or []
            cover = imgs[0].get("url", "") if imgs else ""
            hasil: list[dict] = []
            offset = 0
            while len(hasil) < 100:
                page = await asyncio.to_thread(
                    sp.playlist_items, sid, offset=offset, limit=100
                )
                items = page.get("items", [])
                if not items:
                    break
                for it in items:
                    t = it.get("track")
                    if t:
                        hasil.append(spotify_ke_info(t))
                offset += len(items)
                if len(items) < 100:
                    break
            return hasil[:100], nama, cover
    except Exception as e:
        print(f"[spotify] gagal ambil {jenis}: {e}")
    return [], "", ""


# ---------- Bot ----------
intents = discord.Intents.default()
intents.voice_states = True
intents.message_content = True  # perlu untuk channel AI (on_message); aktifkan juga di Developer Portal
bot = commands.Bot(command_prefix="!", intents=intents)


async def setup_hook():
    # Sekali saat bot start: server HTTP file TTS + bersih-bersih berkala.
    asyncio.create_task(_jalankan_server_tts())
    if not _bersihkan_tts.is_running():
        _bersihkan_tts.start()


bot.setup_hook = setup_hook


def _node_sehat(node) -> bool:
    """Node dianggap sehat hanya kalau statusnya CONNECTED *dan* websocket
    di bawahnya benar-benar masih tersambung. Status saja tidak cukup:
    setelah Lavalink restart, node bisa tetap tercatat CONNECTED sementara
    soketnya sudah mati (terbukti 11 Des & 12 Des 04:07 — bot tidak pernah
    reconnect sendiri meski jaga_node jalan, karena cek lama hanya melihat
    status enum)."""
    if node.status is not wavelink.NodeStatus.CONNECTED:
        return False
    ws = getattr(node, "_websocket", None)
    return ws is not None and ws.is_connected()


def node_prioritas():
    """Node sehat berprioritas tertinggi menurut DAFTAR_NODE_LAVALINK.

    wavelink Pool.get_node() memilih node CONNECTED dengan player
    paling sedikit, bukan prioritas kita, jadi pemilihan untuk play
    dan pencarian dilakukan sendiri di sini. Mengembalikan None
    kalau tidak ada node sehat."""
    for identifier, _uri, _password in DAFTAR_NODE_LAVALINK:
        node = wavelink.Pool.nodes.get(identifier)
        if node is not None and _node_sehat(node):
            return node
    return None


_percobaan_node: dict[str, float] = {}


async def _hubungkan_satu_node(identifier: str, uri: str, password: str) -> bool:
    """Hubungkan satu node; kegagalannya tidak menggagalkan node lain."""
    lama = wavelink.Pool.nodes.get(identifier)
    if lama is not None:
        if _node_sehat(lama):
            return True
        try:
            await lama.close(eject=True)
        except Exception as e:
            print(f"[lavalink] gagal menutup node basi {identifier}: {e}")
    _percobaan_node[identifier] = time.monotonic()
    try:
        node = wavelink.Node(
            identifier=identifier,
            uri=uri,
            password=password,
            # Tetap di voice channel seperti sebelumnya — jangan keluar
            # sendiri kalau antrean habis atau semua orang keluar sebentar.
            inactive_player_timeout=None,
        )
        # Pool.connect menelan error auth/koneksi per node dan hanya
        # mendaftarkan node yang berhasil, jadi keberhasilan dicek dari
        # isi Pool sesudahnya. Timeout supaya satu node yang menggantung
        # tidak menahan startup / jaga_node.
        await asyncio.wait_for(
            wavelink.Pool.connect(nodes=[node], client=bot), timeout=25
        )
    except Exception as e:
        print(f"[lavalink] gagal terhubung node {identifier} ({uri}): {e}")
        return False
    if identifier in wavelink.Pool.nodes:
        print(f"[lavalink] node terhubung: {identifier} ({uri})")
        return True
    print(f"[lavalink] gagal terhubung node {identifier} ({uri})")
    return False


async def hubungkan_node(paksa: bool = False) -> bool:
    """Pastikan semua node di DAFTAR_NODE_LAVALINK terhubung.

    Node yang sudah sehat dibiarkan; yang hilang/putus disambung ulang
    bersamaan. Percobaan ulang per node dibatasi sekali per 2 menit
    (kecuali paksa, atau tidak ada satu pun node sehat) supaya node
    publik yang mati tidak dihantam terus. Mengembalikan True kalau
    minimal satu node sehat."""
    ada_sehat = node_prioritas() is not None
    sekarang = time.monotonic()
    tugas = []
    for identifier, uri, password in DAFTAR_NODE_LAVALINK:
        node = wavelink.Pool.nodes.get(identifier)
        if node is not None and _node_sehat(node):
            continue
        terakhir = _percobaan_node.get(identifier, 0.0)
        if not paksa and ada_sehat and sekarang - terakhir < 120:
            continue
        tugas.append(_hubungkan_satu_node(identifier, uri, password))
    if tugas:
        await asyncio.gather(*tugas, return_exceptions=True)
    sehat = [i for i, _u, _p in DAFTAR_NODE_LAVALINK
             if (n := wavelink.Pool.nodes.get(i)) is not None and _node_sehat(n)]
    print(f"[lavalink] node sehat: {sehat or 'tidak ada'}")
    return bool(sehat)


_node_tidak_sehat_sejak = None


@tasks.loop(seconds=30)
async def jaga_node():
    """Periksa semua node setiap 30 detik dan sambung ulang yang putus.

    Selama masih ada satu node sehat, musik tetap jalan di node itu
    dan node yang putus dicoba lagi berkala. Darurat hanya kalau tidak
    ada satu pun node sehat: beri wavelink 60 detik untuk reconnect
    sendiri dulu, baru hubungkan ulang semuanya. Loop ini tidak boleh
    mati karena satu percobaan gagal."""
    global _node_tidak_sehat_sejak
    try:
        if node_prioritas() is not None:
            _node_tidak_sehat_sejak = None
            await hubungkan_node()
            return
        sekarang = datetime.now(tz=ZoneInfo("Asia/Jakarta"))
        if _node_tidak_sehat_sejak is None:
            _node_tidak_sehat_sejak = sekarang
            print(
                "[jaga-node] tidak ada node sehat "
                f"(status: {[(i, n.status.name) for i, n in wavelink.Pool.nodes.items()]}) — "
                "tunggu 60 detik, beri wavelink kesempatan reconnect sendiri"
            )
            return
        if (sekarang - _node_tidak_sehat_sejak).total_seconds() < 60:
            return
        print("[jaga-node] tidak ada node sehat >60 detik — hubungkan ulang semua node")
        _node_tidak_sehat_sejak = None
        await hubungkan_node(paksa=True)
    except Exception as e:
        print(f"[jaga-node] error (loop tetap jalan): {e}")


def _payload_dengan_entry_point(payload_lokal: list, command_existing: list) -> list:
    """Payload sinkronisasi command global yang mempertahankan Entry Point
    command milik Activity (type 4).

    Sejak Activity "ATHENIA Nonton" diaktifkan, Discord membuat Entry
    Point command yang dikelola Discord sendiri. Sinkronisasi biasa
    (tree.sync) mengirim daftar command lokal saja sebagai bulk
    overwrite, sehingga Discord menolaknya karena Entry Point command
    itu akan ikut terhapus ("cannot remove this app's Entry Point
    command") — terbukti 16 Des 2026, kegagalannya menghentikan
    on_ready sebelum bot sempat terhubung ke node musik. Jadi Entry
    Point yang sudah ada di Discord dibawa apa adanya ke payload."""
    hasil = list(payload_lokal)
    if any(p.get("type") == 4 for p in hasil):
        return hasil
    for command in command_existing or []:
        if command.get("type") != 4:
            continue
        entry = {
            kunci: command[kunci]
            for kunci in (
                "name",
                "description",
                "type",
                "handler",
                "contexts",
                "integration_types",
                "default_member_permissions",
                "nsfw",
            )
            if command.get(kunci) is not None
        }
        hasil.append(entry)
        break
    return hasil


async def _sinkron_command() -> None:
    """Sinkronkan slash command global tanpa menghapus Entry Point
    command Activity. Kegagalan sinkronisasi hanya dicatat di log dan
    tidak boleh menghentikan bot: command yang sudah terdaftar di
    Discord tetap bisa dipakai, dan koneksi node musik jauh lebih
    penting daripada sinkronisasi ulang."""
    try:
        existing = await bot.http.get_global_commands(bot.application_id)
        lokal = bot.tree._get_all_commands(guild=None)
        payload = _payload_dengan_entry_point(
            [command.to_dict(bot.tree) for command in lokal], existing
        )
        await bot.http.bulk_upsert_global_commands(
            bot.application_id, payload=payload
        )
        print(f"[sync] {len(payload)} command global tersinkron (termasuk Entry Point Activity bila ada)")
    except Exception as e:
        print(f"[sync] gagal sinkronisasi command, bot tetap jalan: {e}")


@bot.event
async def on_ready():
    await _sinkron_command()
    print(f"ATHENIA online sebagai {bot.user} | Spotify: {'OK' if SPOTIFY_OK else 'belum dikonfigurasi'}")
    print(f"Slash commands: {len(bot.tree.get_commands())}")
    print("[lavalink] daftar node: " + ", ".join(f"{i}={u}" for i, u, _p in DAFTAR_NODE_LAVALINK))
    await hubungkan_node(paksa=True)
    if not jaga_node.is_running():
        jaga_node.start()


@bot.event
async def on_wavelink_node_ready(payload: wavelink.NodeReadyEventPayload):
    print(f"[lavalink] node siap: {payload.node.identifier} (resumed: {payload.resumed})")


async def atur_status_voice(player, teks: str | None):
    """Tampilkan lagu yang sedang diputar di bawah nama voice channel
    (mis. '♪ I Don't Love You - My Chemical Romance'), atau hapus
    statusnya kalau teks None. Bot boleh mengatur ini karena sedang
    terhubung ke voice channel tersebut; kalau gagal, cukup dicatat
    di log — pemutaran tetap jalan."""
    saluran = getattr(player, "channel", None)
    if not saluran:
        return
    try:
        await saluran.edit(status=teks)
    except Exception as e:
        print(f"[status-voice] gagal atur status: {e}")


@bot.event
async def on_wavelink_track_start(payload: wavelink.TrackStartEventPayload):
    """Setiap lagu mulai (termasuk yang lanjut otomatis dari antrean):
    kirim embed 'Sedang Diputar' ke channel teks."""
    player = payload.player
    if not player or not player.guild:
        print("[track] start diabaikan: player/guild tidak ada")
        return
    info = info_track(payload.track)
    state = get_state(player.guild.id)
    print(
        f"[track] start guild={player.guild.id} judul={info['judul']} "
        f"channel_teks={getattr(state.channel_teks, 'id', None)} "
        f"channel_ok={getattr(state.channel_teks_ok, 'id', None)}"
    )
    if info["is_tts"]:
        # Potongan TTS /ngomong: tidak ada embed, riwayat, atau status voice.
        state.tts_dimainkan = True
        return
    # Lagu beneran mulai — bot tidak lagi "join khusus TTS".
    state.tts_saja = False
    # Leaderboard global: catat awal pemutaran lagu ini.
    _lb_mulai(player.guild.id, payload.track)
    # Riwayat untuk tombol Previous: simpan lagu sebelumnya (maks. 50).
    # Lagu yang sama yang diputar ulang (mode loop) tidak dicatat dua kali.
    if state.lagu_saat_ini is not None and state.lagu_saat_ini is not payload.track:
        state.riwayat.append(state.lagu_saat_ini)
        state.riwayat = state.riwayat[-50:]
    state.lagu_saat_ini = payload.track
    # Channel tujuan: channel /play terakhir; kalau tidak ada (mis. lagu
    # lanjut dari antrean tanpa /play baru), pakai channel terakhir yang
    # berhasil dikirimi embed. Kalau dua-duanya tidak ada, catat di log
    # supaya kelihatan — sebelumnya kasus ini diam saja tanpa jejak.
    ch_tujuan = state.channel_teks or state.channel_teks_ok
    if ch_tujuan is None:
        print(f"[nowplaying] tidak ada channel tujuan guild={player.guild.id} — embed dilewati")
    else:
        try:
            # Ambil ulang channel dari Discord — objek channel yang disimpan
            # bisa basi (channel dihapus / izin berubah) sehingga kirim gagal
            # 404 Unknown Channel sementara lagu tetap jalan.
            ch = ch_tujuan
            try:
                ch = await bot.fetch_channel(ch.id)
            except Exception:
                ch = ch_tujuan
            await ch.send(
                embed=embed_sekarang(payload.track, player, player.guild.id),
                view=buat_panel_musik(player.guild.id, player),
            )
            state.channel_teks_ok = ch
            print(f"[nowplaying] embed dikirim guild={player.guild.id} channel={ch.id}")
        except Exception as e:
            print(
                f"[nowplaying] gagal kirim embed guild={player.guild.id} "
                f"channel={getattr(ch_tujuan, 'id', None)}: {e}"
            )
            # Fallback: kirim ke channel terakhir yang berhasil, supaya kartu
            # tetap muncul di suatu tempat daripada tidak sama sekali.
            if (
                state.channel_teks_ok is not None
                and state.channel_teks_ok.id != getattr(ch_tujuan, "id", None)
            ):
                try:
                    await state.channel_teks_ok.send(
                        embed=embed_sekarang(payload.track, player, player.guild.id),
                        view=buat_panel_musik(player.guild.id, player),
                    )
                    print(f"[nowplaying] embed dikirim ke channel fallback {state.channel_teks_ok.id}")
                except Exception as e2:
                    print(f"[nowplaying] gagal kirim embed fallback: {e2}")
    teks_status = f"♪ {info['judul']} - {info['artis']}" if info["artis"] else f"♪ {info['judul']}"
    await atur_status_voice(player, teks_status[:500])


@bot.event
async def on_wavelink_track_end(payload: wavelink.TrackEndEventPayload):
    print(
        f"[track] end guild={getattr(payload.player.guild, 'id', None) if payload.player else None} "
        f"reason={payload.reason} judul={getattr(payload.track, 'title', None)}"
    )
    if payload.reason == "loadFailed":
        print(f"[lavalink] track gagal dimuat, dilewati: {payload.track.title}")
        player = payload.player
        if player and player.guild:
            state = get_state(player.guild.id)
            # Potongan TTS yang gagal cukup dicatat di log (judulnya URL).
            if not info_track(payload.track)["is_tts"] and state.channel_teks:
                try:
                    await state.channel_teks.send(
                        f"⚠️ **{payload.track.title}** gagal dimuat — dilewati ya."
                    )
                except Exception:
                    pass
    # Leaderboard global: kreditkan waktu putar lagu yang baru berakhir.
    # loadFailed tidak dihitung (lagu tidak sempat diputar).
    if payload.reason != "loadFailed" and payload.player and payload.player.guild:
        _lb_selesai(payload.player.guild.id)
    # Lagu terakhir habis dan antrean kosong: hapus status voice channel.
    # Kalau masih ada lagu berikutnya, statusnya akan ditimpa oleh
    # on_wavelink_track_start lagu itu.
    # Hapus file TTS lokal yang sudah selesai diputar.
    try:
        berkas = getattr(payload.track.extras, "tts_file", None)
        if berkas:
            _hapus_file_tts(berkas)
    except Exception:
        pass
    player = payload.player
    if player and player.guild and len(player.queue) == 0:
        await atur_status_voice(player, None)
    # Autoplay: lagu habis alami / dilewati (bukan /stop) + antrean kosong
    # + autoplay nyala -> cari lagu mirip dan putar (di task terpisah
    # supaya pencarian tidak menahan event ini).
    if (
        payload.reason in ("finished", "stopped")
        and player
        and player.guild
        and player.connected
        and len(player.queue) == 0
        and player.queue.mode is wavelink.QueueMode.normal
    ):
        state = get_state(player.guild.id)
        if state.autoplay:
            info = info_track(payload.track)
            if not info["is_tts"]:
                if state.stop_ditekan:
                    # /stop yang menyebabkan track berhenti — jangan autoplay.
                    state.stop_ditekan = False
                else:
                    asyncio.create_task(
                        _autoplay_lanjut(player, player.guild.id, info)
                    )


async def _autoplay_lanjut(
    player: wavelink.Player, guild_id: int, info_terakhir: dict
) -> None:
    """Cari lagu mirip (artis yang sama) dan putar saat antrean habis.
    Dipanggil dari on_wavelink_track_end kalau autoplay nyala."""
    state = get_state(guild_id)
    artis = (info_terakhir.get("artis") or "").strip()
    judul = (info_terakhir.get("judul") or "").strip()
    uri_terakhir = info_terakhir.get("url") or ""
    sudah = set(state.autoplay_riwayat)
    if uri_terakhir:
        sudah.add(uri_terakhir)
    # Cari berdasarkan artis dulu (lagu lain dari artis yang sama),
    # kalau tidak ada hasil, coba berdasarkan judul lagu.
    kandidat: list = []
    queries = ([artis] if artis and artis != "-" else []) + ([judul] if judul else [])
    for query in queries:
        try:
            daftar, _ = await cari_track(query)
        except Exception as e:
            print(f"[autoplay] gagal cari '{query}': {e}")
            continue
        for t in daftar:
            info_t = info_track(t)
            uri_t = info_t["url"] or t.uri or ""
            if uri_t and uri_t in sudah:
                continue
            if judul and (info_t["judul"] or "").strip().lower() == judul.lower():
                continue
            kandidat.append(t)
        if kandidat:
            break
    if not kandidat:
        state.autoplay_gagal += 1
        print(f"[autoplay] tidak ketemu lagu mirip (gagal {state.autoplay_gagal}x)")
        if state.autoplay_gagal >= 3:
            state.autoplay = False
            state.autoplay_gagal = 0
            if state.channel_teks:
                try:
                    await state.channel_teks.send(
                        "🔁 Autoplay dimatikan — tidak ketemu lagu mirip "
                        "3x berturut-turut."
                    )
                except Exception:
                    pass
        return
    # Validasi ulang: user mungkin sudah memutar lagu lain selama pencarian.
    player_baru = get_player(player.guild)
    if (
        not state.autoplay
        or not player_baru
        or player_baru is not player
        or not player_baru.connected
        or player_baru.playing
        or player_baru.paused
        or len(player_baru.queue) > 0
        or player_baru.queue.mode is not wavelink.QueueMode.normal
    ):
        return
    # Pilih acak dari 5 kandidat teratas supaya tidak selalu lagu yang sama.
    pilihan = random.choice(kandidat[:5])
    info_p = info_track(pilihan)
    isi_extras(
        pilihan,
        requester_id=info_terakhir.get("requester_id") or 0,
        requester_name=info_terakhir.get("requester_name") or "",
        sumber="youtube_music",
    )
    state.autoplay_riwayat.append(info_p["url"] or pilihan.uri or "")
    state.autoplay_riwayat = state.autoplay_riwayat[-20:]
    state.autoplay_gagal = 0
    player_baru.queue.put(pilihan)
    pertama = player_baru.queue.get()
    await player_baru.play(pertama)
    if state.channel_teks:
        try:
            await state.channel_teks.send(
                f"🔁 Autoplay: **{info_p['judul']}** — {info_p['artis']}~"
            )
        except Exception:
            pass


@bot.event
async def on_wavelink_track_exception(payload: wavelink.TrackExceptionEventPayload):
    print(f"[lavalink] track exception: {payload.exception} (track: {payload.track.title})")
    if payload.player and payload.player.guild:
        _lb_selesai(payload.player.guild.id)


@bot.event
async def on_wavelink_track_stuck(payload: wavelink.TrackStuckEventPayload):
    print(f"[lavalink] track stuck: {payload.track.title} (threshold: {payload.threshold}ms)")
    if payload.player and payload.player.guild:
        _lb_selesai(payload.player.guild.id)


async def _peringatkan_channel_teks(interaction: discord.Interaction) -> None:
    """Beri tahu user (ephemeral) kalau bot tidak bisa kirim pesan di channel
    tempat /play dipakai — kartu Now Playing tidak akan muncul di sana
    (Discord menolak dengan 404 Unknown Channel)."""
    try:
        ch = interaction.channel
        guild = interaction.guild
        if ch is None or guild is None or guild.me is None:
            return
        perms = ch.permissions_for(guild.me)
        if not perms.send_messages or not perms.view_channel:
            await interaction.followup.send(
                "⚠️ Bot tidak bisa kirim pesan di channel ini, jadi kartu Now Playing "
                "tidak akan muncul. Coba /play dari channel lain ya~",
                ephemeral=True,
            )
    except Exception:
        pass


async def pastikan_player(interaction: discord.Interaction) -> wavelink.Player | None:
    """Pastikan bot ada di voice channel yang sama dengan user.
    Mengembalikan wavelink.Player, atau None kalau gagal."""
    state = get_state(interaction.guild_id)
    channel = interaction.user.voice.channel
    player = get_player(interaction.guild)
    saluran_player = getattr(player, "channel", None)
    if player and player.connected and saluran_player and saluran_player.id == channel.id:
        state.channel_teks = interaction.channel
        await _peringatkan_channel_teks(interaction)
        return player
    # Player ada tapi tidak terhubung / di channel lain / state-nya basi
    # (mis. setelah Lavalink restart, sesi voice bisa nyangkut dan connect
    # ulang langsung timeout): putuskan dulu supaya state voice bersih.
    if player:
        try:
            await player.disconnect()
        except Exception as e:
            print(f"[voice] gagal disconnect player lama: {e}")
    if not any(
        n.status is wavelink.NodeStatus.CONNECTED
        for n in wavelink.Pool.nodes.values()
    ):
        await interaction.followup.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~",
            ephemeral=True,
        )
        return None
    player = None
    for percobaan in (1, 2):
        try:
            player = await asyncio.wait_for(
                channel.connect(cls=wavelink.Player, nodes=[node_prioritas()]), timeout=30
            )
            break
        except Exception as e:
            # Kegagalan connect (mis. timeout handshake voice / tidak ada
            # izin Connect) harus dilaporkan ke log, lalu coba sekali lagi
            # setelah membersihkan state voice yang basi.
            print(f"[voice] gagal connect (percobaan {percobaan}): {type(e).__name__}: {e}")
            traceback.print_exc()
            player = None
            lama = get_player(interaction.guild)
            if lama:
                try:
                    await lama.disconnect()
                except Exception:
                    pass
            await asyncio.sleep(1)
    if not player:
        await interaction.followup.send(
            "Tidak bisa masuk voice channel — coba /leave dulu lalu /play lagi ya~",
            ephemeral=True,
        )
        return None
    # Antrean jalan otomatis ke lagu berikut (tanpa rekomendasi).
    player.autoplay = wavelink.AutoPlayMode.partial
    # wavelink: volume 100 = 100% (skala 0-1000 hanya untuk boost di atas 100%).
    await player.set_volume(state.volume)
    # Terapkan lagi efek audio yang aktif di server ini (filter Lavalink
    # hilang saat player dibuat ulang / Lavalink restart).
    await terapkan_efek(player, state)
    state.channel_teks = interaction.channel
    await _peringatkan_channel_teks(interaction)
    return player


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: Exception):
    """Penangkap error global: /play tidak boleh lagi gantung di 'thinking...'.

    Setiap error command dicetak lengkap ke log Railway dan dilaporkan ke user
    supaya penyebabnya langsung terlihat.
    """
    print(f"[command error] {type(error).__name__}: {error}")
    traceback.print_exc()
    try:
        if isinstance(error, app_commands.MissingPermissions):
            pesan = "⛔ Kamu butuh izin **Manage Channels** untuk memakai perintah ini~"
        elif isinstance(error, app_commands.CheckFailure):
            pesan = "⛔ Kamu tidak punya izin untuk memakai perintah ini~"
        else:
            pesan = f"⚠️ Terjadi error: {error}"
        if interaction.response.is_done():
            await interaction.followup.send(pesan, ephemeral=True)
        else:
            await interaction.response.send_message(pesan, ephemeral=True)
    except Exception:
        pass


# ---------- Panel musik interaktif (tombol di bawah "Sedang Diputar") ----------
# Baris 1 (3 tombol): Previous, Pause, Resume.
# Baris 2 (3 tombol): Next, Loop, Shuffle.
# Simbol tombol berupa karakter teks (◀◀ ❚❚ ▶ ▶▶ ↻ ⇄), bukan emoji, dan
# tertulis di label tombol. Warna: biru (primary) saat idle, hijau (success)
# saat aktif/diklik — kecuali Previous dan Next yang selalu biru.
# timeout=None supaya tombol tetap bisa dipakai selama bot jalan; hanya panel
# terbaru yang aktif — view lama dihentikan setiap lagu baru mulai
# (disimpan di GuildState.view_panel). Ukuran tombol diatur Discord sendiri:
# tombol dalam satu baris berbagi lebar secara merata, jadi 3 + 3 tampil
# proporsional (tidak terlalu besar/kecil).
MODE_LOOP_BERIKUTNYA = {
    wavelink.QueueMode.normal: wavelink.QueueMode.loop,
    wavelink.QueueMode.loop: wavelink.QueueMode.loop_all,
    wavelink.QueueMode.loop_all: wavelink.QueueMode.normal,
}
TEKS_MODE_LOOP = {
    wavelink.QueueMode.normal: "Mati",
    wavelink.QueueMode.loop: "Lagu ini",
    wavelink.QueueMode.loop_all: "Antrean",
}


class PanelMusikView(discord.ui.View):
    """Tombol interaktif di bawah kartu 'Sedang Diputar' — susunan mengikuti
    referensi pengguna: baris atas Shuffle / Repeat / Queue, baris bawah
    Previous / Pause (toggle) / Next / Stop."""

    def __init__(self):
        super().__init__(timeout=None)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """Kunci panel (3 Des 2026, pilihan user: 'Hanya yang request lagu'):
        hanya yang request lagu yang sedang diputar yang boleh memakai
        tombol. Orang lain ditolak dengan pesan ephemeral, supaya tidak
        ada yang usil menekan Stop/Skip. Kalau yang request tidak diketahui
        (requester_id 0, mis. lagu autoplay tanpa pemilik), tombol dibiarkan
        terbuka supaya tidak terkunci total."""
        player = self._player(interaction)
        if not player:
            # Bot tidak sedang di voice: biarkan handler tombol memberi
            # pesannya sendiri ("Aku tidak sedang di voice channel~").
            return True
        state = get_state(interaction.guild_id)
        sekarang = player.current or state.lagu_saat_ini
        requester_id = info_track(sekarang)["requester_id"] if sekarang else 0
        if requester_id and interaction.user.id != requester_id:
            await interaction.response.send_message(
                "Hanya yang request lagu ini yang bisa pakai tombol~",
                ephemeral=True,
            )
            return False
        return True

    def _player(self, interaction: discord.Interaction):
        player = get_player(interaction.guild)
        if not player or not player.connected:
            return None
        return player

    async def _balas(self, interaction: discord.Interaction, pesan: str) -> None:
        """Balas klik tombol: perbarui warna tombol di panel (edit pesan),
        lalu kirim konfirmasi ephemeral. Kalau panel sudah tidak bisa
        diedit, balas biasa saja."""
        try:
            await interaction.response.edit_message(view=self)
        except Exception:
            await interaction.response.send_message(pesan, ephemeral=True)
            return
        await interaction.followup.send(pesan, ephemeral=True)

    @discord.ui.button(
        label="Shuffle", style=discord.ButtonStyle.primary, row=1
    )
    async def tombol_shuffle(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        player = self._player(interaction)
        if not player:
            await interaction.response.send_message(
                "Aku tidak sedang di voice channel~", ephemeral=True
            )
            return
        if len(player.queue) == 0:
            await interaction.response.send_message(
                "Antrean kosong, tidak ada yang diacak~", ephemeral=True
            )
            return
        player.queue.shuffle()
        # Shuffle hijau setelah diklik (tanda antrean sudah diacak di panel ini).
        button.style = discord.ButtonStyle.success
        await self._balas(
            interaction, f"Antrean diacak~ ({len(player.queue)} lagu)"
        )

    @discord.ui.button(
        label="Repeat", style=discord.ButtonStyle.primary, row=1
    )
    async def tombol_repeat(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        player = self._player(interaction)
        if not player:
            await interaction.response.send_message(
                "Aku tidak sedang di voice channel~", ephemeral=True
            )
            return
        player.queue.mode = MODE_LOOP_BERIKUTNYA[player.queue.mode]
        mode = player.queue.mode
        # Tandai tombol hijau saat repeat aktif, biru saat mati.
        button.style = (
            discord.ButtonStyle.success
            if mode != wavelink.QueueMode.normal
            else discord.ButtonStyle.primary
        )
        await self._balas(interaction, f"Repeat: **{TEKS_MODE_LOOP[mode]}**")

    @discord.ui.button(
        label="Queue", style=discord.ButtonStyle.primary, row=1
    )
    async def tombol_queue(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        player = self._player(interaction)
        if not player:
            await interaction.response.send_message(
                "Aku tidak sedang di voice channel~", ephemeral=True
            )
            return
        await interaction.response.send_message(
            embed=embed_antrean(player, interaction.guild_id), ephemeral=True
        )

    @discord.ui.button(
        label="Previous", style=discord.ButtonStyle.primary, row=0
    )
    async def tombol_previous(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        state = get_state(interaction.guild_id)
        player = self._player(interaction)
        if not player:
            await interaction.response.send_message(
                "Aku tidak sedang di voice channel~", ephemeral=True
            )
            return
        if not state.riwayat:
            await interaction.response.send_message(
                "Tidak ada lagu sebelumnya~", ephemeral=True
            )
            return
        sekarang = player.current or state.lagu_saat_ini
        sebelumnya = state.riwayat.pop()
        # Simpan lagu yang sedang diputar di depan antrean supaya tombol Next
        # bisa kembali ke lagu ini; jangan duplikasi kalau sudah ada di antrean.
        if sekarang is not None and not any(t is sekarang for t in player.queue):
            try:
                player.queue.put_at(0, sekarang)
            except Exception:
                pass
        await player.play(sebelumnya)
        info = info_track(sebelumnya)
        await interaction.response.send_message(
            f"Previous: kembali ke **{info['judul']}** — {info['artis']}~", ephemeral=True
        )

    @discord.ui.button(
        label="Pause", style=discord.ButtonStyle.primary, row=0
    )
    async def tombol_pause_resume(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        """Satu tombol toggle: Pause saat lagu jalan, Resume saat dijeda."""
        player = self._player(interaction)
        if not player:
            await interaction.response.send_message(
                "Aku tidak sedang di voice channel~", ephemeral=True
            )
            return
        if player.paused:
            await player.pause(False)
            # Kembali jalan: label Pause, biru.
            button.label = "Pause"
            button.style = discord.ButtonStyle.primary
            await self._balas(interaction, "Dilanjutkan (Resume)~")
        elif player.playing:
            await player.pause(True)
            # Dijeda: label Resume, hijau.
            button.label = "Resume"
            button.style = discord.ButtonStyle.success
            await self._balas(interaction, "Dijeda (Pause)~")
        else:
            await interaction.response.send_message(
                "Tidak ada lagu yang sedang diputar~", ephemeral=True
            )

    @discord.ui.button(
        label="Skip", style=discord.ButtonStyle.primary, row=0
    )
    async def tombol_next(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        player = self._player(interaction)
        if not player:
            await interaction.response.send_message(
                "Aku tidak sedang di voice channel~", ephemeral=True
            )
            return
        if player.playing or player.paused:
            await player.skip()
            await interaction.response.send_message(
                "Lagu dilewati (Skip)~", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                "Tidak ada lagu yang sedang diputar~", ephemeral=True
            )

    @discord.ui.button(
        label="Stop", style=discord.ButtonStyle.danger, row=0
    )
    async def tombol_stop(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        player = self._player(interaction)
        if player:
            player.queue.clear()
            if player.playing or player.paused:
                get_state(interaction.guild_id).stop_ditekan = True
                await player.skip()
            await atur_status_voice(player, None)
        reset_panel_musik(interaction.guild_id)
        await interaction.response.send_message(
            "Musik berhenti & antrean dibersihkan~", ephemeral=True
        )


def buat_panel_musik(guild_id: int, player) -> PanelMusikView:
    """Buat panel tombol terbaru untuk server ini; hentikan panel lama."""
    state = get_state(guild_id)
    if state.view_panel is not None:
        state.view_panel.stop()
    view = PanelMusikView()
    if player:
        # Keadaan awal tombol toggle Pause/Resume mengikuti keadaan saat ini:
        # dijeda -> label Resume hijau; jalan -> label Pause biru.
        # Repeat hijau saat mode repeat aktif; Shuffle biru di panel baru.
        if player.paused:
            view.tombol_pause_resume.label = "Resume"
            view.tombol_pause_resume.style = discord.ButtonStyle.success
        if player.queue.mode != wavelink.QueueMode.normal:
            view.tombol_repeat.style = discord.ButtonStyle.success
    state.view_panel = view
    return view


def reset_panel_musik(guild_id: int) -> None:
    """Bersihkan riwayat + panel saat musik berhenti total (/stop, /leave)."""
    state = get_state(guild_id)
    state.riwayat.clear()
    state.lagu_saat_ini = None
    if state.view_panel is not None:
        state.view_panel.stop()
        state.view_panel = None


@bot.tree.command(name="play", description="Putar lagu dari link Spotify / YouTube / judul lagu")
@app_commands.describe(masukan="Link Spotify, link YouTube, atau judul lagu")
async def play(interaction: discord.Interaction, masukan: str):
    # Cek voice DULU sebelum defer — kalau user belum join voice, balas
    # langsung di sini. (Dulu cek ini dilakukan sesudah defer, sehingga
    # balasannya crash dan /play gantung di "thinking..." selamanya.)
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message(
            "Masuk dulu ke voice channel ya, baru aku bisa ikut~ 🎤", ephemeral=True
        )
        return
    await interaction.response.defer()
    if not wavelink.Pool.nodes:
        await interaction.followup.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~",
            ephemeral=True,
        )
        return
    player = await pastikan_player(interaction)
    if not player:
        return
    requester_id = interaction.user.id
    requester_name = interaction.user.name
    tracks: list[wavelink.Playable] = []
    total = 0
    # Metadata playlist (diisi cabang Spotify / YouTube di bawah; kosong
    # kalau bukan playlist). Dipakai embed "Added Playlist".
    nama_pl: str | None = None
    cover_pl = ""
    url_pl = ""
    durasi_total = 0

    m = SPOTIFY_RE.search(masukan)
    if m:
        # Link Spotify dibaca lewat halaman embed publik (tanpa API /
        # Premium), jadi tidak perlu cek SPOTIFY_OK di sini.
        jenis, sid = m.group(1), m.group(2)
        info_sp, nama_pl, cover_pl = await ambil_spotify(jenis, sid)
        url_pl = f"https://open.spotify.com/{jenis}/{sid}"
        if not info_sp:
            await interaction.followup.send(
                "Hmm, link Spotify-nya tidak bisa dibaca. Coba link track / playlist / album lain ya."
            )
            return
        total = len(info_sp)
        durasi_total = sum(int(x.get("durasi", 0) or 0) for x in info_sp)
        hasil_cari = await cari_banyak([x["query"] for x in info_sp])
        for info, t in zip(info_sp, hasil_cari):
            if not t:
                continue
            isi_extras(
                t, requester_id=requester_id, requester_name=requester_name, judul=info["judul"],
                artis=info["artis"], album=info["album"],
                thumbnail=info["thumbnail"], sumber="spotify", url=info["url"],
            )
            tracks.append(t)
        if not tracks:
            await interaction.followup.send(
                "Tidak ketemu audio untuk lagu-lagu Spotify itu — Lavalink tidak "
                "merespons. Coba lagi sebentar ya~"
            )
            return
    elif YOUTUBE_RE.search(masukan) or URL_RE.match(masukan):
        # Link langsung (YouTube / SoundCloud / lainnya) — Lavalink yang resolve.
        daftar, nama_pl = await cari_track(masukan)
        url_pl = masukan
        if not daftar:
            await interaction.followup.send(
                "Link-nya tidak bisa dibuka — mungkin sumbernya sedang memblokir "
                "server bot. Coba lagi sebentar, atau pakai judul lagunya~"
            )
            return
        daftar = daftar[:100]
        durasi_total = sum(
            (t.length // 1000) if getattr(t, "length", 0) else 0 for t in daftar
        )
        sumber_link = (
            "youtube_music" if YOUTUBE_RE.search(masukan)
            else ("soundcloud" if "soundcloud.com" in masukan else "search")
        )
        for t in daftar:
            isi_extras(t, requester_id=requester_id, requester_name=requester_name, sumber=sumber_link)
        tracks = daftar
        total = len(tracks)
    else:
        daftar, _ = await cari_track(masukan)
        if not daftar:
            await interaction.followup.send(
                f"Tidak ketemu audio untuk \"{masukan}\" di YouTube Music. "
                "Coba lagi sebentar ya~"
            )
            return
        t = daftar[0]
        isi_extras(t, requester_id=requester_id, requester_name=requester_name, sumber="youtube_music")
        tracks = [t]
        total = 1

    was_playing = player.playing or player.paused
    player.queue.put(tracks)
    if not was_playing and len(player.queue) > 0:
        pertama = player.queue.get()
        await player.play(pertama)

    if len(tracks) == 1:
        info = info_track(tracks[0])
        if was_playing:
            embed = discord.Embed(
                title="Ditambahkan ke Antrean",
                description=f"**[{info['judul']}]({info['url']})**" if info["url"] else f"**{info['judul']}**",
                color=discord.Color.from_rgb(255, 255, 255),
            )
            embed.add_field(name="Artis", value=info["artis"], inline=True)
            embed.add_field(name="Durasi", value=format_durasi(info["durasi"]), inline=True)
            embed.add_field(name="Posisi antrean", value=f"#{len(player.queue)}", inline=True)
            if info["thumbnail"]:
                embed.set_thumbnail(url=info["thumbnail"])
            await interaction.followup.send(embed=embed)
        else:
            await interaction.followup.send(
                f"Memutar **{info['judul']}** — {info['artis']}~"
            )
    else:
        # Playlist (link YouTube / Spotify, >1 lagu): embed "Added Playlist"
        # seperti bot referensi — nama playlist, jumlah lagu, requestor,
        # durasi total, cover = cover playlist (Spotify) atau artwork lagu
        # pertama (YouTube, sama seperti thumbnail playlist di YouTube).
        # Tanpa emoji (sesuai preferensi pengguna). Setelah embed ini, kartu
        # "Now Playing" muncul terpisah dengan cover lagu yang sedang diputar.
        tambahan = f" ({total - len(tracks)} tidak ketemu)" if total > len(tracks) else ""
        info_pertama = info_track(tracks[0])
        if not cover_pl:
            cover_pl = info_pertama["thumbnail"]
        nama_tampil = nama_pl or "Playlist"
        judul_pl = (
            f"[{nama_tampil}]({url_pl})" if url_pl else f"**{nama_tampil}**"
        )
        embed = discord.Embed(
            title="Added Playlist",
            description=(
                f"Added playlist {judul_pl} with **{len(tracks)}** tracks "
                f"to the queue.{tambahan}"
            ),
            color=discord.Color.from_rgb(255, 255, 255),
        )
        embed.set_footer(
            text=(
                f"Requestor : {interaction.user.name} • "
                f"Duration : {format_durasi_total(durasi_total)}"
            )
        )
        if cover_pl:
            embed.set_thumbnail(url=cover_pl)
        await interaction.followup.send(embed=embed)


# ---------- /cari: cari lagu lalu pilih dari hasil (judul + artis) ----------
class ViewPilihLagu(discord.ui.View):
    """Menu pilih hasil pencarian /cari (judul + artis + durasi)."""

    def __init__(self, tracks: list, requester_id: int):
        super().__init__(timeout=60)
        self.tracks = tracks
        self.requester_id = requester_id
        self.pesan: discord.Message | None = None
        opsi = []
        for i, t in enumerate(tracks):
            info = info_track(t)
            label = info["judul"] or "?"
            if len(label) > 100:
                label = label[:97] + "..."
            desc = f"{info['artis'] or '-'} • {format_durasi(info['durasi'])}"
            if len(desc) > 100:
                desc = desc[:97] + "..."
            opsi.append(
                discord.SelectOption(label=label, description=desc, value=str(i))
            )
        pilih = discord.ui.Select(
            placeholder="Pilih lagu yang mau diputar...",
            options=opsi,
            min_values=1,
            max_values=1,
        )
        pilih.callback = self.pilih_lagu
        self.add_item(pilih)

    async def pilih_lagu(self, interaction: discord.Interaction):
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "Pilihan ini bukan untukmu~", ephemeral=True
            )
            return
        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message(
                "Masuk dulu ke voice channel ya, baru aku bisa ikut~ 🎤",
                ephemeral=True,
            )
            return
        await interaction.response.defer()
        idx = int(interaction.data["values"][0])
        track = self.tracks[idx]
        player = await pastikan_player(interaction)
        if not player:
            return
        isi_extras(track, requester_id=self.requester_id, requester_name=interaction.user.name, sumber="youtube_music")
        was_playing = player.playing or player.paused
        player.queue.put(track)
        if not was_playing:
            pertama = player.queue.get()
            await player.play(pertama)
        info = info_track(track)
        # Nonaktifkan menu pilih di pesan hasil pencarian.
        try:
            if self.pesan:
                for item in self.children:
                    item.disabled = True
                await self.pesan.edit(view=self)
        except Exception:
            pass
        self.stop()
        if was_playing:
            await interaction.followup.send(
                f"Ditambahkan ke antrean: **{info['judul']}** — {info['artis']}~"
            )
        else:
            await interaction.followup.send(
                f"Memutar **{info['judul']}** — {info['artis']}~"
            )

    async def on_timeout(self):
        # Waktu habis: nonaktifkan menu pilih di pesan hasil pencarian.
        try:
            if self.pesan:
                for item in self.children:
                    item.disabled = True
                await self.pesan.edit(view=self)
        except Exception:
            pass


@bot.tree.command(name="cari", description="Cari lagu, lalu pilih dari hasil (judul + artis)")
@app_commands.describe(kata="Judul lagu / nama artis yang dicari")
async def cari(interaction: discord.Interaction, kata: str):
    # Cek voice DULU sebelum defer (pola yang sama seperti /play).
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message(
            "Masuk dulu ke voice channel ya, baru aku bisa ikut~ 🎤", ephemeral=True
        )
        return
    await interaction.response.defer()
    if not wavelink.Pool.nodes:
        await interaction.followup.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~",
            ephemeral=True,
        )
        return
    daftar, _ = await cari_track(kata)
    if not daftar:
        await interaction.followup.send(
            f"Tidak ketemu audio untuk \"{kata}\" di YouTube Music. "
            "Coba lagi sebentar ya~"
        )
        return
    hasil = daftar[:5]
    garis = "────────────────────"
    baris = [garis, f"**Hasil pencarian: \"{kata}\"**", ""]
    for i, t in enumerate(hasil, start=1):
        info = info_track(t)
        dur = "LIVE" if info["is_stream"] else format_durasi(info["durasi"])
        baris.append(f"**{i}. {info['judul']}**")
        baris.append(f"{info['artis'] or '-'} • {dur}")
        baris.append("")
    baris.append("Pilih salah satu di menu bawah ini~ (60 detik)")
    baris.append(garis)
    embed = discord.Embed(
        title="🔍 CARI LAGU",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    embed.set_footer(text="ATHENIA • /cari untuk mencari lagu lain")
    view = ViewPilihLagu(hasil, interaction.user.id)
    pesan = await interaction.followup.send(embed=embed, view=view)
    view.pesan = pesan


@bot.tree.command(name="skip", description="Lewati lagu yang sedang diputar")
async def skip(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    if player and (player.playing or player.paused):
        await player.skip()
        await interaction.response.send_message("⏭️ Lagu dilewati~")
    else:
        await interaction.response.send_message("Tidak ada lagu yang sedang diputar~", ephemeral=True)


@bot.tree.command(name="stop", description="Berhenti & bersihkan antrean")
async def stop(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    if player:
        player.queue.clear()
        if player.playing or player.paused:
            # Tandai supaya autoplay tidak langsung jalan setelah /stop.
            get_state(interaction.guild_id).stop_ditekan = True
            await player.skip()
        await atur_status_voice(player, None)
    reset_panel_musik(interaction.guild_id)
    await interaction.response.send_message("Musik berhenti & antrean dibersihkan~")


@bot.tree.command(name="pause", description="Jeda lagu")
async def pause(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    if player and player.playing:
        await player.pause(True)
        await interaction.response.send_message("⏸️ Dijeda~")
    else:
        await interaction.response.send_message("Tidak ada lagu yang sedang diputar~", ephemeral=True)


@bot.tree.command(name="resume", description="Lanjutkan lagu yang dijeda")
async def resume(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    if player and player.paused:
        await player.pause(False)
        await interaction.response.send_message("▶️ Dilanjutkan~")
    else:
        await interaction.response.send_message("Tidak ada lagu yang dijeda~", ephemeral=True)


@bot.tree.command(name="queue", description="Lihat antrean lagu")
async def queue(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    await interaction.response.send_message(embed=embed_antrean(player, interaction.guild_id))


@bot.tree.command(name="nowplaying", description="Info lagu yang sedang diputar")
async def nowplaying(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    if player and player.current and (player.playing or player.paused):
        await interaction.response.send_message(
            embed=embed_sekarang(player.current, player, interaction.guild_id),
            view=buat_panel_musik(interaction.guild_id, player),
        )
    else:
        await interaction.response.send_message("Tidak ada lagu yang sedang diputar~", ephemeral=True)


@bot.tree.command(name="leaderboard", description="Leaderboard global: siapa yang paling lama memutar musik")
async def leaderboard(interaction: discord.Interaction):
    """Top 10 pemutar musik terlama (total jam) di semua server."""
    urutan = sorted(
        ((str(k), v) for k, v in leaderboard_data.items()
         if isinstance(v, dict) and int(v.get("detik") or 0) > 0),
        key=lambda kv: int(kv[1].get("detik") or 0),
        reverse=True,
    )
    baris = []
    medal = ["🥇", "🥈", "🥉"]
    for i, (user_id, entri) in enumerate(urutan[:10], start=1):
        ikon = medal[i - 1] if i <= 3 else f"**{i}.**"
        nama = entri.get("nama") or user_id
        baris.append(f"{ikon} {nama} — **{format_durasi_total(int(entri.get('detik') or 0))}**")
    if not baris:
        baris.append("Belum ada yang memutar musik — jadilah yang pertama~")
    peringkat_saya = None
    for i, (user_id, _) in enumerate(urutan, start=1):
        if user_id == str(interaction.user.id):
            peringkat_saya = i
            break
    if peringkat_saya and peringkat_saya > 10:
        entri = leaderboard_data[str(interaction.user.id)]
        baris.append(
            f"\nKamu peringkat **#{peringkat_saya}** — "
            f"{format_durasi_total(int(entri.get('detik') or 0))}"
        )
    total = sum(int(v.get("detik") or 0) for v in leaderboard_data.values() if isinstance(v, dict))
    embed = discord.Embed(
        title="🏆 Leaderboard Musik Global",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    embed.set_footer(text=f"Total {format_durasi_total(total)} diputar oleh {len(urutan)} orang")
    await interaction.response.send_message(embed=embed)


# ---------- Lirik (LRCLIB) ----------
# Lirik diambil dari LRCLIB (lrclib.net) — API gratis, tanpa API key.
# /api/get?artist_name=...&track_name=... (cocok persis; 404 kalau tidak
# ada) dan /api/search?track_name=...&artist_name=... (daftar hasil).
# Lirik ditampilkan di embed dengan tombol Previous/Next karena lirik
# biasanya lebih panjang dari batas embed Discord (4096 karakter).
LRCLIB_GET = "https://lrclib.net/api/get"
LRCLIB_CARI = "https://lrclib.net/api/search"
LIRIK_MAKS_PER_HALAMAN = 3500


async def ambil_lirik(artis: str | None, judul: str) -> dict | None:
    """Ambil lirik dari LRCLIB. Kembalikan {"judul", "artis", "lirik"}
    atau None kalau tidak ketemu / tidak ada liriknya."""
    try:
        async with aiohttp.ClientSession() as s:
            # 1) Cocok persis (artis + judul).
            params_get = {"track_name": judul}
            if artis:
                params_get["artist_name"] = artis
            async with s.get(LRCLIB_GET, params=params_get,
                             timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 200:
                    d = await r.json()
                    lirik = (d.get("plainLyrics") or "").strip()
                    if lirik and not d.get("instrumental"):
                        return {
                            "judul": d.get("trackName") or judul,
                            "artis": d.get("artistName") or (artis or ""),
                            "lirik": lirik,
                        }
            # 2) Fallback: cari, ambil hasil pertama yang punya lirik.
            params_cari = {"track_name": judul}
            if artis:
                params_cari["artist_name"] = artis
            async with s.get(LRCLIB_CARI, params=params_cari,
                             timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 200:
                    hasil = await r.json()
                    for d in hasil if isinstance(hasil, list) else []:
                        lirik = (d.get("plainLyrics") or "").strip()
                        if lirik and not d.get("instrumental"):
                            return {
                                "judul": d.get("trackName") or judul,
                                "artis": d.get("artistName") or (artis or ""),
                                "lirik": lirik,
                            }
    except Exception as e:
        print(f"[lirik] gagal ambil lirik '{judul}': {e}")
    return None


def _bagi_lirik(lirik: str) -> list[str]:
    """Potong lirik jadi beberapa halaman (maks ~3500 karakter per halaman),
    dipotong di batas baris supaya tidak ada baris yang terbelah."""
    halaman: list[str] = []
    kini = ""
    for baris in lirik.split("\n"):
        tambah = baris + "\n"
        if len(kini) + len(tambah) > LIRIK_MAKS_PER_HALAMAN and kini.strip():
            halaman.append(kini.rstrip("\n"))
            kini = ""
        kini += tambah
    if kini.strip():
        halaman.append(kini.rstrip("\n"))
    return halaman or ["(lirik kosong)"]


class LirikView(discord.ui.View):
    """Tombol Previous/Next untuk pindah halaman lirik. Hanya yang
    memanggil /lirik yang bisa memakai tombolnya."""

    def __init__(self, pemanggil_id: int, judul: str, artis: str, halaman: list[str]):
        super().__init__(timeout=300)
        self.pemanggil_id = pemanggil_id
        self.judul = judul
        self.artis = artis
        self.halaman = halaman
        self.indeks = 0

    def embed_halaman(self) -> discord.Embed:
        judul_tampil = self.judul
        if self.artis:
            judul_tampil += f" — {self.artis}"
        embed = discord.Embed(
            title=f"🎵 Lirik — {judul_tampil}",
            description=self.halaman[self.indeks],
            color=0xFFFFFF,
        )
        embed.set_footer(
            text=f"ATHENIA • Halaman {self.indeks + 1} dari {len(self.halaman)} • Sumber: LRCLIB"
        )
        return embed

    async def _ganti(self, interaction: discord.Interaction, delta: int):
        if interaction.user.id != self.pemanggil_id:
            await interaction.response.send_message(
                "Tombol ini hanya untuk yang memanggil /lirik ya~", ephemeral=True
            )
            return
        self.indeks = (self.indeks + delta) % len(self.halaman)
        await interaction.response.edit_message(embed=self.embed_halaman(), view=self)

    @discord.ui.button(label="◀ Previous", style=discord.ButtonStyle.primary)
    async def tombol_sebelumnya(self, interaction: discord.Interaction, _):
        await self._ganti(interaction, -1)

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.primary)
    async def tombol_berikutnya(self, interaction: discord.Interaction, _):
        await self._ganti(interaction, 1)


@bot.tree.command(name="lirik", description="Lihat lirik lagu yang sedang diputar atau cari lirik lagu")
@app_commands.describe(judul="Judul lagu (kosongkan = lirik lagu yang sedang diputar; bisa 'Artis - Judul')")
async def lirik(interaction: discord.Interaction, judul: str | None = None):
    artis = None
    if judul:
        judul = judul.strip()
        if " - " in judul:
            artis, judul = [b.strip() for b in judul.split(" - ", 1)]
        if not judul:
            await interaction.response.send_message(
                "Judul lagunya kosong — coba `/lirik Faded` atau `/lirik Alan Walker - Faded` ya~",
                ephemeral=True,
            )
            return
    else:
        player = get_player(interaction.guild)
        track = player.current if player and (player.playing or player.paused) else None
        if not track:
            await interaction.response.send_message(
                "Tidak ada lagu yang sedang diputar — putar lagu dulu dengan /play, "
                "atau ketik judulnya, misal `/lirik Faded` ya~",
                ephemeral=True,
            )
            return
        info = info_track(track)
        judul = info["judul"]
        artis = info["artis"] or None
    await interaction.response.defer()
    hasil = await ambil_lirik(artis, judul)
    if not hasil:
        nama = f"{artis} - {judul}" if artis else judul
        await interaction.followup.send(
            f"Lirik untuk **{nama}** tidak ditemukan — mungkin lagunya instrumental "
            "atau belum ada di database lirik ya.",
            ephemeral=True,
        )
        return
    halaman = _bagi_lirik(hasil["lirik"])
    view = LirikView(interaction.user.id, hasil["judul"], hasil["artis"], halaman)
    await interaction.followup.send(embed=view.embed_halaman(), view=view)


@bot.tree.command(name="volume", description="Atur volume bot (0-100)")
@app_commands.describe(level="Volume 0 sampai 100")
async def volume(interaction: discord.Interaction, level: int):
    state = get_state(interaction.guild_id)
    level = max(0, min(100, level))
    state.volume = level
    player = get_player(interaction.guild)
    if player:
        # wavelink: volume 100 = 100% — berlaku langsung, juga saat lagu jalan.
        await player.set_volume(level)
    await interaction.response.send_message(f"🔊 Volume diatur ke {level}%~")


async def toggle_efek(interaction: discord.Interaction, nama: str) -> None:
    """Nyalakan/matikan satu efek audio. Dipakai /8d, /slowed, /bassboost."""
    state = get_state(interaction.guild_id)
    player = get_player(interaction.guild)
    if not player or not player.connected:
        await interaction.response.send_message(
            "Aku tidak sedang di voice channel — putar lagu dulu dengan /play ya~",
            ephemeral=True,
        )
        return
    if nama == "8d":
        state.efek_8d = not state.efek_8d
        label, nyala = "8D", state.efek_8d
    elif nama == "slowed":
        state.efek_slowed = not state.efek_slowed
        label, nyala = "Slowed", state.efek_slowed
    else:
        state.efek_bassboost = not state.efek_bassboost
        label, nyala = "BassBoost", state.efek_bassboost
    await terapkan_efek(player, state)
    status = "dinyalakan ✨" if nyala else "dimatikan"
    await interaction.response.send_message(
        f"🎧 Efek **{label}** {status}~ (efek aktif sekarang: {teks_efek_aktif(state)})"
    )


@bot.tree.command(name="8d", description="Nyalakan/matikan efek audio 8D (suara berputar)")
async def efek_8d(interaction: discord.Interaction):
    await toggle_efek(interaction, "8d")


@bot.tree.command(name="slowed", description="Nyalakan/matikan efek slowed (tempo sedikit lebih lambat)")
async def efek_slowed(interaction: discord.Interaction):
    await toggle_efek(interaction, "slowed")


@bot.tree.command(name="bassboost", description="Nyalakan/matikan efek bass boost")
async def efek_bassboost(interaction: discord.Interaction):
    await toggle_efek(interaction, "bassboost")


@bot.tree.command(name="efek", description="Lihat efek audio yang sedang aktif")
async def efek_status(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    await interaction.response.send_message(
        "🎧 **Efek audio yang aktif:** " + teks_efek_aktif(state) + "\n"
        "Gunakan /8d, /slowed, atau /bassboost untuk menyalakan/mematikan efek."
    )


@bot.tree.command(name="autoplay", description="Nyalakan/matikan autoplay (lanjut lagu mirip saat antrean habis)")
async def autoplay_cmd(interaction: discord.Interaction):
    state = get_state(interaction.guild_id)
    state.autoplay = not state.autoplay
    if state.autoplay:
        state.autoplay_gagal = 0
        await interaction.response.send_message(
            "🔁 Autoplay **nyala** — kalau antrean habis, aku lanjut memutar "
            "lagu mirip (artis yang sama)~"
        )
    else:
        await interaction.response.send_message(
            "🔁 Autoplay **mati** — musik berhenti saat antrean habis."
        )


@bot.tree.command(name="leave", description="Bot keluar dari voice channel")
async def leave(interaction: discord.Interaction):
    player = get_player(interaction.guild)
    if player and player.connected:
        player.queue.clear()
        await atur_status_voice(player, None)
        await player.disconnect()
        reset_panel_musik(interaction.guild_id)
        await interaction.response.send_message("👋 ATHENIA keluar dari voice channel~")
    else:
        await interaction.response.send_message("Aku tidak sedang di voice channel~", ephemeral=True)


def embed_bantuan() -> discord.Embed:
    """Embed bantuan — daftar semua command yang tersedia.
    Dipakai /music dan /help (keduanya menampilkan bantuan yang sama)."""
    return discord.Embed(
        title="🌙 ATHENIA — Bantuan",
        description=(
            "Halo~! Aku bisa memutar musik dari **link Spotify**, **link YouTube**, "
            "atau **judul lagu** langsung. Keterangan lagunya selalu tampil di channel ini ♡\n\n"
            "🎵 `/play <link/judul>` — Putar lagu / tambah ke antrean\n"
            "   • Link track, playlist, atau album Spotify (maks. 100 lagu)\n"
            "   • Link video YouTube\n"
            "   • Atau ketik saja judul lagunya\n"
            "⏭️ `/skip` — Lewati lagu\n"
            "⏹️ `/stop` — Berhenti & bersihkan antrean\n"
            "⏸️ `/pause` • ▶️ `/resume` — Jeda / lanjutkan\n"
            "📜 `/queue` — Lihat antrean\n"
            "🎵 `/nowplaying` — Info lagu yang sedang diputar\n"
            "🏆 `/leaderboard` — Leaderboard global: siapa yang paling lama memutar musik\n"
            "🔊 `/volume <0-100>` — Atur volume\n"
            "🎧 `/8d` • `/slowed` • `/bassboost` — Nyalakan/matikan efek audio\n"
            "🎧 `/efek` — Lihat efek audio yang sedang aktif\n"
            "🔍 `/cari <judul>` — Cari lagu, lalu pilih dari hasil (judul + artis)\n"
            "🔁 `/autoplay` — Nyalakan/matikan autoplay (lanjut lagu mirip saat antrean habis)\n"
            "🎵 `/lirik [judul]` — Lihat lirik lagu yang sedang diputar / cari lirik\n"
            "🎛️ Panel *Sedang Diputar* punya tombol teks: baris atas Previous, Pause, Skip, Stop; baris bawah Shuffle, Repeat, Queue — biru saat idle, hijau saat aktif. Tombol panel hanya bisa dipakai yang request lagu yang sedang diputar\n"
            "👋 `/leave` — Keluar dari voice\n"
            "📺 `/nonton <link>` — Nonton bareng di voice channel lewat panel Activity ATHENIA: YouTube/Twitch/Vimeo/Dailymotion & link video langsung (.mp4/.m3u8/dll) diputar di panel dan tersinkron dari host; TikTok/Reels/platform lain dibuka lewat tombol link (layanan DRM tidak didukung)\n"
            "🎶 `/playlist buat <nama>` — Buat playlist dengan nama sendiri\n"
            "🎶 `/playlist tambah <nama> <judul/link>` — Tambah lagu ke playlist\n"
            "🎶 `/playlist putar <nama>` — Putar semua lagu di playlist\n"
            "🎶 `/playlist lihat <nama>` • `/playlist daftar` — Lihat isi / semua playlist\n"
            "🎶 `/playlist hapus <nama>` • `/playlist hapuslagu <nama> <nomor>` — Hapus\n"
            "🎵 `/musiccard <nama> <lagu> [artis] [untuk] [spotify] [playlist]` — Buat music card JPG (nama + lagu favorit + foto profil Discord; opsional: QR link Spotify + nama playlist)\n"
            "🔊 `/ngomong <teks>` — Bot ngomong di voice channel (suara wanita Indonesia, fasih; intonasi ikut emosi teks: senang/sedih/marah/semangat)\n"
            "💬 `/chat <pesan>` — Ngobrol dengan ATHENIA (AI: tengil, clingy, blak-blakan; kenal namamu, bisa minta lagu diputar)\n"
            "📚 `/belajar-coding <pertanyaan>` — Belajar coding dengan ATHENIA (tutor; OpenRouter: persona lembut, Agnes/Groq: persona tengil — khusus Dika, user lain ditolak)\n"
            "🧹 `/lupa` — Hapus ingatan obrolan + belajar codingmu dengan ATHENIA\n"
            "💬 `/setaichannel <channel>` — Atur channel AI: ATHENIA auto-balas semua pesan di channel itu tanpa /chat (1 channel per server; kenal nama tiap user, bisa minta lagu diputar; butuh izin Manage Server)\n"
            "💬 `/aichannel` — Lihat channel AI yang sedang aktif\n"
            "💬 `/unsetaichannel` — Matikan auto-balas AI (butuh izin Manage Server)\n"
            "🌐 `/setglobalchat <channel>` — Gabung chat antar-server: pesan di channel ini diteruskan ke semua server yang ikut (1 channel per server; butuh izin Manage Server)\n"
            "🌐 `/globalchat` — Lihat channel chat antar-server yang sedang aktif\n"
            "🌐 `/unsetglobalchat` — Keluar dari chat antar-server (butuh izin Manage Server)\n"
            "❓ `/help` — Bantuan (sama seperti `/music`)\n\n"
            "Catatan: playlist disimpan di server bot, jadi ikut hilang kalau bot di-redeploy. "
            "Link Spotify dibaca infonya dari API Spotify, audionya "
            "diputar lewat Lavalink (seperti Jockie Music) — karena Spotify "
            "tidak mengizinkan bot memutar audio langsung dari server mereka."
        ),
        color=discord.Color.from_rgb(255, 255, 255),
    )


@bot.tree.command(name="music", description="Bantuan ATHENIA")
async def music_help(interaction: discord.Interaction):
    await interaction.response.send_message(embed=embed_bantuan())


@bot.tree.command(name="help", description="Bantuan — daftar semua command yang tersedia")
async def help_command(interaction: discord.Interaction):
    await interaction.response.send_message(embed=embed_bantuan())


# ---------- Activity Nonton ATHENIA (Embedded App) ----------
# Panel nonton bareng buatan sendiri: halaman web + websocket sinkronisasi
# yang dilayani proses bot yang sama (aiohttp). Di Discord, Activity dibuka
# lewat invite target_application_id = ID aplikasi ATHENIA sendiri; URL
# mapping di Developer Portal mengarah ke domain publik layanan bot ini:
#   /          -> domain publik bot (halaman ini + /ws + /health)
#   /.proxy/cdn     -> cdn.jsdelivr.net (SDK Discord + hls.js)
#   /.proxy/youtube -> www.youtube-nocookie.com (embed YouTube)
# Invite Activity tidak bisa membawa link, jadi link ditempel lagi di panel.

ATHENIA_APP_ID = 1577162011429834864
ACTIVITY_PORT = int(os.getenv("PORT", "8080"))

# Kamar sinkronisasi per instance_id Activity:
# {instance: {"url", "playing", "position", "updated_at", "host",
#             "members": {conn_id: {"ws", "name"}}}}
_kamar_nonton: dict[str, dict] = {}


def _state_kamar(kamar: dict, conn_id: str) -> dict:
    posisi = kamar["position"]
    if kamar["playing"] and kamar["url"]:
        posisi += max(0.0, time.time() - kamar["updated_at"])
    return {
        "type": "state",
        "url": kamar["url"],
        "playing": kamar["playing"],
        "position": posisi,
        "updated_at": time.time(),
        "host": kamar["host"],
        "you": conn_id,
        "members": [m["name"] for m in kamar["members"].values()],
    }


async def _broadcast_kamar(kamar: dict):
    for conn_id, anggota in list(kamar["members"].items()):
        try:
            await anggota["ws"].send_json(_state_kamar(kamar, conn_id))
        except Exception:
            pass


async def _ws_nonton(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    conn_id = uuid.uuid4().hex[:12]
    instance = None
    try:
        async for pesan in ws:
            if pesan.type != aiohttp.WSMsgType.TEXT:
                continue
            try:
                data = json.loads(pesan.data)
            except Exception:
                continue
            jenis = data.get("type")
            if jenis == "join":
                instance = str(data.get("instance") or "tes")[:128]
                nama = str(data.get("name") or "Penonton")[:50]
                kamar = _kamar_nonton.setdefault(instance, {
                    "url": "", "playing": False, "position": 0.0,
                    "updated_at": time.time(), "host": conn_id,
                    "members": {},
                })
                kamar["members"][conn_id] = {"ws": ws, "name": nama}
                if kamar["host"] not in kamar["members"]:
                    kamar["host"] = conn_id
                await ws.send_json(_state_kamar(kamar, conn_id))
                await _broadcast_kamar(kamar)
                continue
            if instance is None or instance not in _kamar_nonton:
                continue
            kamar = _kamar_nonton[instance]
            if kamar["host"] != conn_id:
                continue  # hanya host yang kontrolnya disiarkan
            if jenis == "set_url":
                kamar["url"] = str(data.get("url") or "")[:2000]
                kamar["playing"] = True
                kamar["position"] = 0.0
                kamar["updated_at"] = time.time()
            elif jenis in ("play", "pause", "seek"):
                try:
                    kamar["position"] = max(0.0, float(data.get("position") or 0))
                except Exception:
                    kamar["position"] = 0.0
                kamar["updated_at"] = time.time()
                if jenis == "play":
                    kamar["playing"] = True
                elif jenis == "pause":
                    kamar["playing"] = False
            else:
                continue
            await _broadcast_kamar(kamar)
    except Exception as e:
        print(f"[nonton] websocket error: {type(e).__name__}: {e}")
    finally:
        if instance and instance in _kamar_nonton:
            kamar = _kamar_nonton[instance]
            kamar["members"].pop(conn_id, None)
            if not kamar["members"]:
                del _kamar_nonton[instance]
            else:
                if kamar["host"] == conn_id:
                    kamar["host"] = next(iter(kamar["members"]))
                await _broadcast_kamar(kamar)
    return ws


async def _halaman_activity(request: web.Request) -> web.Response:
    return web.Response(text=HALAMAN_NONTON_HTML, content_type="text/html")


async def _health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


def _tambah_route_activity(app: web.Application):
    app.router.add_get("/", _halaman_activity)
    app.router.add_get("/health", _health)
    app.router.add_get("/ws", _ws_nonton)


HALAMAN_NONTON_HTML = r"""<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ATHENIA Nonton</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body { background: #0b0b10; color: #f2f2f5; font-family: system-ui, -apple-system, "Segoe UI", sans-serif; min-height: 100vh; padding: 16px; }
  .wrap { max-width: 960px; margin: 0 auto; }
  header { display: flex; align-items: baseline; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
  h1 { font-size: 22px; letter-spacing: .04em; }
  h1 span { color: #f5c86b; }
  #status { font-size: 13px; color: #b9b9c7; background: #17171f; border: 1px solid #262633; padding: 4px 10px; border-radius: 999px; }
  .bar { display: flex; gap: 8px; margin-bottom: 12px; }
  input[type=url] { flex: 1; min-width: 0; background: #17171f; border: 1px solid #2c2c3a; color: #f2f2f5; border-radius: 10px; padding: 12px 14px; font-size: 15px; outline: none; }
  input[type=url]:focus { border-color: #f5c86b; }
  input[type=url]:disabled { opacity: .5; }
  button { background: #f5c86b; color: #171205; border: 0; border-radius: 10px; padding: 12px 20px; font-size: 15px; font-weight: 700; cursor: pointer; }
  button:disabled { opacity: .45; cursor: default; }
  button.ghost { background: #22222e; color: #f2f2f5; }
  #layar { position: relative; aspect-ratio: 16/9; background: #000; border-radius: 14px; overflow: hidden; border: 1px solid #262633; display: flex; align-items: center; justify-content: center; }
  #layar video, #layar iframe { width: 100%; height: 100%; border: 0; display: block; }
  #pesan { padding: 28px; text-align: center; color: #b9b9c7; line-height: 1.6; max-width: 560px; }
  #pesan a { color: #f5c86b; }
  .kontrol { display: flex; align-items: center; gap: 12px; margin-top: 12px; }
  .kontrol input[type=range] { flex: 1; accent-color: #f5c86b; }
  #waktu { font-size: 13px; color: #b9b9c7; min-width: 96px; text-align: right; font-variant-numeric: tabular-nums; }
  #catatan { margin-top: 10px; font-size: 13px; color: #8f8fa3; line-height: 1.55; }
  #penonton { margin-top: 14px; font-size: 13px; color: #b9b9c7; }
  #penonton b { color: #f2f2f5; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>ATHENIA <span>Nonton</span></h1>
    <div id="status">Menghubungkan…</div>
  </header>
  <div class="bar">
    <input type="url" id="link" placeholder="Tempel link video di sini (mp4, m3u8, YouTube, Twitch, …)">
    <button id="putar">Putar</button>
  </div>
  <div id="layar"><div id="pesan">Tempel link lalu tekan Putar. Semua yang gabung di voice ini nonton dari panel yang sama.</div></div>
  <div class="kontrol" id="kontrol" hidden>
    <button id="playpause" class="ghost">Jeda</button>
    <input type="range" id="seek" min="0" max="1000" value="0">
    <div id="waktu">0:00 / 0:00</div>
  </div>
  <div id="catatan"></div>
  <div id="penonton"></div>
</div>
<script type="module">
const CLIENT_ID = "1577162011429834864";
const diDiscord = location.hostname.endsWith("discordsays.com");
const proxy = diDiscord ? "/.proxy" : "";
const params = new URLSearchParams(location.search);
let instance = params.get("instance") || "tes";
let namaSaya = params.get("name") || "Penonton";
let sayaHost = false;
let urlSekarang = "";
let ws = null;
let menerapkanRemote = false;
let hls = null;

const el = (id) => document.getElementById(id);
const layar = el("layar"), statusEl = el("status"), catatan = el("catatan");

const HOST_DRM = ["netflix.com","disneyplus.com","primevideo.com","vidio.com","crunchyroll.com","max.com","hbomax.com","hulu.com","tv.apple.com","paramountplus.com","peacocktv.com"];
const PLATFORM_LAIN = ["tiktok.com","instagram.com","twitter.com","x.com","facebook.com","fb.watch","kick.com","bilibili.com","b23.tv"];
function hostCocok(host, daftar) { return daftar.some(d => host === d || host.endsWith("." + d)); }
function esc(s) { return s.replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c])); }

function klasifikasi(url) {
  let u;
  try { u = new URL(url); } catch { return { jenis: "tidak" }; }
  if (!/^https?:$/.test(u.protocol)) return { jenis: "tidak" };
  const host = u.hostname.toLowerCase();
  if (hostCocok(host, HOST_DRM)) return { jenis: "drm" };
  const path = u.pathname.toLowerCase();
  if (hostCocok(host, ["youtube.com", "youtu.be"])) {
    let id = u.searchParams.get("v") || "";
    if (!id) { const m = u.pathname.match(/\/(?:shorts|live|embed)\/([\w-]{6,})/) || u.pathname.match(/^\/([\w-]{6,})/); if (m) id = m[1]; }
    return id ? { jenis: "youtube", id } : { jenis: "tidak" };
  }
  if (hostCocok(host, ["twitch.tv"])) {
    const m = u.pathname.match(/^\/videos\/(\d+)/);
    if (m) return { jenis: "twitch", video: m[1] };
    const c = u.pathname.match(/^\/([\w]+)/);
    return c ? { jenis: "twitch", channel: c[1] } : { jenis: "tidak" };
  }
  if (hostCocok(host, ["vimeo.com"])) {
    const m = u.pathname.match(/(\d+)/);
    return m ? { jenis: "vimeo", id: m[1] } : { jenis: "tidak" };
  }
  if (hostCocok(host, ["dailymotion.com", "dai.ly"])) {
    const m = u.pathname.match(/\/video\/([\w]+)/) || u.pathname.match(/^\/([\w]+)/);
    return m ? { jenis: "dailymotion", id: m[1] } : { jenis: "tidak" };
  }
  if (/\.(mp4|webm|mov|m3u8|mkv|mpd)$/.test(path)) return { jenis: "langsung", ext: path.split(".").pop() };
  if (hostCocok(host, PLATFORM_LAIN)) return { jenis: "platform" };
  return { jenis: "tidak" };
}

function tampilPesan(html) {
  if (hls) { hls.destroy(); hls = null; }
  layar.innerHTML = '<div id="pesan">' + html + "</div>";
  el("kontrol").hidden = true;
}

async function muatHlsJs() {
  if (window.Hls) return true;
  const sumber = [proxy + "/cdn/npm/hls.js@1/dist/hls.min.js"];
  if (diDiscord) sumber.push("/.proxy/cdn/npm/hls.js@1/dist/hls.min.js");
  else sumber.push("https://cdn.jsdelivr.net/npm/hls.js@1/dist/hls.min.js");
  for (const src of sumber) {
    try {
      await new Promise((ok, gagal) => {
        const s = document.createElement("script");
        s.src = src; s.onload = ok; s.onerror = gagal;
        document.head.appendChild(s);
      });
      if (window.Hls) return true;
    } catch {}
  }
  return false;
}

async function putarLokal(url, posisi, playing) {
  urlSekarang = url;
  const k = klasifikasi(url);
  catatan.textContent = "";
  if (k.jenis === "drm") {
    tampilPesan("Link itu dari layanan berlangganan ber-DRM, jadi tidak bisa diputar lewat bot ya~ Coba link YouTube, platform publik lain, atau link video langsung (.mp4/.m3u8/dll).");
    return;
  }
  if (k.jenis === "tidak") {
    tampilPesan("Link itu belum kudukung~ Yang bisa: YouTube, Twitch, Vimeo, Dailymotion, atau link video langsung berakhiran .mp4/.mkv/.webm/.mov/.m3u8/.mpd.");
    return;
  }
  if (k.jenis === "platform") {
    tampilPesan('Platform itu tidak mengizinkan videonya diputar di panel ini. <a href="' + esc(url) + '" target="_blank" rel="noopener">Buka link di tab baru</a> ya~');
    return;
  }
  if (k.jenis === "youtube" || k.jenis === "twitch" || k.jenis === "vimeo" || k.jenis === "dailymotion") {
    if (hls) { hls.destroy(); hls = null; }
    let src;
    if (k.jenis === "youtube") src = (diDiscord ? "/.proxy/youtube" : "https://www.youtube-nocookie.com") + "/embed/" + k.id + "?autoplay=1&rel=0";
    else if (k.jenis === "twitch") src = (diDiscord ? "/.proxy/twitch" : "https://player.twitch.tv") + "/?parent=" + location.hostname + (k.video ? "&video=" + k.video : "&channel=" + k.channel) + "&autoplay=true";
    else if (k.jenis === "vimeo") src = (diDiscord ? "/.proxy/vimeo" : "https://player.vimeo.com") + "/video/" + k.id + "?autoplay=1";
    else src = (diDiscord ? "/.proxy/dailymotion" : "https://www.dailymotion.com") + "/embed/video/" + k.id + "?autoplay=1";
    layar.innerHTML = "";
    const f = document.createElement("iframe");
    f.src = src;
    f.allow = "autoplay; fullscreen; encrypted-media; picture-in-picture";
    f.allowFullscreen = true;
    layar.appendChild(f);
    el("kontrol").hidden = true;
    catatan.textContent = "Untuk embed seperti ini yang tersinkron hanya link-nya; play/pause di dalam pemutar tidak bisa dikontrol dari luar, jadi tiap penonton mengatur sendiri di panelnya.";
    return;
  }
  // Video langsung
  layar.innerHTML = "";
  const v = document.createElement("video");
  v.id = "video"; v.controls = false; v.playsInline = true; v.autoplay = true;
  layar.appendChild(v);
  el("kontrol").hidden = false;
  pasangKontrol(v);
  if (k.ext === "m3u8" && !v.canPlayType("application/vnd.apple.mpegurl")) {
    if (await muatHlsJs() && window.Hls.isSupported()) {
      hls = new window.Hls();
      hls.loadSource(url); hls.attachMedia(v);
    } else {
      tampilPesan("Stream HLS (.m3u8) tidak bisa diputar di browser ini. Coba buka Activity dari aplikasi Discord desktop/HP lain ya~");
      return;
    }
  } else {
    if (k.ext === "mkv" || k.ext === "mpd") {
      catatan.textContent = "Catatan: format ." + k.ext + " sering tidak didukung browser; kalau layar hitam, itu batas browser-nya, bukan link-nya.";
    }
    v.src = url;
  }
  v.addEventListener("loadedmetadata", () => {
    if (posisi > 1) { menerapkanRemote = true; v.currentTime = posisi; setTimeout(() => menerapkanRemote = false, 300); }
    if (playing) v.play().catch(() => {});
  }, { once: true });
  v.addEventListener("error", () => {
    catatan.textContent = "Video gagal dimuat. Link langsung harus bisa diakses publik dan mengizinkan diputar dari situs lain (CORS); sebagian CDN memblokir itu.";
  });
}

function fmt(d) {
  if (!isFinite(d) || d < 0) d = 0;
  const m = Math.floor(d / 60), s = Math.floor(d % 60);
  return m + ":" + String(s).padStart(2, "0");
}

function pasangKontrol(v) {
  const btn = el("playpause"), seek = el("seek"), waktu = el("waktu");
  btn.textContent = "Jeda";
  btn.onclick = () => { if (v.paused) v.play(); else v.pause(); };
  seek.oninput = () => {
    if (isFinite(v.duration) && v.duration > 0) v.currentTime = seek.value / 1000 * v.duration;
  };
  v.addEventListener("timeupdate", () => {
    if (isFinite(v.duration) && v.duration > 0) seek.value = Math.round(v.currentTime / v.duration * 1000);
    waktu.textContent = fmt(v.currentTime) + " / " + fmt(v.duration);
  });
  v.addEventListener("play", () => {
    btn.textContent = "Jeda";
    if (sayaHost && !menerapkanRemote) kirim({ type: "play", position: v.currentTime });
  });
  v.addEventListener("pause", () => {
    btn.textContent = "Putar";
    if (sayaHost && !menerapkanRemote) kirim({ type: "pause", position: v.currentTime });
  });
  v.addEventListener("seeked", () => {
    if (sayaHost && !menerapkanRemote) kirim({ type: "seek", position: v.currentTime });
  });
}

function kirim(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

function terapkanState(st) {
  sayaHost = st.host === st.you;
  statusEl.textContent = sayaHost ? "Kamu host" : "Mengikuti host";
  el("link").disabled = !sayaHost;
  el("putar").disabled = !sayaHost;
  el("link").placeholder = sayaHost
    ? "Tempel link video di sini (mp4, m3u8, YouTube, Twitch, …)"
    : "Host yang memilih video; kamu mengikuti";
  const anggota = (st.members || []).filter(Boolean);
  el("penonton").innerHTML = anggota.length
    ? "<b>Penonton (" + anggota.length + "):</b> " + anggota.map(esc).join(", ")
    : "";
  if (!st.url) return;
  const v = document.getElementById("video");
  if (st.url !== urlSekarang) {
    el("link").value = st.url;
    putarLokal(st.url, st.position || 0, st.playing);
    return;
  }
  if (v) {
    menerapkanRemote = true;
    if (Math.abs(v.currentTime - (st.position || 0)) > 2) v.currentTime = st.position || 0;
    if (st.playing && v.paused) v.play().catch(() => {});
    if (!st.playing && !v.paused) v.pause();
    setTimeout(() => menerapkanRemote = false, 300);
  }
}

function sambungWs() {
  const kandidat = diDiscord
    ? ["wss://" + location.host + "/.proxy/ws", "wss://" + location.host + "/ws"]
    : [(location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws"];
  let i = 0;
  const coba = () => {
    ws = new WebSocket(kandidat[i]);
    ws.onopen = () => kirim({ type: "join", instance, name: namaSaya });
    ws.onmessage = (ev) => {
      try { const st = JSON.parse(ev.data); if (st.type === "state") terapkanState(st); } catch {}
    };
    ws.onclose = () => {
      if (i < kandidat.length - 1) { i++; coba(); }
      else { statusEl.textContent = "Koneksi sinkronisasi putus"; setTimeout(sambungWs, 3000); }
    };
    ws.onerror = () => { try { ws.close(); } catch {} };
  };
  coba();
}

el("putar").onclick = () => {
  const url = el("link").value.trim().replace(/^<|>$/g, "");
  if (!url) return;
  putarLokal(url, 0, true);
  if (sayaHost) kirim({ type: "set_url", url });
};
el("link").addEventListener("keydown", (e) => { if (e.key === "Enter") el("putar").click(); });

(async () => {
  if (diDiscord) {
    try {
      const mod = await import("/.proxy/cdn/npm/@discord/embedded-app-sdk@2/+esm");
      const sdk = new mod.DiscordSDK(CLIENT_ID);
      await sdk.ready();
      instance = sdk.instanceId || instance;
    } catch (e) {
      console.warn("SDK Discord gagal dimuat, lanjut mode biasa:", e);
    }
  }
  sambungWs();
})();
</script>
</body>
</html>
"""


# ---------- /nonton — nonton bareng di voice (Activity ATHENIA) ----------
# Semua link yang didukung dibuka sebagai Activity buatan sendiri di voice
# channel pengguna (panel pemutar + sinkronisasi host). Invite Activity
# tidak bisa membawa link, jadi link ditempel lagi di panelnya.
# Layanan berlangganan ber-DRM ditolak.

_HOST_DRM = (
    "netflix.com", "disneyplus.com", "primevideo.com", "vidio.com",
    "crunchyroll.com", "max.com", "hbomax.com", "hulu.com",
    "tv.apple.com", "paramountplus.com", "peacocktv.com",
)

_PLATFORM_NONTON = (
    (("youtube.com", "youtu.be"), "YouTube"),
    (("tiktok.com",), "TikTok"),
    (("instagram.com",), "Instagram"),
    (("twitter.com", "x.com"), "Twitter/X"),
    (("facebook.com", "fb.watch"), "Facebook Watch"),
    (("twitch.tv",), "Twitch"),
    (("kick.com",), "Kick"),
    (("bilibili.com", "b23.tv"), "Bilibili"),
    (("vimeo.com",), "Vimeo"),
    (("dailymotion.com", "dai.ly"), "Dailymotion"),
)

_EKSTENSI_LANGSUNG = (".mp4", ".mkv", ".webm", ".mov", ".m3u8", ".mpd")


def _host_cocok(host: str, daftar: tuple[str, ...]) -> bool:
    return any(host == d or host.endswith("." + d) for d in daftar)


def klasifikasi_link_nonton(url: str) -> tuple[str | None, str | None]:
    """Klasifikasikan link /nonton. Mengembalikan (jenis, label):
    jenis 'youtube' / 'platform' / 'langsung' / 'drm', atau (None, None)
    kalau link tidak dikenal / tidak didukung."""
    try:
        bagian = urllib.parse.urlparse(url)
    except Exception:
        return None, None
    if bagian.scheme not in ("http", "https") or not bagian.hostname:
        return None, None
    host = bagian.hostname.lower()
    if _host_cocok(host, _HOST_DRM):
        return "drm", None
    for daftar_host, label in _PLATFORM_NONTON:
        if _host_cocok(host, daftar_host):
            return ("youtube" if label == "YouTube" else "platform"), label
    # Tautan langsung video/stream (termasuk CDN langsung dan hasil bot
    # File-to-Link Telegram, yang URL-nya berakhiran ekstensi file).
    if bagian.path.lower().endswith(_EKSTENSI_LANGSUNG):
        return "langsung", "Link video langsung"
    return None, None


async def metadata_video(url: str, pakai_cookies: bool = False) -> dict:
    """Ambil metadata video (judul/thumbnail/durasi/pengunggah) via yt-dlp,
    sama seperti jalur link di /play. Kegagalan metadata tidak boleh
    menggagalkan command: kembalikan dict kosong."""
    import subprocess
    import sys

    def _jalankan() -> dict:
        try:
            perintah = [sys.executable, "-m", "yt_dlp", "--no-playlist",
                        "--no-warnings", "--dump-single-json"]
            if pakai_cookies:
                cookies = _file_cookies_youtube()
                if cookies:
                    perintah += ["--cookies", cookies]
            perintah.append(url)
            out = subprocess.run(perintah, capture_output=True, text=True,
                                 timeout=20)
            if out.returncode != 0 or not (out.stdout or "").strip():
                return {}
            data = json.loads(out.stdout)
            if not isinstance(data, dict):
                return {}
            # Playlist/channel: ambil entri pertama kalau ada.
            entri = data.get("entries")
            if isinstance(entri, list) and entri and isinstance(entri[0], dict):
                data = entri[0]
            return {
                "judul": (data.get("title") or "").strip(),
                "thumbnail": (data.get("thumbnail") or "").strip(),
                "durasi": data.get("duration") or 0,
                "live": bool(data.get("is_live")),
                "pengunggah": (data.get("uploader") or data.get("channel") or "").strip(),
            }
        except Exception as e:
            print(f"[nonton] metadata gagal untuk '{url}': {e}")
            return {}

    return await asyncio.to_thread(_jalankan)


@bot.tree.command(name="nonton", description="Nonton bareng di voice channel dari link video (Activity ATHENIA)")
@app_commands.describe(link="Link YouTube / TikTok / platform publik lain / link video langsung (.mp4, .m3u8, ...)")
async def nonton(interaction: discord.Interaction, link: str):
    # Cek voice DULU sebelum defer, pola yang sama seperti /play.
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message(
            "Masuk dulu ke voice channel ya, baru kita bisa nonton bareng~ 📺",
            ephemeral=True,
        )
        return
    link = link.strip().strip("<>")
    jenis, label = klasifikasi_link_nonton(link)
    if jenis == "drm":
        await interaction.response.send_message(
            "Link itu dari layanan berlangganan ber-DRM, jadi tidak bisa "
            "diputar lewat bot ya~ Coba link YouTube, TikTok, platform "
            "publik lain, atau link video langsung (.mp4/.m3u8/dll).",
            ephemeral=True,
        )
        return
    if jenis is None:
        await interaction.response.send_message(
            "Link itu belum kudukung~ Yang bisa: YouTube, TikTok, "
            "Instagram Reels, Twitter/X, Facebook Watch, Twitch, Kick, "
            "Bilibili, Vimeo, Dailymotion, atau link video langsung "
            "berakhiran .mp4/.mkv/.webm/.mov/.m3u8/.mpd.",
            ephemeral=True,
        )
        return
    await interaction.response.defer()
    meta = await metadata_video(link, pakai_cookies=(jenis == "youtube"))
    judul = (meta.get("judul") or f"Video {label}")[:200]
    baris = [f"[{judul}]({link})"]
    if meta.get("pengunggah"):
        baris.append(meta["pengunggah"][:100])
    durasi = "LIVE" if meta.get("live") else (
        format_durasi(int(meta["durasi"])) if meta.get("durasi") else ""
    )
    baris.append(f"{label} • {durasi}" if durasi else label)
    baris.append(f"Diminta oleh {interaction.user.name}")
    embed = discord.Embed(
        title="📺 Nonton Bareng",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    thumbnail = meta.get("thumbnail") or ""
    if thumbnail.startswith("http"):
        embed.set_thumbnail(url=thumbnail)
    view = discord.ui.View(timeout=None)
    # Activity ATHENIA sendiri di voice channel pengguna, untuk semua link
    # yang didukung. Invite tidak bisa membawa link, jadi link ditempel
    # lagi di panel Activity (host yang menempel, penonton mengikuti).
    try:
        invite = await interaction.user.voice.channel.create_invite(
            target_type=discord.InviteTarget.embedded_application,
            target_application_id=ATHENIA_APP_ID,
            max_age=3600,
            unique=True,
        )
    except Exception as e:
        print(f"[nonton] gagal buat invite Activity: {type(e).__name__}: {e}")
        embed.set_footer(
            text="Activity nonton gagal dibuat (mungkin bot tidak punya "
                 "izin Create Invite di voice channel ini), jadi link-nya "
                 "kubuka biasa ya~"
        )
        view.add_item(discord.ui.Button(
            label="Buka link", style=discord.ButtonStyle.link, url=link))
    else:
        embed.set_footer(
            text="Klik Gabung nonton buat masuk panel nonton di voice "
                 "channel ini, lalu tempel lagi link-nya di panel ya~ "
                 "Yang pertama masuk jadi host, yang lain mengikuti."
        )
        view.add_item(discord.ui.Button(
            label="Gabung nonton", style=discord.ButtonStyle.link,
            url=invite.url))
    await interaction.followup.send(embed=embed, view=view)


# ---------- Putar musik dari chat AI (/chat / channel AI) ----------
async def pastikan_player_suara(guild: discord.Guild,
                                voice_channel: discord.VoiceChannel,
                                text_channel: discord.abc.Messageable) -> wavelink.Player | None:
    """Versi pastikan_player() untuk konteks chat (tanpa Interaction):
    pastikan bot join voice_channel yang sama dengan user. Pesan error
    dikirim ke text_channel (bukan followup interaction)."""
    state = get_state(guild.id)
    player = get_player(guild)
    saluran_player = getattr(player, "channel", None)
    if player and player.connected and saluran_player and saluran_player.id == voice_channel.id:
        state.channel_teks = text_channel
        return player
    # Player ada tapi tidak terhubung / di channel lain / state-nya basi:
    # putuskan dulu supaya state voice bersih (pola yang sama seperti
    # pastikan_player).
    if player:
        try:
            await player.disconnect()
        except Exception as e:
            print(f"[voice] gagal disconnect player lama: {e}")
    if not any(
        n.status is wavelink.NodeStatus.CONNECTED
        for n in wavelink.Pool.nodes.values()
    ):
        await text_channel.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~"
        )
        return None
    player = None
    for percobaan in (1, 2):
        try:
            player = await asyncio.wait_for(
                voice_channel.connect(cls=wavelink.Player, nodes=[node_prioritas()]), timeout=30
            )
            break
        except Exception as e:
            print(f"[voice] gagal connect (percobaan {percobaan}): {type(e).__name__}: {e}")
            traceback.print_exc()
            player = None
            lama = get_player(guild)
            if lama:
                try:
                    await lama.disconnect()
                except Exception:
                    pass
            await asyncio.sleep(1)
    if not player:
        await text_channel.send(
            "Tidak bisa masuk voice channel — coba /leave dulu lalu minta lagi ya~"
        )
        return None
    # Antrean jalan otomatis ke lagu berikut (tanpa rekomendasi).
    player.autoplay = wavelink.AutoPlayMode.partial
    await player.set_volume(state.volume)
    # Terapkan lagi efek audio yang aktif di server ini.
    await terapkan_efek(player, state)
    state.channel_teks = text_channel
    return player


async def putar_dari_chat(guild: discord.Guild,
                          voice_channel: discord.VoiceChannel,
                          text_channel: discord.abc.Messageable,
                          requester: discord.Member,
                          masukan: str) -> bool:
    """Putar lagu dari permintaan chat AI (penanda [PUTAR: ...] di balasan
    Gemini). Memakai resolver yang SAMA seperti /play (cari_track /
    ambil_spotify / cari_banyak) — judul biasa, link YouTube, dan link
    Spotify semuanya didukung; bedanya hanya hasil disampaikan sebagai
    pesan teks biasa ke text_channel (bukan followup interaction). Kartu
    'Now Playing' muncul otomatis lewat on_wavelink_track_start.
    Mengembalikan True kalau lagu berhasil masuk antrean."""
    if not wavelink.Pool.nodes:
        await text_channel.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~"
        )
        return False
    player = await pastikan_player_suara(guild, voice_channel, text_channel)
    if not player:
        return False
    requester_id = requester.id
    requester_name = requester.name
    tracks: list[wavelink.Playable] = []
    total = 0
    nama_pl: str | None = None

    m = SPOTIFY_RE.search(masukan)
    if m:
        # Link Spotify dibaca lewat halaman embed publik (tanpa API /
        # Premium), sama seperti /play.
        jenis, sid = m.group(1), m.group(2)
        info_sp, nama_pl, _cover_pl = await ambil_spotify(jenis, sid)
        if not info_sp:
            await text_channel.send(
                "Hmm, link Spotify-nya tidak bisa dibaca. Coba link track / playlist / album lain ya."
            )
            return False
        total = len(info_sp)
        hasil_cari = await cari_banyak([x["query"] for x in info_sp])
        for info, t in zip(info_sp, hasil_cari):
            if not t:
                continue
            isi_extras(
                t, requester_id=requester_id, requester_name=requester_name, judul=info["judul"],
                artis=info["artis"], album=info["album"],
                thumbnail=info["thumbnail"], sumber="spotify", url=info["url"],
            )
            tracks.append(t)
        if not tracks:
            await text_channel.send(
                "Tidak ketemu audio untuk lagu-lagu Spotify itu — Lavalink tidak "
                "merespons. Coba lagi sebentar ya~"
            )
            return False
    elif YOUTUBE_RE.search(masukan) or URL_RE.match(masukan):
        # Link langsung (YouTube / SoundCloud / lainnya) — Lavalink yang resolve.
        daftar, nama_pl = await cari_track(masukan)
        if not daftar:
            await text_channel.send(
                "Link-nya tidak bisa dibuka — mungkin sumbernya sedang memblokir "
                "server bot. Coba lagi sebentar, atau pakai judul lagunya~"
            )
            return False
        daftar = daftar[:100]
        sumber_link = (
            "youtube_music" if YOUTUBE_RE.search(masukan)
            else ("soundcloud" if "soundcloud.com" in masukan else "search")
        )
        for t in daftar:
            isi_extras(t, requester_id=requester_id, requester_name=requester_name, sumber=sumber_link)
        tracks = daftar
        total = len(tracks)
    else:
        daftar, _ = await cari_track(masukan)
        if not daftar:
            await text_channel.send(
                f"Tidak ketemu audio untuk \"{masukan}\" di YouTube Music. "
                "Coba lagi sebentar ya~"
            )
            return False
        t = daftar[0]
        isi_extras(t, requester_id=requester_id, requester_name=requester_name, sumber="youtube_music")
        tracks = [t]
        total = 1

    was_playing = player.playing or player.paused
    player.queue.put(tracks)
    if not was_playing and len(player.queue) > 0:
        pertama = player.queue.get()
        await player.play(pertama)

    if len(tracks) == 1:
        info = info_track(tracks[0])
        if was_playing:
            await text_channel.send(
                f"Ditambahkan ke antrean: **{info['judul']}** — {info['artis']}~"
            )
        else:
            await text_channel.send(
                f"Memutar **{info['judul']}** — {info['artis']}~"
            )
    else:
        tambahan = f" ({total - len(tracks)} tidak ketemu)" if total > len(tracks) else ""
        await text_channel.send(
            f"Nambahin playlist **{nama_pl or 'Playlist'}** ({len(tracks)} lagu) "
            f"ke antrean~{tambahan}"
        )
    return True


def _parse_sse_chat(teks: str) -> str:
    """Parse balasan chat dari respons SSE (text/event-stream).

    9Router mengembalikan streaming SSE untuk sebagian model walaupun
    request tidak minta streaming: baris-baris 'data: {...}' berisi
    potongan choices[0].delta.content (atau message.content). Gabungkan
    semua potongan jadi satu balasan. Raise kalau tidak ada isi."""
    isi = []
    for baris in teks.splitlines():
        baris = baris.strip()
        if not baris.startswith("data:"):
            continue
        data = baris[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            potongan = json.loads(data)
        except ValueError:
            continue
        for pilihan in potongan.get("choices", []):
            delta = pilihan.get("delta") or {}
            if delta.get("content"):
                isi.append(delta["content"])
            pesan = pilihan.get("message") or {}
            if pesan.get("content"):
                isi.append(pesan["content"])
    hasil = "".join(isi).strip()
    if not hasil:
        raise RuntimeError("9Router SSE kosong: tidak ada potongan content")
    return hasil


async def _jawab_chat_via_router(pesan: str, nama: str | None,
                                username: str | None, riwayat: list,
                                model: str,
                                sistem: str | None = None) -> str:
    """Jawab lewat 9Router (OpenAI-compatible /chat/completions) dengan satu
    model tertentu. Format pesan sama seperti jalur Gemini: system instruction
    per user, riwayat user diawali display name, lalu pesan baru. `sistem`
    meng-override system prompt default (dipakai /belajar-coding yang
    personanya lembut). Raise kalau 9Router mengembalikan status bukan 200
    atau responsnya tidak lengkap."""
    import aiohttp

    pesan_openai = [
        {
            "role": "system",
            "content": sistem if sistem is not None
            else _instruksi_pengguna(nama, username),
        }
    ]
    for m in riwayat:
        isi = m["content"]
        if m["role"] == "user" and nama:
            isi = f"{nama}: {isi}"
        pesan_openai.append({"role": m["role"], "content": isi})
    pesan_openai.append(
        {"role": "user", "content": f"{nama}: {pesan}" if nama else pesan}
    )
    async with aiohttp.ClientSession() as sesi:
        async with sesi.post(
            f"{ROUTER_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {ROUTER_API_KEY}"},
            json={"model": model, "messages": pesan_openai, "stream": False},
            timeout=aiohttp.ClientTimeout(total=45),
        ) as resp:
            if resp.status != 200:
                raise RuntimeError(
                    f"9Router HTTP {resp.status}: {(await resp.text())[:200]}"
                )
            tipe = resp.headers.get("Content-Type", "")
            if "text/event-stream" in tipe:
                return _parse_sse_chat(await resp.text())
            data = await resp.json()
    return data["choices"][0]["message"]["content"].strip()


# ---------- Chat AI (/chat + /lupa) ----------
async def _jawab_chat(user_id: int, pesan: str, nama: str | None = None,
                    username: str | None = None,
                    model_list: list[str] | None = None,
                    memori: dict[int, deque] | None = None,
                    mode: str = "chat") -> str:
    """Jawab pesan user — UTAMA lewat 9Router (gateway di HP), mencoba model
    di `model_list` satu per satu (failover); kalau semua gagal, fallback
    ke Gemini langsung. Default: model_list=ROUTER_MODELS, memori=memori_chat,
    mode="chat" (persona tengil / clingy / blak-blakan).
    Mode "coding" (dipakai /belajar-coding): model_list=ROUTER_MODELS_CODING,
    memori=memori_coding, dan persona ikut PROVIDER yang menjawab — model
    OpenRouter pakai prompt tutor yang lembut, model lain (Agnes, Groq,
    Gemini) pakai prompt tutor yang tengil. Riwayat diubah ke
    format chat: role 'assistant' tetap, pesan pertama riwayat boleh apa
    saja (tidak seperti Gemini yang menolak riwayat diawali 'model').
    Riwayat sudah terpisah per user_id, dan setiap pesan user di riwayat
    diawali nama display name-nya supaya AI tahu siapa pembicaranya."""
    if model_list is None:
        model_list = ROUTER_MODELS
    if memori is None:
        memori = memori_chat

    def _sistem(model: str) -> str:
        if mode == "coding":
            return _instruksi_coding(
                nama, username, lembut=model.startswith("openrouter/"))
        return _instruksi_pengguna(nama, username)

    if ROUTER_API_KEY:
        gagal = []
        for model in model_list:
            try:
                return await _jawab_chat_via_router(
                    pesan, nama, username, memori[user_id], model,
                    sistem=_sistem(model),
                )
            except Exception as e:
                gagal.append(f"{model}: {e}")
                print(f"[chat] 9Router model {model} gagal: {e}")
        print(
            "[chat] 9Router semua model gagal, fallback ke Gemini langsung: "
            + "; ".join(gagal)
        )
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=GEMINI_API_KEY)
    riwayat_gemini = []
    for m in memori[user_id]:
        isi = m["content"]
        if m["role"] == "user" and nama:
            isi = f"{nama}: {isi}"
        peran = "user" if m["role"] == "user" else "model"
        riwayat_gemini.append(
            types.Content(role=peran, parts=[types.Part(text=isi)])
        )
    while riwayat_gemini and riwayat_gemini[0].role == "model":
        riwayat_gemini.pop(0)
    chat = client.aio.chats.create(
        model=GEMINI_MODEL,
        config=types.GenerateContentConfig(
            system_instruction=_sistem("gemini")
        ),
        history=riwayat_gemini,
    )
    resp = await chat.send_message(f"{nama}: {pesan}" if nama else pesan)
    return resp.text.strip()


async def _jawab_coding(user_id: int, pesan: str, nama: str | None = None,
                        username: str | None = None) -> str:
    """Jawab pertanyaan coding (/belajar-coding) — OpenRouter dulu (persona
    tutor lembut), lalu Agnes dan Groq (persona tutor tengil), lalu Gemini
    langsung. Persona ikut provider yang menjawab, bukan command-nya."""
    return await _jawab_chat(
        user_id, pesan, nama=nama, username=username,
        model_list=ROUTER_MODELS_CODING, memori=memori_coding, mode="coding",
    )


@bot.tree.command(name="chat", description="Ngobrol dengan ATHENIA (AI: tengil, clingy, blak-blakan)")
@app_commands.describe(pesan="Apa yang mau kamu tanyakan / obrolin (maks. 500 karakter)")
async def chat_cmd(interaction: discord.Interaction, pesan: str):
    pesan = pesan.strip()
    if not pesan:
        await interaction.response.send_message(
            "Ehh, pesannya kosong dong~ ketik sesuatu dulu ya.", ephemeral=True
        )
        return
    if len(pesan) > 500:
        await interaction.response.send_message(
            "Kepanjangan, say — maksimal 500 karakter aja ya.", ephemeral=True
        )
        return
    if not _ada_otak_chat():
        await interaction.response.send_message(
            "Ehh, otak ngobrolku belum dipasang nih — API key Gemini belum ada di bot. "
            "Bilangin Dika dulu ya, suruh pasangin~",
            ephemeral=True,
        )
        return
    sekarang = time.time()
    terakhir = _waktu_chat_terakhir.get(interaction.user.id, 0)
    if sekarang - terakhir < CHAT_COOLDOWN_DETIK:
        await interaction.response.send_message(
            "Sabarrr, aku baru jawab tadi — kasih jeda 3 detik dulu ya~",
            ephemeral=True,
        )
        return
    _waktu_chat_terakhir[interaction.user.id] = sekarang
    await interaction.response.defer()
    try:
        balasan = await _jawab_chat(
            interaction.user.id, pesan,
            nama=interaction.user.display_name,
            username=interaction.user.name,
        )
    except Exception as e:
        print(f"[chat] Gemini gagal: {e}")
        await interaction.followup.send(
            "Aduh, otakku lagi nge-lag nih — coba tanya lagi bentar lagi ya~"
        )
        return
    # Penanda [PUTAR: ...] dari Gemini = user minta lagu diputar.
    # Penandanya dihapus dari balasan yang terlihat, lalu lagunya
    # BENAR-BENAR diputar (bukan cuma dijawab teks).
    teks, query_putar = _ambil_perintah_putar(balasan)
    if not teks:
        teks = "Siap, aku puterin~"
    memori_chat[interaction.user.id].append({"role": "user", "content": pesan})
    memori_chat[interaction.user.id].append({"role": "assistant", "content": teks})
    await interaction.followup.send(teks[:MAX_CHAT_REPLY])
    if query_putar:
        if interaction.guild is None:
            await interaction.followup.send(
                "Di DM aku nggak bisa muterin lagu nih — main di server aja, "
                "ajak aku ke voice channel di sana~"
            )
            return
        voice_state = interaction.user.voice
        voice_channel = voice_state.channel if voice_state else None
        if not voice_channel:
            await interaction.followup.send(
                f"Eh tapi {interaction.user.display_name}, kamu belum masuk voice "
                "channel nih — masuk dulu, baru aku bisa muterin lagunya~"
            )
            return
        try:
            await putar_dari_chat(
                interaction.guild, voice_channel, interaction.channel,
                interaction.user, query_putar,
            )
        except Exception as e:
            print(f"[chat] gagal putar dari /chat: {e}")
            traceback.print_exc()
            await interaction.followup.send(
                "Aduh, lagunya gagal diputar nih — coba /play langsung aja ya~"
            )


@bot.tree.command(name="lupa", description="Hapus ingatan obrolan dan belajar codingmu dengan ATHENIA")
async def lupa_cmd(interaction: discord.Interaction):
    memori_chat.pop(interaction.user.id, None)
    memori_coding.pop(interaction.user.id, None)
    await interaction.response.send_message(
        "Oke, obrolan kita sebelumnya sudah aku lupain~ Mulai dari awal lagi ya!",
        ephemeral=True,
    )


# ---------- Belajar coding (/belajar-coding, khusus pemilik bot) ----------
@bot.tree.command(name="belajar-coding", description="Belajar coding dengan ATHENIA (tutor lembut via OpenRouter) — khusus Dika")
@app_commands.describe(pertanyaan="Pertanyaan coding kamu (maks. 1000 karakter)")
async def belajar_coding_cmd(interaction: discord.Interaction, pertanyaan: str):
    pertanyaan = pertanyaan.strip()
    if not pertanyaan:
        await interaction.response.send_message(
            "Ehh, pertanyaannya kosong~ ketik dulu ya.", ephemeral=True
        )
        return
    if len(pertanyaan) > 1000:
        await interaction.response.send_message(
            "Kepanjangan — maksimal 1000 karakter aja ya.", ephemeral=True
        )
        return
    if not _boleh_belajar_coding(interaction.user.id, interaction.user.name):
        await interaction.response.send_message(
            "Maaf, command ini cuma bisa dipakai sama Dika (pemilik bot).",
            ephemeral=True,
        )
        return
    if not _ada_otak_chat():
        await interaction.response.send_message(
            "Ehh, otak ngobrolku belum dipasang nih — API key Gemini belum ada di bot. "
            "Bilangin Dika dulu ya, suruh pasangin~",
            ephemeral=True,
        )
        return
    sekarang = time.time()
    terakhir = _waktu_coding_terakhir.get(interaction.user.id, 0)
    if sekarang - terakhir < CHAT_COOLDOWN_DETIK:
        await interaction.response.send_message(
            "Sabar dulu ya — kasih jeda 3 detik sebelum tanya lagi~",
            ephemeral=True,
        )
        return
    _waktu_coding_terakhir[interaction.user.id] = sekarang
    await interaction.response.defer()
    try:
        balasan = await _jawab_coding(
            interaction.user.id, pertanyaan,
            nama=interaction.user.display_name,
            username=interaction.user.name,
        )
    except Exception as e:
        print(f"[coding] gagal: {e}")
        await interaction.followup.send(
            "Aduh, aku lagi nggak bisa jawab nih — coba tanya lagi bentar lagi ya~"
        )
        return
    if not balasan.strip():
        balasan = "Hmm, aku nggak dapat jawaban nih — coba tanya dengan kata lain ya~"
    memori_coding[interaction.user.id].append(
        {"role": "user", "content": pertanyaan})
    memori_coding[interaction.user.id].append(
        {"role": "assistant", "content": balasan})
    # Jawaban coding bisa panjang (contoh kode) — kirim berpotongan.
    for potongan in _potong_pesan(balasan):
        await interaction.followup.send(potongan)


# ---------- Channel AI (auto-balas tanpa /chat) ----------
@bot.tree.command(name="setaichannel", description="Atur channel AI: ATHENIA auto-balas semua pesan di channel itu (1 channel per server)")
@app_commands.describe(channel="Channel yang mau dijadikan channel AI")
@app_commands.default_permissions(manage_guild=True)
async def setaichannel_cmd(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        await interaction.response.send_message(
            "Perintah ini cuma bisa dipakai di server ya~", ephemeral=True
        )
        return
    if not _ada_otak_chat():
        await interaction.response.send_message(
            "Ehh, otak ngobrolku belum dipasang nih — API key Gemini belum ada di bot. "
            "Bilangin Dika dulu ya, suruh pasangin~",
            ephemeral=True,
        )
        return
    aichannel_data[str(interaction.guild.id)] = channel.id
    simpan_aichannel()
    await interaction.response.send_message(
        f"Oke, mulai sekarang aku bakal auto-balas semua pesan di {channel.mention}~ "
        "Tidak perlu /chat lagi di channel itu. Kalau mau ganti channel, tinggal "
        "/setaichannel lagi; kalau mau matiin, pakai /unsetaichannel."
    )


@bot.tree.command(name="aichannel", description="Lihat channel AI yang sedang aktif di server ini")
async def aichannel_cmd(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "Perintah ini cuma bisa dipakai di server ya~", ephemeral=True
        )
        return
    cid = aichannel_server(interaction.guild.id)
    if not cid:
        await interaction.response.send_message(
            "Belum ada channel AI di server ini — atur dulu pakai /setaichannel #channel ya~",
            ephemeral=True,
        )
        return
    channel = interaction.guild.get_channel(cid)
    if channel is None:
        await interaction.response.send_message(
            "Channel AI yang dulu disetel sudah tidak ada — atur ulang pakai /setaichannel #channel ya~",
            ephemeral=True,
        )
        return
    await interaction.response.send_message(
        f"Channel AI di server ini: {channel.mention} — aku auto-balas semua pesan di sana~",
        ephemeral=True,
    )


@bot.tree.command(name="unsetaichannel", description="Matikan auto-balas AI di server ini")
@app_commands.default_permissions(manage_guild=True)
async def unsetaichannel_cmd(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "Perintah ini cuma bisa dipakai di server ya~", ephemeral=True
        )
        return
    if str(interaction.guild.id) in aichannel_data:
        aichannel_data.pop(str(interaction.guild.id))
        simpan_aichannel()
        await interaction.response.send_message(
            "Oke, auto-balas AI dimatikan di server ini. /chat tetap bisa dipakai seperti biasa~"
        )
    else:
        await interaction.response.send_message(
            "Belum ada channel AI di server ini kok~", ephemeral=True
        )


# ---------- Chat antar-server (global chat) ----------
@bot.tree.command(name="setglobalchat", description="Gabung chat antar-server: pesan di channel ini diteruskan ke semua server yang ikut")
@app_commands.describe(channel="Channel yang mau dijadikan channel global chat")
@app_commands.default_permissions(manage_guild=True)
async def setglobalchat_cmd(interaction: discord.Interaction, channel: discord.TextChannel):
    if not interaction.guild:
        await interaction.response.send_message(
            "Perintah ini cuma bisa dipakai di server ya~", ephemeral=True
        )
        return
    globalchat_data[str(interaction.guild.id)] = channel.id
    simpan_globalchat()
    await interaction.response.send_message(
        f"Oke, server ini sekarang gabung chat antar-server lewat {channel.mention}~ "
        "Semua pesan di channel itu bakal diteruskan ke server lain yang ikut, "
        "dan pesan dari server lain bakal muncul di sini. Kalau mau ganti channel, "
        "tinggal /setglobalchat lagi; kalau mau keluar, pakai /unsetglobalchat."
    )


@bot.tree.command(name="globalchat", description="Lihat channel chat antar-server yang sedang aktif di server ini")
async def globalchat_cmd(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "Perintah ini cuma bisa dipakai di server ya~", ephemeral=True
        )
        return
    cid = globalchat_server(interaction.guild.id)
    if not cid:
        await interaction.response.send_message(
            "Server ini belum gabung chat antar-server — atur dulu pakai /setglobalchat #channel ya~",
            ephemeral=True,
        )
        return
    channel = interaction.guild.get_channel(cid)
    if channel is None:
        await interaction.response.send_message(
            "Channel global chat yang dulu disetel sudah tidak ada — atur ulang pakai /setglobalchat #channel ya~",
            ephemeral=True,
        )
        return
    jumlah = len(globalchat_data)
    await interaction.response.send_message(
        f"Channel global chat di server ini: {channel.mention} — terhubung dengan {jumlah} server yang ikut~",
        ephemeral=True,
    )


@bot.tree.command(name="unsetglobalchat", description="Keluar dari chat antar-server di server ini")
@app_commands.default_permissions(manage_guild=True)
async def unsetglobalchat_cmd(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "Perintah ini cuma bisa dipakai di server ya~", ephemeral=True
        )
        return
    if str(interaction.guild.id) in globalchat_data:
        globalchat_data.pop(str(interaction.guild.id))
        simpan_globalchat()
        await interaction.response.send_message(
            "Oke, server ini keluar dari chat antar-server. Pesan di sini tidak lagi diteruskan ke server lain~"
        )
    else:
        await interaction.response.send_message(
            "Server ini belum gabung chat antar-server kok~", ephemeral=True
        )


_tautan_server_cache: dict[int, str] = {}


def _tombol_server(nama_server: str, tautan: str) -> discord.ui.View:
    """Satu tombol tautan berlabel nama server (tanpa embed) — seperti
    tombol nama server di channel global chat lain."""
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        label=nama_server[:80], url=tautan, style=discord.ButtonStyle.link))
    return view


async def _tautan_server(guild, channel) -> str:
    """Tautan untuk tombol nama server: invite permanen ke channel asal
    kalau bot bisa membuatnya, kalau tidak tautan langsung ke channel
    (hanya berfungsi untuk member server itu). Disimpan per server."""
    cached = _tautan_server_cache.get(guild.id)
    if cached:
        return cached
    try:
        invite = await channel.create_invite(max_age=0, max_uses=0)
        _tautan_server_cache[guild.id] = invite.url
        return invite.url
    except Exception as e:
        print(f"[globalchat] tidak bisa buat invite guild={guild.id}: {e}")
    tautan = f"https://discord.com/channels/{guild.id}/{channel.id}"
    _tautan_server_cache[guild.id] = tautan
    return tautan


def _embed_balasan(author: str, cuplikan: str) -> discord.Embed | None:
    """Kotak 'Replying to ...' di bawah pesan balasan (seperti di channel
    global chat lain): nama pengirim pesan asli + kutipan isinya.
    Kembalikan None kalau tidak ada info untuk ditampilkan."""
    if not author and not cuplikan:
        return None
    teks = f"**Replying to {author}:**\n" if author else ""
    if cuplikan:
        dikutip = "\n".join(("> " + b) if b.strip() else ">" for b in cuplikan.split("\n"))
        teks += dikutip
    return discord.Embed(description=teks)


async def _webhook_global(channel: discord.TextChannel) -> discord.Webhook | None:
    """Webhook ATHENIA Global Chat di channel tujuan (dicari dulu, dibuat
    kalau belum ada, lalu dipakai ulang). Butuh izin Manage Webhooks;
    kalau tidak ada, kembalikan None supaya pemanggil jatuh ke embed."""
    wh = _webhook_global_cache.get(channel.id)
    if wh is not None:
        return wh
    try:
        for w in await channel.webhooks():
            if w.user is not None and bot.user is not None and w.user.id == bot.user.id:
                _webhook_global_cache[channel.id] = w
                return w
        w = await channel.create_webhook(name="ATHENIA Global Chat")
        _webhook_global_cache[channel.id] = w
        return w
    except Exception as e:
        print(f"[globalchat] webhook tidak bisa dipakai di channel={channel.id}: {e}")
        return None


async def _kirim_relay_webhook(tujuan, message: discord.Message, isi: str, view: discord.ui.View, embed_balasan: discord.Embed | None = None) -> discord.Message | None:
    """Kirim relay lewat webhook supaya nama + foto pengirim tetap user
    aslinya, dengan tombol nama server di bawah pesan (dan kotak 'Replying
    to ...' kalau ini balasan). Kembalikan Message yang terkirim (butuh
    wait=True supaya id-nya bisa dicatat untuk balasan), atau None kalau
    webhook tidak tersedia/gagal."""
    wh = await _webhook_global(tujuan)
    if wh is None:
        return None
    try:
        kwargs: dict = {
            "content": isi if isi else "(lampiran)",
            "username": message.author.display_name,
            "avatar_url": message.author.display_avatar.url,
            "view": view,
            "wait": True,
        }
        if embed_balasan is not None:
            # Jangan pernah meneruskan embeds=None: discord.py menghitung
            # len(embeds) dan None membuat wh.send() jatuh (TypeError).
            kwargs["embeds"] = [embed_balasan]
        terkirim = await wh.send(**kwargs)
        return terkirim
    except Exception as e:
        print(f"[globalchat] gagal kirim webhook ke channel={tujuan.id}: {e}")
        _webhook_global_cache.pop(tujuan.id, None)
        return None


async def _teruskan_globalchat(message: discord.Message) -> None:
    """Teruskan pesan dari channel global satu server ke channel global
    semua server lain yang ikut. Jalur utama: webhook — pesan terkirim
    dengan nama + foto pengirim aslinya, tombol nama server di bawah
    pesan (tanpa embed). Kalau webhook tidak bisa (tidak ada izin Manage
    Webhooks), jatuh ke pesan biasa dari bot dengan nama pengirim di
    depannya + tombol yang sama. Balasan ke pesan relay menampilkan kotak
    'Replying to ...' berisi nama pengirim asli + kutipan pesannya (gaya
    channel global chat lain). @everyone/@here dinetralkan supaya tidak
    nge-ping semua server. Pesan bot sendiri tidak pernah diteruskan
    (anti-loop)."""
    if message.author.bot or message.webhook_id is not None:
        return
    isi = message.content.strip()
    if isi.startswith("/"):
        return
    if not isi and not message.attachments:
        return
    sekarang = time.time()
    terakhir = _waktu_globalchat_terakhir.get(message.author.id, 0)
    if sekarang - terakhir < GLOBALCHAT_COOLDOWN_DETIK:
        return
    _waktu_globalchat_terakhir[message.author.id] = sekarang
    isi = _bersihkan_teks_relay(isi)
    cuplikan = (isi[:200] + "…") if len(isi) > 200 else (isi if isi else "(lampiran)")
    lampiran = list(message.attachments[:4])
    if lampiran:
        tautan = "\n".join(a.url for a in lampiran)
        isi = (isi + "\n" + tautan).strip()[:2000]
    # Kalau ini balasan ke pesan yang pernah di-relay, siapkan kotak
    # "Replying to ..." dari data pesan aslinya.
    embed_balasan = None
    ref_id = message.reference.message_id if message.reference else None
    if ref_id is not None:
        kunci_grup = msg_to_group.get(str(ref_id))
        if kunci_grup is not None:
            grup = reply_map.get(kunci_grup, {})
            embed_balasan = _embed_balasan(grup.get("author", ""), grup.get("isi", ""))
        elif (message.reference.resolved is not None
                and isinstance(message.reference.resolved, discord.Message)):
            r = message.reference.resolved
            teks_r = r.content.strip()
            cuplikan_r = (teks_r[:200] + "…") if len(teks_r) > 200 else (teks_r or "(lampiran)")
            embed_balasan = _embed_balasan(r.author.display_name, cuplikan_r)
    grup_baru: dict = {
        "author": message.author.display_name,
        "isi": cuplikan,
        "salinan": {str(message.guild.id): message.id},
    }
    reply_map[str(message.id)] = grup_baru
    msg_to_group[str(message.id)] = str(message.id)
    tautan = await _tautan_server(message.guild, message.channel)
    for gid_str, cid in list(globalchat_data.items()):
        gid = int(gid_str)
        if gid == message.guild.id:
            continue
        try:
            tujuan = bot.get_channel(int(cid))
            if tujuan is None:
                tujuan = await bot.fetch_channel(int(cid))
        except Exception as e:
            print(f"[globalchat] channel tujuan tidak ketemu guild={gid} channel={cid}: {e}")
            continue
        terkirim = await _kirim_relay_webhook(
            tujuan, message, isi, _tombol_server(message.guild.name, tautan),
            embed_balasan)
        if terkirim is not None:
            grup_baru["salinan"][gid_str] = terkirim.id
            msg_to_group[str(terkirim.id)] = str(message.id)
            continue
        try:
            # Fallback tanpa webhook: profil pengirim tetap tampil lewat
            # author embed (nama + foto), karena pesan biasa tidak bisa
            # memakai nama/avatar pengirim seperti webhook.
            embed_profil = discord.Embed(description=isi if isi else "(lampiran)")
            embed_profil.set_author(
                name=message.author.display_name,
                icon_url=message.author.display_avatar.url,
            )
            daftar_embed = [embed_profil]
            if embed_balasan is not None:
                daftar_embed.append(embed_balasan)
            terkirim_biasa = await tujuan.send(
                embeds=daftar_embed,
                view=_tombol_server(message.guild.name, tautan),
            )
            grup_baru["salinan"][gid_str] = terkirim_biasa.id
            msg_to_group[str(terkirim_biasa.id)] = str(message.id)
        except Exception as e:
            print(f"[globalchat] gagal kirim ke guild={gid} channel={cid}: {e}")
    _rapikan_reply_map()
    simpan_reply_map()


@bot.event
async def on_message(message: discord.Message):
    """1) Chat antar-server: pesan di channel global diteruskan ke semua
    server lain yang ikut. 2) Auto-balas di channel AI: setiap pesan manusia
    di channel yang disetel per server dijawab lewat Gemini (persona +
    memori sama seperti /chat). Diam-diam dilewati kalau: DM, dari bot,
    pesan kosong, perintah slash, bukan channel AI/global, atau masih dalam
    cooldown (tanpa spam balasan)."""
    if message.guild is None or message.author.bot:
        return
    # Chat antar-server dulu — tidak menghentikan auto-balas AI di bawah
    # (channel yang sama bisa merangkap jadi channel AI + channel global).
    if globalchat_server(message.guild.id) == message.channel.id:
        try:
            await _teruskan_globalchat(message)
        except Exception as e:
            print(f"[globalchat] gagal teruskan pesan: {e}")
    if not message.content.strip():
        return
    if message.content.strip().startswith("/"):
        return
    if aichannel_server(message.guild.id) != message.channel.id:
        return
    if not _ada_otak_chat():
        return
    sekarang = time.time()
    terakhir = _waktu_chat_terakhir.get(message.author.id, 0)
    if sekarang - terakhir < CHAT_COOLDOWN_DETIK:
        return
    _waktu_chat_terakhir[message.author.id] = sekarang
    pesan = message.content.strip()[:500]
    try:
        async with message.channel.typing():
            balasan = await _jawab_chat(
                message.author.id, pesan,
                nama=message.author.display_name,
                username=message.author.name,
            )
    except Exception as e:
        print(f"[chat] Gemini gagal (channel AI): {e}")
        await message.reply(
            "Aduh, otakku lagi nge-lag nih — coba tanya lagi bentar lagi ya~",
            mention_author=False,
        )
        return
    # Penanda [PUTAR: ...] dari Gemini = user minta lagu diputar.
    # Penandanya dihapus dari balasan yang terlihat, lalu lagunya
    # BENAR-BENAR diputar (bukan cuma dijawab teks).
    teks, query_putar = _ambil_perintah_putar(balasan)
    if not teks:
        teks = "Siap, aku puterin~"
    memori_chat[message.author.id].append({"role": "user", "content": pesan})
    memori_chat[message.author.id].append({"role": "assistant", "content": teks})
    await message.reply(teks[:MAX_CHAT_REPLY], mention_author=False)
    if query_putar:
        voice_state = message.author.voice
        voice_channel = voice_state.channel if voice_state else None
        if not voice_channel:
            await message.reply(
                f"Eh tapi {message.author.display_name}, kamu belum masuk voice "
                "channel nih — masuk dulu, baru aku bisa muterin lagunya~",
                mention_author=False,
            )
            return
        try:
            await putar_dari_chat(
                message.guild, voice_channel, message.channel,
                message.author, query_putar,
            )
        except Exception as e:
            print(f"[chat] gagal putar dari channel AI: {e}")
            traceback.print_exc()
            await message.reply(
                "Aduh, lagunya gagal diputar nih — coba /play langsung aja ya~",
                mention_author=False,
            )


# ---------- Music card (JPG ala kartu ID) ----------
# Gaya kartu referensi: header maroon, latar krem, foto kiri, nama besar
# maroon, label kecil, pill NUMBER emas, QR profil Discord, footer kecil.
# Foto diambil dari foto profil Discord member yang dibuatkan kartunya.
WARNA_KARTU = {
    "maroon": (122, 30, 30),
    "emas": (217, 164, 65),
    "krem": (246, 240, 221),
    "ink": (17, 17, 17),
    "abu": (90, 82, 70),
    "putih": (255, 255, 255),
}
FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]
FONT_BIASA_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _font_kartu(bold: bool, size: int):
    """Font DejaVu (di-install di container via Dockerfile);
    fallback ke font default Pillow kalau tidak ketemu."""
    for path in FONT_BOLD_CANDIDATES if bold else FONT_BIASA_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _pasang_teks(draw, teks, bold, ukuran_awal, ukuran_min, lebar_maks):
    """Kecilkan font sampai teks muat dalam lebar_maks; kembalikan font."""
    ukuran = ukuran_awal
    while ukuran > ukuran_min:
        f = _font_kartu(bold, ukuran)
        if draw.textlength(teks, font=f) <= lebar_maks:
            return f
        ukuran -= 4
    return _font_kartu(bold, ukuran_min)


def _bagi_baris(draw, teks, bold, ukuran, lebar_maks, maks_baris=2):
    """Bagi teks jadi beberapa baris (per kata), maksimal maks_baris baris.
    Baris terakhir dipotong dengan '…' kalau masih kepanjangan."""
    f = _font_kartu(bold, ukuran)
    kata = teks.split()
    baris, kini = [], ""
    terpotong = False
    for k in kata:
        coba = (kini + " " + k).strip()
        if draw.textlength(coba, font=f) <= lebar_maks:
            kini = coba
        else:
            if kini:
                baris.append(kini)
            kini = k
            if len(baris) >= maks_baris:
                terpotong = True
                break
    if kini and len(baris) < maks_baris:
        baris.append(kini)
    if terpotong and baris:
        # Ada kata yang terpotong karena batas baris — tandai dengan "…".
        while baris and draw.textlength(baris[-1] + "…", font=f) > lebar_maks:
            baris[-1] = baris[-1][:-1].rstrip()
            if not baris[-1]:
                break
        if baris:
            baris[-1] = baris[-1] + "…"
    while baris and draw.textlength(baris[-1], font=f) > lebar_maks:
        baris[-1] = baris[-1][:-4].rstrip() + "…"
        if len(baris[-1]) <= 1:
            break
    return f, baris


def _sudut_bulat(img, radius):
    """Beri sudut membulat pada gambar RGBA."""
    mask = Image.new("L", img.size, 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle(
        [0, 0, img.size[0] - 1, img.size[1] - 1], radius=radius, fill=255
    )
    img.putalpha(mask)
    return img


async def _ambil_avatar(member):
    """Unduh foto profil Discord member (512px, PNG);
    fallback kotak maroon kalau gagal."""
    try:
        data = await member.display_avatar.with_format("png").with_size(512).read()
        return Image.open(io.BytesIO(data)).convert("RGB")
    except Exception as e:
        print(f"[musiccard] gagal unduh avatar: {e}")
        return Image.new("RGB", (512, 512), WARNA_KARTU["maroon"])


def _buat_qr(url, ukuran):
    qr = qrcode.QRCode(border=1)
    qr.add_data(url)
    qr.make()
    img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
    return img.resize((ukuran, ukuran), Image.LANCZOS)


def render_music_card(nama, lagu, artis, member, avatar_img, spotify=None, playlist=None):
    """Render kartu musik 1200x750 ala kartu ID; kembalikan bytes JPG."""
    W, H = 1200, 750
    M = WARNA_KARTU["maroon"]
    kartu = Image.new("RGB", (W, H), WARNA_KARTU["krem"])
    draw = ImageDraw.Draw(kartu)

    # Header maroon + garis emas.
    draw.rectangle([0, 0, W, 96], fill=M)
    draw.rectangle([0, 96, W, 102], fill=WARNA_KARTU["emas"])
    draw.text((48, 18), "MUSIC CARD", font=_font_kartu(True, 58), fill=WARNA_KARTU["putih"])
    sub = "ATHENIA"
    f_sub = _font_kartu(True, 26)
    draw.text(
        (W - 48 - draw.textlength(sub, font=f_sub), 34),
        sub,
        font=f_sub,
        fill=WARNA_KARTU["putih"],
    )

    # Foto profil (kiri, sudut membulat + border maroon).
    foto = avatar_img.copy()
    sisi = min(foto.size)
    kiri, atas = (foto.size[0] - sisi) // 2, (foto.size[1] - sisi) // 2
    foto = foto.crop((kiri, atas, kiri + sisi, atas + sisi)).resize(
        (300, 300), Image.LANCZOS
    )
    foto = _sudut_bulat(foto.convert("RGBA"), 18)
    bingkai = Image.new("RGBA", (312, 312), (0, 0, 0, 0))
    ImageDraw.Draw(bingkai).rounded_rectangle(
        [0, 0, 311, 311], radius=22, fill=M + (255,)
    )
    kartu.paste(bingkai, (42, 134), bingkai)
    kartu.paste(foto, (48, 140), foto)

    # QR profil Discord (kanan atas).
    qr = _buat_qr(f"https://discord.com/users/{member.id}", 150)
    draw.rounded_rectangle(
        [996, 134, 1152, 290], radius=12, fill=WARNA_KARTU["putih"], outline=M, width=4
    )
    kartu.paste(qr, (1002, 140))

    # Blok teks.
    x0, x1 = 396, 980
    lebar = x1 - x0
    draw.text((x0, 140), "N A M E", font=_font_kartu(True, 24), fill=WARNA_KARTU["abu"])
    f_nama, baris_nama = _bagi_baris(draw, nama.upper(), True, 76, lebar, 2)
    y = 172
    for b in baris_nama:
        draw.text((x0, y), b, font=f_nama, fill=M)
        y += 82
    draw.line([(x0, 356), (x1, 356)], fill=M, width=3)
    draw.text((x0, 372), "S O N G", font=_font_kartu(True, 24), fill=WARNA_KARTU["abu"])
    f_lagu, baris_lagu = _bagi_baris(draw, lagu, True, 46, lebar, 2)
    y = 404
    for b in baris_lagu:
        draw.text((x0, y), b, font=f_lagu, fill=WARNA_KARTU["ink"])
        y += 52
    if artis:
        draw.text((x0, 512), "A R T I S T", font=_font_kartu(True, 24), fill=WARNA_KARTU["abu"])
        f_artis = _pasang_teks(draw, artis, False, 36, 22, lebar)
        draw.text((x0, 542), artis, font=f_artis, fill=WARNA_KARTU["ink"])

    # Pill NUMBER emas + nomor dari ID Discord.
    nomor = str(member.id)[-11:]
    y3 = 620
    draw.rounded_rectangle(
        [x0, y3, x0 + 150, y3 + 52], radius=10, fill=WARNA_KARTU["emas"]
    )
    draw.text((x0 + 18, y3 + 12), "NUMBER", font=_font_kartu(True, 24), fill=M)
    draw.rounded_rectangle(
        [x0 + 158, y3, x0 + 458, y3 + 52],
        radius=10,
        fill=WARNA_KARTU["putih"],
        outline=M,
        width=3,
    )
    draw.text((x0 + 176, y3 + 10), nomor, font=_font_kartu(False, 30), fill=WARNA_KARTU["ink"])
    # Member since (kanan nomor), kalau datanya ada.
    joined = getattr(member, "joined_at", None)
    if joined is not None:
        try:
            tgl = joined.strftime("%Y/%m/%d")
        except Exception:
            tgl = ""
        if tgl:
            draw.text((890, 622), "MEMBER SINCE", font=_font_kartu(True, 22), fill=WARNA_KARTU["abu"])
            draw.text((890, 648), tgl, font=_font_kartu(False, 28), fill=WARNA_KARTU["ink"])

    # Nama playlist (opsional) — di bawah foto profil.
    if playlist:
        draw.text((48, 462), "P L A Y L I S T", font=_font_kartu(True, 22), fill=WARNA_KARTU["abu"])
        f_pl, baris_pl = _bagi_baris(draw, playlist, True, 36, 306, 2)
        y_pl = 492
        for b in baris_pl:
            draw.text((48, y_pl), b, font=f_pl, fill=WARNA_KARTU["ink"])
            y_pl += 42

    # QR link Spotify (opsional) — di bawah QR profil Discord, kotak putih sama.
    if spotify:
        qr_sp = _buat_qr(spotify, 150)
        draw.rounded_rectangle(
            [996, 320, 1152, 476], radius=12, fill=WARNA_KARTU["putih"], outline=M, width=4
        )
        kartu.paste(qr_sp, (1002, 326))
        lbl_sp = "S P O T I F Y"
        f_sp = _font_kartu(True, 22)
        draw.text(
            (1074 - draw.textlength(lbl_sp, font=f_sp) / 2, 486),
            lbl_sp,
            font=f_sp,
            fill=WARNA_KARTU["abu"],
        )

    # Footer.
    kaki = "THIS CARD CONFIRMS THAT THE INDIVIDUAL IS A LISTENER OF ATHENIA"
    f_kaki = _font_kartu(False, 20)
    draw.text(
        ((W - draw.textlength(kaki, font=f_kaki)) / 2, 708),
        kaki,
        font=f_kaki,
        fill=WARNA_KARTU["abu"],
    )

    buf = io.BytesIO()
    kartu.save(buf, "JPEG", quality=92)
    return buf.getvalue()


@bot.tree.command(name="musiccard", description="Buat music card JPG (nama + lagu favorit + foto profil Discord)")
@app_commands.describe(
    nama="Nama yang tampil di kartu",
    lagu="Judul lagu favorit",
    artis="Artis lagu (opsional)",
    untuk="Buat kartu untuk member lain (opsional)",
    spotify="Link Spotify (opsional) — tampilkan QR Spotify di kartu",
    playlist="Nama playlist (opsional) — tampilkan di kartu",
)
async def musiccard(
    interaction: discord.Interaction,
    nama: str,
    lagu: str,
    artis: str | None = None,
    untuk: discord.Member | None = None,
    spotify: str | None = None,
    playlist: str | None = None,
):
    if not PIL_OK:
        await interaction.response.send_message(
            "⚠️ Fitur music card belum tersedia di server bot ini.", ephemeral=True
        )
        return
    # Validasi link Spotify (opsional): harus link spotify.com.
    link_spotify = None
    if spotify:
        link_spotify = spotify.strip()
        if link_spotify and not link_spotify.startswith(("http://", "https://")):
            link_spotify = "https://" + link_spotify
        if not link_spotify or "spotify.com" not in link_spotify:
            await interaction.response.send_message(
                "⚠️ Link Spotify tidak valid — berikan link Spotify (mis. https://open.spotify.com/track/... atau .../playlist/...).",
                ephemeral=True,
            )
            return
    nama_playlist = playlist.strip() if playlist else None
    await interaction.response.defer()
    target = untuk or interaction.user
    avatar_img = await _ambil_avatar(target)
    try:
        jpg = render_music_card(
            nama, lagu, artis, target, avatar_img,
            spotify=link_spotify, playlist=nama_playlist,
        )
    except Exception as e:
        print(f"[musiccard] gagal render: {e}")
        traceback.print_exc()
        await interaction.followup.send(
            "⚠️ Gagal membuat music card, coba lagi ya~", ephemeral=True
        )
        return
    nama_file = (
        "music-card-"
        + re.sub(r"[^A-Za-z0-9_-]+", "-", nama.strip().lower() or "card")[:40]
        + ".jpg"
    )
    keterangan = f"🎵 Music card untuk **{nama}** — lagu favorit: **{lagu}**"
    if artis:
        keterangan += f" ({artis})"
    if nama_playlist:
        keterangan += f" • Playlist: **{nama_playlist}**"
    if link_spotify:
        keterangan += " • QR Spotify"
    await interaction.followup.send(
        keterangan + "~",
        file=discord.File(io.BytesIO(jpg), filename=nama_file),
    )


# ---------- Ngomong (TTS suara wanita) ----------
# Suara utama: Microsoft Edge TTS, suara wanita Indonesia
# id-ID-GadisNeural — di-retune ke gaya anime.
# RIWAYAT SUARA: Gadis (+40Hz/+8%) sejak 4 Des 2026 demi kefasihan
# Bahasa Indonesia; sempat diganti ke ja-JP-NanamiNeural (5 Des 2026,
# "pakai suara anime", "kaya suara Marin Kitagawa") karena Nanami
# adalah satu-satunya suara anime stock yang legal — TAPI Nanami
# membaca Bahasa Indonesia dengan aksen Jepang dan kata terpotong.
# Permintaan user 5 Des 2026 00:38 WIB: "buat bahasa indonesia nya
# lancar banget tapi kaya suara anime". JALAN TENGAH: kembali ke
# Gadis (satu-satunya suara perempuan Indonesia di edge-tts, jadi
# pelafalan 100% lancar) tapi prosodinya didorong jauh ke arah
# anime — nada lebih tinggi, lebih cepat, lebih ceria. Gaya anime
# di sini datang dari prosodi, bukan dari suara karakter tertentu:
# suara Marin Kitagawa adalah hasil kerja voice actress (ada
# pemiliknya) sehingga TIDAK BOLEH dikloning dan tidak ada layanan
# voice cloning yang ditambahkan.
# Prosodi dasar (Gadis "anime"): pitch +50Hz dan rate +12%
# (naik dari +40Hz/+8%; lebih muda, cerah, dan riang).
# Catatan: edge-tts hanya menerima pitch dalam Hz (mis. "+50Hz"),
# bukan persen. Volume menerima persen (mis. "+5%").
# Intonasi mengikuti tanda baca secara alami karena GadisNeural adalah
# suara neural — modelnya menaikkan nada di kalimat tanya (?),
# memberi penekanan di seru (!), menurunkan nada di titik (.), dan
# jeda di koma (,). Tag SSML seperti <break> TIDAK bisa disisipkan
# (edge-tts meng-escape semua tag jadi teks biasa), jadi intonasi
# dijamin lewat teksnya sendiri: _rapikan_teks_tts merapikan tanda
# baca (tanda seru/tanya berulang diciutkan, baris baru jadi spasi,
# kalimat terakhir dipastikan diakhiri tanda baca) supaya model
# mendapat isyarat intonasi yang jelas.
# Selain itu ada INTONASI BERBASIS EMOSI (lihat _deteksi_emosi_tts
# dan TTS_EMOSI): emosi teks ditebak dengan heuristik ringan (kata
# kunci Bahasa Indonesia + tanda baca + huruf kapital + emoji, tanpa
# API call tambahan supaya /ngomong tetap cepat dan gratis), lalu
# pitch/rate/volume digeser sesuai emosi — senang: lebih tinggi &
# lebih cepat; sedih: lebih rendah & lebih pelan; marah: tegas &
# sedikit lebih cepat; semangat: tinggi & cepat. Deteksi dilakukan
# pada teks ASLI sebelum _rapikan_teks_tts, karena perapian itu
# menciutkan "!!!" jadi "!" (isyarat emosi yang kuat akan hilang).
# edge-tts menghasilkan file MP3 lokal, lalu file itu disajikan lewat
# server HTTP kecil di bot ini supaya Lavalink bisa memutarnya
# (Lavalink hanya bisa memutar dari URL). Alamat server diambil dari
# RAILWAY_PRIVATE_DOMAIN (jaringan privat Railway antar service) atau
# TTS_BASE_URL kalau diisi manual. Kalau edge-tts gagal (mis. layanan
# Microsoft tidak terjangkau), fallback ke Google Translate TTS
# per potong seperti sebelumnya — jadi bot tetap ngomong (fallback ini
# tidak memakai pemetaan emosi karena suaranya fixed).
TTS_MAKS_KARAKTER = 500
TTS_POTONG = 180
TTS_VOICE = "id-ID-GadisNeural"
TTS_PITCH = "+50Hz"
TTS_RATE = "+12%"
TTS_VOLUME = "+0%"

# Suara utama /ngomong sejak 8 Des 2026: ElevenLabs "Dewi - Indonesian
# soft and friendly". CATATAN 8 Des 03:06 WIB: Dewi ternyata JUGA
# library voice — tes langsung via API gagal 402 paid_plan_required,
# sama seperti Selva. Jadi jalur ElevenLabs saat ini mati di akun Free
# (voice library tidak boleh dipakai lewat API). Bot tetap mencoba
# ElevenLabs dulu lalu jatuh ke edge-tts GadisNeural (yang kini
# diunggah ke tmpfiles supaya node Lavalink remote bisa memutarnya).
# Kalau akun upgrade ke paket berbayar, Selva/Dewi langsung bisa
# dipakai lagi. Butuh ELEVENLABS_API_KEY di .env (dibuat di
# elevenlabs.io -> Settings -> API Keys).
ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = "VQU5UMjP31Pa3I7cC5Ah"  # Dewi - Indonesian soft and friendly
ELEVENLABS_MODEL = "eleven_multilingual_v2"
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech"

# Pemetaan emosi -> prosodi edge-tts (pitch/rate/volume).
# "netral" memakai setelan dasar (TTS_PITCH/TTS_RATE/TTS_VOLUME).
# Nilai dipilih supaya pergeserannya terasa tapi tidak ekstrem:
# sedih turun sampai +30Hz (masih di atas nada dasar, jadi tidak
# terdengar seperti suara lain), marah naik sedikit tapi volumenya
# yang paling keras, semangat yang paling cepat. Pitch emosi dijaga
# tetap <= +55Hz (batas yang sudah terbukti jalan di produksi).
TTS_EMOSI = {
    "senang": {"pitch": "+55Hz", "rate": "+14%", "volume": "+5%"},
    "sedih": {"pitch": "+30Hz", "rate": "-8%", "volume": "-10%"},
    "marah": {"pitch": "+45Hz", "rate": "+12%", "volume": "+10%"},
    "semangat": {"pitch": "+55Hz", "rate": "+16%", "volume": "+5%"},
    "netral": {"pitch": TTS_PITCH, "rate": TTS_RATE, "volume": TTS_VOLUME},
}

# Kata kunci emosi (Bahasa Indonesia, dicocokkan per kata).
# "anjing" ada di marah karena biasa dipakai sebagai makian; kalau
# dipakai sebagai candaan antar teman, skor senang dari kata lain
# biasanya tetap menang karena skor dihitung, bukan sekali cocok.
TTS_EMOSI_KATA = {
    "senang": [
        "senang", "bahagia", "gembira", "asyik", "asik", "seru", "hore",
        "yey", "yeay", "yay", "hebat", "mantap", "keren", "lucu",
        "gemas", "gemes", "suka", "cinta", "makasih", "terima kasih",
        "akhirnya", "alhamdulillah", "haha", "hehe", "wkwk", "xixi",
    ],
    "sedih": [
        "sedih", "kecewa", "sakit", "hancur", "nangis", "menangis",
        "pilu", "galau", "rindu", "kangen", "maaf", "sendiri",
        "capek", "lelah", "hiks", "huhu", "huhuhu",
    ],
    "marah": [
        "marah", "kesal", "kesel", "benci", "sial", "brengsek",
        "bodoh", "tolol", "jancok", "bangsat", "sialan", "dasar",
        "nyebelin", "menyebalkan", "ngeselin", "anjing",
    ],
    "semangat": [
        "semangat", "ayo", "gas", "gaskeun", "letsgo", "pasti bisa",
        "jangan menyerah", "berjuang",
    ],
}
TTS_EMOSI_EMOJI = {
    "senang": ["😂", "😁", "😍", "🥰", "😄", "😆", "🤣"],
    "sedih": ["😢", "😭", "💔", "🥺", "😞"],
    "marah": ["😡", "🤬", "😤"],
    "semangat": ["🔥", "💪", "🎉", "✨"],
}


def _deteksi_emosi_tts(teks: str) -> str:
    """Tebak emosi teks untuk intonasi TTS (heuristik ringan, tanpa
    API call). Mengembalikan salah satu: senang, sedih, marah,
    semangat, netral. Skor: +2 per kata kunci emosi, +1 per emoji
    emosi; tanda baca: '!' menambah senang+semangat, '!!!' (2x '!'
    atau lebih) menambah ekstra, '...' menambah sedih, kata HURUF
    KAPITAL menambah marah+semangat. Seri dimenangkan sesuai urutan
    prioritas marah > semangat > senang > sedih."""
    rendah = teks.lower()
    skor = {"senang": 0, "sedih": 0, "marah": 0, "semangat": 0}
    for emosi, kata_list in TTS_EMOSI_KATA.items():
        for kata in kata_list:
            if re.search(r"\b" + re.escape(kata) + r"\b", rendah):
                skor[emosi] += 2
    for emosi, emoji_list in TTS_EMOSI_EMOJI.items():
        for emo in emoji_list:
            if emo in teks:
                skor[emosi] += 1
    jumlah_seru = teks.count("!")
    if jumlah_seru >= 2:
        skor["senang"] += 2
        skor["semangat"] += 2
    elif jumlah_seru == 1:
        skor["senang"] += 1
        skor["semangat"] += 1
    if "..." in teks or "…" in teks:
        skor["sedih"] += 2
    if re.search(r"\b[A-Z]{3,}\b", teks):
        skor["marah"] += 2
        skor["semangat"] += 1
    for emosi in ("marah", "semangat", "senang", "sedih"):
        if skor[emosi] > 0 and skor[emosi] == max(skor.values()):
            return emosi
    return "netral"
TTS_DIR = os.getenv("TTS_DIR", "tts_cache")
TTS_PORT = int(os.getenv("TTS_PORT", "8080"))


def _rapikan_teks_tts(teks: str) -> str:
    """Rapikan teks supaya model neural mendapat isyarat intonasi
    yang jelas dari tanda baca: baris baru jadi spasi, spasi ganda
    diciutkan, tanda seru/tanya berulang diciutkan jadi satu
    (supaya tidak over-ekspresif), dan kalimat terakhir dipastikan
    diakhiri tanda baca (., !, ?, ... atau …) supaya nadanya turun
    dengan benar di akhir."""
    teks = re.sub(r"\s+", " ", teks.replace("\n", " ")).strip()
    teks = re.sub(r"!{2,}", "!", teks)
    teks = re.sub(r"\?{2,}", "?", teks)
    if teks and teks[-1] not in ".!?…":
        teks += "."
    return teks


def _tts_base_url() -> str:
    base = os.getenv("TTS_BASE_URL")
    if base:
        return base.rstrip("/")
    domain = os.getenv("RAILWAY_PRIVATE_DOMAIN")
    if domain:
        return f"http://{domain}:{TTS_PORT}"
    return f"http://127.0.0.1:{TTS_PORT}"


def _hapus_file_tts(path: str | None):
    if not path:
        return
    try:
        if os.path.isfile(path):
            os.remove(path)
    except Exception as e:
        print(f"[tts] gagal hapus {path}: {e}")


async def _jalankan_server_tts():
    """Server HTTP bot: file TTS untuk Lavalink + halaman Activity nonton
    (/, /health, /ws). Satu app aiohttp, bind port Activity (env PORT,
    default 8080) dan port TTS bila berbeda. Kegagalan membuka port tidak
    boleh menggagalkan bot: error dicatat, bot tetap jalan."""
    try:
        os.makedirs(TTS_DIR, exist_ok=True)
        app = web.Application()
        _tambah_route_activity(app)
        app.router.add_static("/tts/", TTS_DIR, show_index=False)
        runner = web.AppRunner(app)
        await runner.setup()
        port_terbuka = []
        for port in dict.fromkeys((ACTIVITY_PORT, TTS_PORT)):
            try:
                site = web.TCPSite(runner, "0.0.0.0", port)
                await site.start()
                port_terbuka.append(port)
            except Exception as e:
                print(f"[web] gagal membuka port {port}: {type(e).__name__}: {e}")
        if port_terbuka:
            print(f"[web] server Activity + TTS jalan di port {port_terbuka} "
                  f"(TTS base {_tts_base_url()})")
        else:
            print("[web] server web gagal jalan; bot tetap lanjut tanpa Activity")
    except Exception as e:
        print(f"[web] server web gagal jalan: {type(e).__name__}: {e}; "
              "bot tetap lanjut")


@tasks.loop(minutes=5)
async def _bersihkan_tts():
    """Hapus file TTS yang sudah berumur >10 menit (pengaman kalau ada
    file yang tidak terhapus saat track selesai)."""
    try:
        kini = time.time()
        for nama in os.listdir(TTS_DIR):
            path = os.path.join(TTS_DIR, nama)
            if os.path.isfile(path) and kini - os.path.getmtime(path) > 600:
                os.remove(path)
    except Exception as e:
        print(f"[tts] gagal bersih-bersih: {e}")


async def _sintesis_elevenlabs(teks: str, path: str) -> bool:
    """Sintesis teks lewat ElevenLabs (suara Dewi). Simpan MP3 ke path.
    Kembalikan True kalau berhasil; False kalau tanpa key, kuota habis,
    atau API error — pemanggil lanjut ke fallback."""
    if not ELEVENLABS_API_KEY:
        return False
    try:
        async with aiohttp.ClientSession() as sesi:
            async with sesi.post(
                f"{ELEVENLABS_TTS_URL}/{ELEVENLABS_VOICE_ID}",
                headers={
                    "xi-api-key": ELEVENLABS_API_KEY,
                    "Content-Type": "application/json",
                },
                json={
                    "text": teks,
                    "model_id": ELEVENLABS_MODEL,
                    "output_format": "mp3_44100_128",
                },
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                if resp.status != 200:
                    print(f"[ngomong] ElevenLabs gagal: HTTP {resp.status}")
                    return False
                data = await resp.read()
        if not data:
            return False
        with open(path, "wb") as f:
            f.write(data)
        return True
    except Exception as e:
        print(f"[ngomong] ElevenLabs gagal: {e}")
        return False


async def _unggah_tmpfiles(path: str) -> str | None:
    """Unggah MP3 ke tmpfiles.org (terhapus otomatis setelah 60 menit)
    supaya node Lavalink remote bisa mengunduhnya. Kembalikan URL
    download langsung, atau None kalau gagal."""
    try:
        with open(path, "rb") as f:
            isi = f.read()
        form = aiohttp.FormData()
        form.add_field("file", isi, filename=os.path.basename(path),
                       content_type="audio/mpeg")
        async with aiohttp.ClientSession() as sesi:
            async with sesi.post(
                "https://tmpfiles.org/api/v1/upload",
                data=form,
                timeout=aiohttp.ClientTimeout(total=60),
            ) as resp:
                if resp.status != 200:
                    print(f"[ngomong] tmpfiles gagal: HTTP {resp.status}")
                    return None
                hasil = await resp.json()
        url = (hasil.get("data") or {}).get("url")
        if not url:
            return None
        # URL halaman -> URL download langsung.
        return url.replace("https://tmpfiles.org/", "https://tmpfiles.org/dl/")
    except Exception as e:
        print(f"[ngomong] tmpfiles gagal: {e}")
        return None


async def _buat_track_tts(teks: str, requester_id: int, requester_name: str = "") -> list:
    """Buat track TTS untuk teks. Urutan coba: ElevenLabs (Selva) dulu,
    kalau gagal / tanpa key lanjut edge-tts (GadisNeural), terakhir
    fallback ke Google Translate TTS per potong. Emosi ditebak dari
    teks ASLI (sebelum dirapikan) lalu prosodi edge-tts digeser sesuai
    emosi (lihat TTS_EMOSI); jalur ElevenLabs membaca emosi dari tanda
    baca teksnya sendiri (tidak ada pitch/rate seperti edge-tts)."""
    emosi = _deteksi_emosi_tts(teks)
    prosodi = TTS_EMOSI[emosi]
    # Jalur utama: ElevenLabs (saat ini mati di akun Free — Selva dan
    # Dewi sama-sama library voice, 402 paid_plan_required). File MP3
    # diunggah sementara ke tmpfiles.org (hapus otomatis 60 menit)
    # karena node Lavalink remote tidak bisa menjangkau server TTS
    # lokal di HP — ini yang selama ini membuat /ngomong jatuh ke
    # suara Google yang robot.
    if ELEVENLABS_API_KEY:
        nama_file = f"{uuid.uuid4().hex}.mp3"
        path = os.path.join(TTS_DIR, nama_file)
        try:
            os.makedirs(TTS_DIR, exist_ok=True)
            if await _sintesis_elevenlabs(_rapikan_teks_tts(teks), path):
                url_publik = await _unggah_tmpfiles(path)
                if url_publik:
                    daftar, _ = await cari_track(url_publik)
                    if daftar:
                        t = daftar[0]
                        isi_extras(
                            t,
                            requester_id=requester_id,
                            requester_name=requester_name,
                            judul=f"🔊 Ngomong: {teks[:60]}",
                            artis="ATHENIA (TTS)",
                            sumber="tts",
                            is_tts=True,
                        )
                        t.extras.tts_file = path
                        return [t]
                    print("[ngomong] Lavalink tidak bisa memuat file TTS ElevenLabs, lanjut fallback")
            _hapus_file_tts(path)
        except Exception as e:
            print(f"[ngomong] ElevenLabs gagal: {e}")
            _hapus_file_tts(path)
    if EDGE_TTS_OK:
        nama_file = f"{uuid.uuid4().hex}.mp3"
        path = os.path.join(TTS_DIR, nama_file)
        try:
            os.makedirs(TTS_DIR, exist_ok=True)
            await edge_tts.Communicate(
                _rapikan_teks_tts(teks), TTS_VOICE,
                pitch=prosodi["pitch"], rate=prosodi["rate"],
                volume=prosodi["volume"],
            ).save(path)
            print(
                f"[ngomong] emosi: {emosi} "
                f"(pitch {prosodi['pitch']}, rate {prosodi['rate']}, "
                f"volume {prosodi['volume']})"
            )
            # Node Lavalink remote tidak bisa menjangkau server TTS
            # lokal di HP — unggah MP3 ke tmpfiles.org (hapus otomatis
            # 60 menit), sama seperti jalur ElevenLabs. Kalau unggah
            # gagal, coba URL lokal sebagai usaha terakhir.
            url_publik = await _unggah_tmpfiles(path)
            url = url_publik or f"{_tts_base_url()}/tts/{nama_file}"
            daftar, _ = await cari_track(url)
            if daftar:
                t = daftar[0]
                isi_extras(
                    t,
                    requester_id=requester_id,
                    requester_name=requester_name,
                    judul=f"🔊 Ngomong: {teks[:60]}",
                    artis="ATHENIA (TTS)",
                    sumber="tts",
                    is_tts=True,
                )
                t.extras.tts_file = path
                return [t]
            print("[ngomong] Lavalink tidak bisa memuat file TTS, fallback ke Google")
            _hapus_file_tts(path)
        except Exception as e:
            print(f"[ngomong] edge-tts gagal: {e}")
            _hapus_file_tts(path)
    # Fallback: Google Translate TTS per potong.
    tracks = []
    for pot in _bagi_teks_tts(_rapikan_teks_tts(teks)):
        try:
            daftar, _ = await cari_track(_url_tts(pot))
        except Exception:
            continue
        if not daftar:
            continue
        t = daftar[0]
        isi_extras(
            t,
            requester_id=requester_id,
            requester_name=requester_name,
            judul=f"🔊 Ngomong: {pot[:60]}",
            artis="ATHENIA (TTS)",
            sumber="tts",
            is_tts=True,
        )
        tracks.append(t)
    return tracks


def _url_tts(teks: str) -> str:
    q = urllib.parse.quote_plus(teks)
    return f"https://translate.google.com/translate_tts?ie=UTF-8&tl=id&client=tw-ob&q={q}"


def _bagi_teks_tts(teks: str, maks: int = TTS_POTONG) -> list[str]:
    """Bagi teks jadi potongan <= maks karakter, di batas kalimat/kata."""
    kalimat = re.split(r"(?<=[.!?])\s+", teks.strip())
    potongan: list[str] = []
    kini = ""

    def _tambah_kata(kata: str):
        nonlocal kini
        # Kata yang lebih panjang dari batas dipotong paksa.
        while len(kata) > maks:
            potongan.append(kata[:maks])
            kata = kata[maks:]
        coba = (kini + " " + kata).strip()
        if len(coba) <= maks:
            kini = coba
        else:
            if kini:
                potongan.append(kini)
            kini = kata

    for k in kalimat:
        if not k:
            continue
        if len(k) > maks:
            if kini:
                potongan.append(kini)
                kini = ""
            for kata in k.split():
                _tambah_kata(kata)
            continue
        coba = (kini + " " + k).strip()
        if len(coba) <= maks:
            kini = coba
        else:
            if kini:
                potongan.append(kini)
            kini = k
    if kini:
        potongan.append(kini)
    return potongan


async def _keluar_setelah_tts(guild: discord.Guild):
    """Keluar dari voice setelah /ngomong selesai — hanya kalau bot
    memang join khusus untuk TTS (tidak ada musik yang dimainkan).
    Menunggu sampai tidak ada suara/antrean selama 3 detik berturut
    turut, supaya jeda antar potongan tidak dikira selesai."""
    state = get_state(guild.id)
    diam = 0
    for _ in range(180):  # maks. 3 menit menunggu
        await asyncio.sleep(1)
        if not state.tts_saja:
            return
        player = get_player(guild)
        if not player or not player.connected:
            return
        if (
            state.tts_dimainkan
            and not player.playing
            and not player.paused
            and len(player.queue) == 0
        ):
            diam += 1
            if diam >= 3:
                try:
                    await player.disconnect()
                except Exception as e:
                    print(f"[ngomong] gagal disconnect setelah TTS: {e}")
                state.tts_saja = False
                state.tts_dimainkan = False
                return
        else:
            diam = 0


@bot.tree.command(name="ngomong", description="Bot ngomong di voice channel (suara wanita, dari teks yang kamu ketik)")
@app_commands.describe(teks="Teks yang dibacakan bot (maks. 500 karakter)")
async def ngomong(interaction: discord.Interaction, teks: str):
    teks = " ".join(teks.split())
    if not teks:
        await interaction.response.send_message(
            "Teksnya tidak boleh kosong ya~", ephemeral=True
        )
        return
    if len(teks) > TTS_MAKS_KARAKTER:
        await interaction.response.send_message(
            f"Teksnya maksimal {TTS_MAKS_KARAKTER} karakter ya~ (punyamu {len(teks)})",
            ephemeral=True,
        )
        return
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message(
            "Masuk dulu ke voice channel ya, baru aku bisa ikut ngomong~ 🎤",
            ephemeral=True,
        )
        return
    await interaction.response.defer()
    if not wavelink.Pool.nodes:
        await interaction.followup.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~",
            ephemeral=True,
        )
        return
    player = await pastikan_player(interaction)
    if not player:
        return
    state = get_state(interaction.guild_id)
    # Kalau lagi tidak ada musik, bot join khusus untuk ngomong dan
    # keluar sendiri setelah selesai.
    tts_saja = not (player.playing or player.paused or len(player.queue) > 0)
    state.tts_saja = tts_saja
    state.tts_dimainkan = False
    tracks = await _buat_track_tts(teks, interaction.user.id, requester_name=interaction.user.name)
    if not tracks:
        await interaction.followup.send("⚠️ Gagal membuat suara, coba lagi ya~")
        return
    if player.playing or player.paused:
        # Lagu sedang jalan: ngomong setelah lagu ini selesai.
        for i, t in enumerate(tracks):
            player.queue.put_at(i, t)
        await interaction.followup.send(
            f"🔊 Oke, aku ngomong setelah lagu ini selesai: \"{teks[:100]}\""
        )
    else:
        await player.play(tracks[0])
        for i, t in enumerate(tracks[1:]):
            player.queue.put_at(i, t)
        await interaction.followup.send(f"🔊 \"{teks[:100]}\"")
    if tts_saja:
        asyncio.create_task(_keluar_setelah_tts(interaction.guild))


# ---------- Playlist: nama custom, lagu bisa ditumpuk ----------
playlist_group = app_commands.Group(
    name="playlist", description="Kelola playlist musik (nama bebas, lagu bisa ditumpuk)"
)


@playlist_group.command(name="buat", description="Buat playlist baru dengan nama sendiri")
@app_commands.describe(nama="Nama playlist, mis. Chill Malam")
async def playlist_buat(interaction: discord.Interaction, nama: str):
    nama = nama.strip()
    if not nama:
        await interaction.response.send_message(
            "Namanya tidak boleh kosong ya~", ephemeral=True
        )
        return
    if len(nama) > 50:
        await interaction.response.send_message(
            "Nama playlist maksimal 50 karakter ya~", ephemeral=True
        )
        return
    daftar = playlist_server(interaction.guild_id)
    ada, _ = cari_playlist(interaction.guild_id, nama)
    if ada:
        await interaction.response.send_message(
            f"Playlist **{ada}** sudah ada. Pakai nama lain ya~", ephemeral=True
        )
        return
    if len(daftar) >= BATAS_PLAYLIST_SERVER:
        await interaction.response.send_message(
            f"Server ini sudah punya {BATAS_PLAYLIST_SERVER} playlist (maksimal). "
            "Hapus dulu yang tidak dipakai ya~",
            ephemeral=True,
        )
        return
    daftar[nama] = {"dibuat_oleh": interaction.user.id, "lagu": []}
    simpan_playlist()
    await interaction.response.send_message(
        f"✅ Playlist **{nama}** dibuat! Tambah lagu dengan "
        f"`/playlist tambah {nama} <judul/link>`~"
    )


@playlist_group.command(name="tambah", description="Tambah lagu ke playlist")
@app_commands.describe(
    nama="Nama playlist",
    lagu="Judul lagu, link YouTube, atau link Spotify (track/playlist/album)",
)
async def playlist_tambah(interaction: discord.Interaction, nama: str, lagu: str):
    nama_asli, data = cari_playlist(interaction.guild_id, nama)
    if not data:
        await interaction.response.send_message(
            f"Playlist **{nama}** tidak ketemu. Buat dulu dengan "
            f"`/playlist buat {nama}` ya~",
            ephemeral=True,
        )
        return
    if len(data["lagu"]) >= BATAS_LAGU_PLAYLIST:
        await interaction.response.send_message(
            f"Playlist **{nama_asli}** sudah penuh ({BATAS_LAGU_PLAYLIST} lagu).",
            ephemeral=True,
        )
        return
    await interaction.response.defer()
    # Resolve masukan seperti /play: link Spotify dibaca infonya dulu,
    # sisanya (judul / link YouTube) dicari langsung lewat Lavalink.
    info_lagu: list[dict] = []
    m = SPOTIFY_RE.search(lagu)
    if m:
        # Link Spotify dibaca lewat halaman embed publik (tanpa API /
        # Premium), jadi tidak perlu cek SPOTIFY_OK di sini.
        info_sp, _, _ = await ambil_spotify(m.group(1), m.group(2))
        if not info_sp:
            await interaction.followup.send(
                "Hmm, link Spotify-nya tidak bisa dibaca. Coba link lain ya."
            )
            return
        hasil = await cari_banyak([x["query"] for x in info_sp])
        for info, t in zip(info_sp, hasil):
            if not t:
                continue
            d = info_track(t)
            info_lagu.append({
                "query": info["query"],
                "judul": info["judul"],
                "artis": info["artis"],
                "durasi": d["durasi"],
                "url": info["url"],
            })
    else:
        daftar, _ = await cari_track(lagu)
        if not daftar:
            await interaction.followup.send(
                f"Tidak ketemu audio untuk \"{lagu}\" — coba judul/link lain ya~"
            )
            return
        d = info_track(daftar[0])
        info_lagu.append({
            "query": lagu,
            "judul": d["judul"],
            "artis": d["artis"],
            "durasi": d["durasi"],
            "url": d["url"],
        })
    if not info_lagu:
        await interaction.followup.send(
            "Tidak ketemu audio untuk lagu itu — Lavalink tidak merespons. "
            "Coba lagi sebentar ya~"
        )
        return
    # Jangan lewati batas playlist (link Spotify playlist/album bisa banyak).
    sisa = BATAS_LAGU_PLAYLIST - len(data["lagu"])
    info_lagu = info_lagu[:sisa]
    data["lagu"].extend(info_lagu)
    simpan_playlist()
    if len(info_lagu) == 1:
        satu = info_lagu[0]
        await interaction.followup.send(
            f"✅ **{satu['judul']}** — {satu['artis']} ditambahkan ke playlist "
            f"**{nama_asli}** (lagu ke-{len(data['lagu'])})."
        )
    else:
        await interaction.followup.send(
            f"✅ {len(info_lagu)} lagu ditambahkan ke playlist **{nama_asli}** "
            f"(sekarang {len(data['lagu'])} lagu)."
        )


@playlist_group.command(name="putar", description="Putar semua lagu di playlist")
@app_commands.describe(nama="Nama playlist")
async def playlist_putar(interaction: discord.Interaction, nama: str):
    if not interaction.user.voice or not interaction.user.voice.channel:
        await interaction.response.send_message(
            "Masuk dulu ke voice channel ya, baru aku bisa ikut~ 🎤", ephemeral=True
        )
        return
    nama_asli, data = cari_playlist(interaction.guild_id, nama)
    if not data:
        await interaction.response.send_message(
            f"Playlist **{nama}** tidak ketemu. Lihat daftarnya dengan "
            "`/playlist daftar` ya~",
            ephemeral=True,
        )
        return
    if not data["lagu"]:
        await interaction.response.send_message(
            f"Playlist **{nama_asli}** masih kosong. Tambah lagu dulu dengan "
            f"`/playlist tambah {nama_asli} <judul/link>`~",
            ephemeral=True,
        )
        return
    await interaction.response.defer()
    if not wavelink.Pool.nodes:
        await interaction.followup.send(
            "⏳ Lavalink belum terhubung — tunggu beberapa detik lalu coba lagi ya~",
            ephemeral=True,
        )
        return
    player = await pastikan_player(interaction)
    if not player:
        return
    requester_id = interaction.user.id
    requester_name = interaction.user.name
    hasil = await cari_banyak([lagu["query"] for lagu in data["lagu"]])
    tracks: list[wavelink.Playable] = []
    for lagu, t in zip(data["lagu"], hasil):
        if not t:
            continue
        isi_extras(
            t, requester_id=requester_id, requester_name=requester_name, judul=lagu["judul"],
            artis=lagu["artis"], sumber="playlist", url=lagu["url"],
        )
        tracks.append(t)
    if not tracks:
        await interaction.followup.send(
            "Tidak ketemu audio untuk lagu-lagu di playlist ini — Lavalink "
            "tidak merespons. Coba lagi sebentar ya~"
        )
        return
    was_playing = player.playing or player.paused
    player.queue.put(tracks)
    if not was_playing and len(player.queue) > 0:
        pertama = player.queue.get()
        await player.play(pertama)
    gagal = len(data["lagu"]) - len(tracks)
    tambahan = f" ({gagal} lagu tidak ketemu)" if gagal else ""
    await interaction.followup.send(
        f"🎵 Memutar playlist **{nama_asli}** — {len(tracks)} lagu~{tambahan}"
    )


@playlist_group.command(name="lihat", description="Lihat isi playlist")
@app_commands.describe(nama="Nama playlist")
async def playlist_lihat(interaction: discord.Interaction, nama: str):
    nama_asli, data = cari_playlist(interaction.guild_id, nama)
    if not data:
        await interaction.response.send_message(
            f"Playlist **{nama}** tidak ketemu. Lihat daftarnya dengan "
            "`/playlist daftar` ya~",
            ephemeral=True,
        )
        return
    garis = "────────────────────"
    baris = [garis, f"🎵 {nama_asli} — {len(data['lagu'])} lagu", ""]
    if data["lagu"]:
        for i, lagu in enumerate(data["lagu"], start=1):
            dur = format_durasi(lagu.get("durasi") or 0)
            if lagu.get("artis"):
                baris.append(f"{i}. {lagu['judul']} — {lagu['artis']} ({dur})")
            else:
                baris.append(f"{i}. {lagu['judul']} ({dur})")
    else:
        baris.append("Belum ada lagu — tambah dengan /playlist tambah")
    baris.append(garis)
    embed = discord.Embed(
        title="PLAYLIST",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    embed.set_footer(text="ATHENIA • /playlist putar untuk memutar")
    await interaction.response.send_message(embed=embed)


@playlist_group.command(name="daftar", description="Lihat semua playlist di server ini")
async def playlist_daftar(interaction: discord.Interaction):
    daftar = playlist_server(interaction.guild_id)
    garis = "────────────────────"
    baris = [garis]
    if daftar:
        for nama_asli, data in daftar.items():
            baris.append(f"🎵 {nama_asli} — {len(data['lagu'])} lagu")
    else:
        baris.append("Belum ada playlist di server ini.")
        baris.append("Buat dengan /playlist buat <nama>")
    baris.append(garis)
    embed = discord.Embed(
        title="DAFTAR PLAYLIST",
        description="\n".join(baris),
        color=discord.Color.from_rgb(255, 255, 255),
    )
    embed.set_footer(text="ATHENIA • /playlist buat untuk membuat playlist")
    await interaction.response.send_message(embed=embed)


@playlist_group.command(name="hapus", description="Hapus playlist")
@app_commands.describe(nama="Nama playlist")
async def playlist_hapus(interaction: discord.Interaction, nama: str):
    nama_asli, data = cari_playlist(interaction.guild_id, nama)
    if not data:
        await interaction.response.send_message(
            f"Playlist **{nama}** tidak ketemu.", ephemeral=True
        )
        return
    del playlist_server(interaction.guild_id)[nama_asli]
    simpan_playlist()
    await interaction.response.send_message(
        f"🗑️ Playlist **{nama_asli}** dihapus."
    )


@playlist_group.command(name="hapuslagu", description="Hapus satu lagu dari playlist")
@app_commands.describe(
    nama="Nama playlist",
    nomor="Nomor lagu (lihat /playlist lihat)",
)
async def playlist_hapuslagu(
    interaction: discord.Interaction, nama: str, nomor: int
):
    nama_asli, data = cari_playlist(interaction.guild_id, nama)
    if not data:
        await interaction.response.send_message(
            f"Playlist **{nama}** tidak ketemu.", ephemeral=True
        )
        return
    if nomor < 1 or nomor > len(data["lagu"]):
        await interaction.response.send_message(
            f"Nomor lagu tidak valid — playlist **{nama_asli}** punya "
            f"{len(data['lagu'])} lagu.",
            ephemeral=True,
        )
        return
    lagu = data["lagu"].pop(nomor - 1)
    simpan_playlist()
    await interaction.response.send_message(
        f"🗑️ **{lagu['judul']}** dihapus dari playlist **{nama_asli}**."
    )


bot.tree.add_command(playlist_group)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        raise SystemExit("DISCORD_TOKEN belum diisi di .env")
    bot.run(DISCORD_TOKEN)
