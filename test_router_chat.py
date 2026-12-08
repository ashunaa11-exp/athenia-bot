"""Tes wiring /chat ATHENIA -> 9Router (OpenAI-compatible) + fallback Gemini.

Tes 1: server OpenAI palsu di localhost mengembalikan balasan kalengan;
     _jawab_chat harus memakai jalur router dan mengembalikan teks itu,
     dan request yang diterima harus berisi model + system + riwayat.
Tes 2: router mati (connection refused) -> fallback ke Gemini langsung
     (modul google.genai dipalsukan di sys.modules), balasan fallback keluar.
Tes 3: failover antar model 9Router — model pertama dibalas 429 (kuota
     habis), _jawab_chat harus coba model kedua dan mengembalikan balasannya.
Tes 4: respons SSE — 9Router membalas text/event-stream (bukan JSON),
     _jawab_chat harus menggabungkan potongan data: jadi satu balasan.
Tes 5: /belajar-coding — _jawab_coding harus coba OpenRouter dulu dan
     system prompt-nya persona lembut.
Tes 6: coding failover — OpenRouter 429 -> Agnes, dan system prompt-nya
     berubah jadi persona tengil (persona ikut provider).
Tes 7: gerbang pemilik — _boleh_belajar_coding hanya True untuk
     OWNER_DISCORD_ID atau OWNER_DISCORD_USERNAME, False untuk yang lain
     (dan untuk semua kalau keduanya kosong).
Tes 8: rantai /chat default tidak mengandung OpenRouter, dan _potong_pesan
     membagi balasan panjang jadi potongan <= 1900 karakter.
Tes 9: relay antar-server — _bersihkan_teks_relay menetralkan @everyone/@here
     dan memotong teks ke 2000 karakter.
Tes 10: tombol server relay — _tombol_server membuat satu tombol tautan
     berlabel nama server (tanpa embed), max 80 karakter.
Tes 11: peta balasan — _indeks_reply_map membangun indeks balik id pesan
     -> grup, _rapikan_reply_map membuang grup terlama di atas 200, dan
     _embed_balasan membuat kotak 'Replying to ...' untuk balasan.
Tes 12: kirim webhook — _kirim_relay_webhook tidak pernah meneruskan
     embeds=None (discord.py menghitung len(embeds) dan jatuh); kotak
     balasan ikut terkirim kalau ada.
Jalankan: ~/workspace/ashuna-music-bot/.venv/bin/python test_router_chat.py
"""
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# --- Server OpenAI palsu ---
# diterima["models"] mencatat model di tiap request, berurutan.
# Kalau diterima["gagalkan_gemini"] True, request bermodel gemini-3.6-flash
# dibalas 429 (simulasi kuota habis) supaya failover teruji.
# Kalau diterima["sse_mode"] True, semua request dibalas text/event-stream.
diterima = {"models": [], "gagalkan_gemini": False, "sse_mode": False}


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        panjang = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(panjang))
        diterima.setdefault("bodies", []).append(body)
        diterima["models"].append(body.get("model"))
        diterima["auth"] = self.headers.get("Authorization")
        diterima["path"] = self.path
        if diterima["sse_mode"]:
            potongan = (
                'data: {"choices": [{"delta": {"role": "assistant", "content": "ehh, "}}]}\n'
                'data: {"choices": [{"delta": {"content": "hai Dika~"}}]}\n'
                "data: [DONE]\n"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(potongan)))
            self.end_headers()
            self.wfile.write(potongan)
            return
        if diterima["gagalkan_gemini"] and body.get("model") == "gemini-3.6-flash":
            data = json.dumps(
                {"error": {"message": "You exceeded your current quota", "code": 429}}
            ).encode()
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if diterima.get("gagalkan_openrouter") and body.get(
            "model", ""
        ).startswith("openrouter/"):
            data = json.dumps(
                {"error": {"message": "Free model limit reached", "code": 429}}
            ).encode()
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        payload = {
            "choices": [{"message": {"role": "assistant", "content": "ehh, hai Dika~"}}]
        }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()

# --- Modul google.genai palsu (untuk tes fallback) ---
import types as py_types


class _Part:
    def __init__(self, text=None):
        self.text = text


class _Content:
    def __init__(self, role=None, parts=None):
        self.role = role
        self.parts = parts


class _Config:
    def __init__(self, system_instruction=None):
        self.system_instruction = system_instruction


class _Resp:
    text = "fallback: halo juga~"


class _Chat:
    async def send_message(self, pesan):
        _Chat.terakhir = pesan
        return _Resp()


class _Chats:
    def create(self, model=None, config=None, history=None):
        _Chats.terakhir = {"model": model, "history": history}
        return _Chat()


class _Aio:
    chats = _Chats()


class _Client:
    def __init__(self, api_key=None):
        self.aio = _Aio()


google_palsu = py_types.ModuleType("google")
genai_palsu = py_types.ModuleType("google.genai")
genai_palsu.Client = _Client
genai_palsu.types = py_types.SimpleNamespace(
    Content=_Content, Part=_Part, GenerateContentConfig=_Config
)
google_palsu.genai = genai_palsu
sys.modules["google"] = google_palsu
sys.modules["google.genai"] = genai_palsu

# --- Import bot (env router aktif, key palsu) ---
os.environ["ROUTER_BASE_URL"] = f"http://127.0.0.1:{port}/v1"
os.environ["ROUTER_API_KEY"] = "kunci-tes"
os.environ["ROUTER_MODEL"] = "gemini-3.6-flash"
os.environ["GEMINI_API_KEY"] = "kunci-gemini-tes"

import main as bot


async def tes_router():
    # Rantai /chat default: Agnes dulu, tanpa OpenRouter (Tes 8, sebagian).
    assert bot.ROUTER_MODELS == [
        "agnes/agnes-2.5-flash",
        "groq/openai/gpt-oss-120b",
    ], bot.ROUTER_MODELS
    assert all("openrouter" not in m for m in bot.ROUTER_MODELS)
    bot.memori_chat[123] = [
        {"role": "user", "content": "halo"},
        {"role": "assistant", "content": "hai~"},
    ]
    balasan = await bot._jawab_chat(123, "apa kabar?", nama="Dika", username="dika")
    assert balasan == "ehh, hai Dika~", f"balasan router salah: {balasan!r}"
    assert diterima["path"] == "/v1/chat/completions", diterima["path"]
    assert diterima["auth"] == "Bearer kunci-tes", diterima["auth"]
    body = diterima["bodies"][-1]
    assert body["model"] == "agnes/agnes-2.5-flash", body["model"]
    msgs = body["messages"]
    assert msgs[0]["role"] == "system", msgs[0]
    assert "tengil" in msgs[0]["content"], msgs[0]["content"][:120]
    assert msgs[1] == {"role": "user", "content": "Dika: halo"}, msgs[1]
    assert msgs[2] == {"role": "assistant", "content": "hai~"}, msgs[2]
    assert msgs[3] == {"role": "user", "content": "Dika: apa kabar?"}, msgs[3]
    print("Tes 1 (router) LULUS: balasan + format request benar")


async def tes_fallback():
    # Matikan router: arahkan ke port yang tidak ada yang mendengarkan.
    bot.ROUTER_BASE_URL = "http://127.0.0.1:1/v1"
    bot.memori_chat[456] = []
    balasan = await bot._jawab_chat(456, "halo?", nama="Dika", username="dika")
    assert balasan == "fallback: halo juga~", f"balasan fallback salah: {balasan!r}"
    assert _Chats.terakhir["model"] == "gemini-3.5-flash-lite"
    print("Tes 2 (fallback Gemini) LULUS: router mati -> Gemini langsung dipakai")


async def tes_failover():
    # Model pertama 429 -> bot harus coba model kedua dan memakai balasannya.
    diterima["gagalkan_gemini"] = True
    diterima["models"] = []
    bot.ROUTER_BASE_URL = f"http://127.0.0.1:{port}/v1"
    bot.ROUTER_MODELS = ["gemini-3.6-flash", "agnes/agnes-2.5-flash"]
    bot.memori_chat[789] = []
    balasan = await bot._jawab_chat(789, "halo?", nama="Dika", username="dika")
    assert balasan == "ehh, hai Dika~", f"balasan failover salah: {balasan!r}"
    assert diterima["models"] == [
        "gemini-3.6-flash",
        "agnes/agnes-2.5-flash",
    ], diterima["models"]
    print("Tes 3 (failover) LULUS: model pertama 429 -> model kedua dipakai")


async def tes_sse():
    # 9Router membalas SSE (bukan JSON) -> bot harus gabungkan potongannya.
    diterima["sse_mode"] = True
    diterima["gagalkan_gemini"] = False
    diterima["models"] = []
    bot.ROUTER_BASE_URL = f"http://127.0.0.1:{port}/v1"
    bot.ROUTER_MODELS = ["agnes/agnes-2.5-flash"]
    bot.memori_chat[101] = []
    balasan = await bot._jawab_chat(101, "halo?", nama="Dika", username="dika")
    assert balasan == "ehh, hai Dika~", f"balasan SSE salah: {balasan!r}"
    assert diterima["models"] == ["agnes/agnes-2.5-flash"], diterima["models"]
    print("Tes 4 (SSE) LULUS: respons text/event-stream diparse jadi balasan")


async def tes_coding():
    # /belajar-coding: OpenRouter dulu, persona lembut.
    diterima["sse_mode"] = False
    diterima["gagalkan_gemini"] = False
    diterima["gagalkan_openrouter"] = False
    diterima["models"] = []
    diterima["bodies"] = []
    bot.ROUTER_BASE_URL = f"http://127.0.0.1:{port}/v1"
    bot.ROUTER_MODELS_CODING = [
        "openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "agnes/agnes-2.5-flash",
    ]
    bot.memori_coding[202] = []
    balasan = await bot._jawab_coding(
        202, "buatkan fungsi python?", nama="Dika", username="dika"
    )
    assert balasan == "ehh, hai Dika~", f"balasan coding salah: {balasan!r}"
    assert diterima["models"] == [
        "openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    ], diterima["models"]
    sistem = diterima["bodies"][-1]["messages"][0]["content"]
    assert "lembut" in sistem, sistem[:120]
    assert "tengil" not in sistem
    print("Tes 5 (coding) LULUS: OpenRouter dulu + persona lembut")


async def tes_coding_failover():
    # OpenRouter 429 -> Agnes, persona berubah jadi tengil.
    diterima["gagalkan_openrouter"] = True
    diterima["models"] = []
    diterima["bodies"] = []
    bot.memori_coding[203] = []
    balasan = await bot._jawab_coding(
        203, "jelaskan loop?", nama="Dika", username="dika"
    )
    assert balasan == "ehh, hai Dika~", f"balasan failover coding salah: {balasan!r}"
    assert diterima["models"] == [
        "openrouter/nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        "agnes/agnes-2.5-flash",
    ], diterima["models"]
    sistem = diterima["bodies"][-1]["messages"][0]["content"]
    assert "tengil" in sistem, sistem[:120]
    assert "sangat lembut" not in sistem
    print("Tes 6 (coding failover) LULUS: OpenRouter 429 -> Agnes + persona tengil")


async def tes_gerbang_pemilik():
    bot.OWNER_DISCORD_ID = 123456
    bot.OWNER_DISCORD_USERNAME = "ashunaa_11"
    assert bot._boleh_belajar_coding(123456, "orang_lain") is True
    assert bot._boleh_belajar_coding(999, "ashunaa_11") is True
    assert bot._boleh_belajar_coding(999, "orang_lain") is False
    bot.OWNER_DISCORD_ID = 0
    bot.OWNER_DISCORD_USERNAME = ""
    assert bot._boleh_belajar_coding(123456, "ashunaa_11") is False
    assert bot._boleh_belajar_coding(999, "orang_lain") is False
    print("Tes 7 (gerbang pemilik) LULUS: hanya pemilik (ID/username) yang boleh")


async def tes_potong():
    teks = "\n".join(f"baris {i} " + "x" * 90 for i in range(60))
    potongan = bot._potong_pesan(teks)
    assert all(len(p) <= 1900 for p in potongan), [len(p) for p in potongan]
    assert "\n".join(potongan) == teks
    satu_baris = "y" * 5000
    potongan = bot._potong_pesan(satu_baris)
    assert all(len(p) <= 1900 for p in potongan), [len(p) for p in potongan]
    assert "".join(potongan) == satu_baris
    assert bot._potong_pesan("pendek") == ["pendek"]
    print("Tes 8 (potong pesan) LULUS: potongan <= 1900 karakter, isi utuh")


def tes_relay():
    assert bot._bersihkan_teks_relay("halo @everyone dan @here") == "halo @​everyone dan @​here"
    panjang = "z" * 2500
    hasil = bot._bersihkan_teks_relay(panjang)
    assert len(hasil) == 2001 and hasil.endswith("…")
    assert bot._bersihkan_teks_relay("biasa") == "biasa"
    print("Tes 9 (relay antar-server) LULUS: mention dinetralkan, teks dipotong 2000 karakter")


def tes_tombol_server():
    view = bot._tombol_server("Server Uji", "https://discord.com/channels/1/2")
    tombol = view.children[0]
    assert tombol.label == "Server Uji"
    assert tombol.url == "https://discord.com/channels/1/2"
    assert tombol.style == bot.discord.ButtonStyle.link
    panjang = bot._tombol_server("x" * 100, "https://discord.com/channels/1/2")
    assert len(panjang.children[0].label) == 80
    print("Tes 10 (tombol server) LULUS: label nama server, url tautan, max 80 karakter")


def tes_peta_balasan():
    bot.reply_map.clear()
    bot.msg_to_group.clear()
    bot.reply_map["100"] = {"author": "A", "isi": "halo", "salinan": {"1": 100, "2": 201}}
    bot.reply_map["101"] = {"author": "B", "isi": "hai", "salinan": {"1": 101, "3": 301}}
    bot._indeks_reply_map()
    assert bot.msg_to_group.get("201") == "100"
    assert bot.msg_to_group.get("301") == "101"
    assert bot.msg_to_group.get("100") == "100"
    for i in range(250):
        bot.reply_map[str(1000 + i)] = {"author": "X", "isi": "x", "salinan": {"1": 1000 + i}}
    bot._indeks_reply_map()
    bot._rapikan_reply_map()
    assert len(bot.reply_map) <= bot.REPLY_MAP_MAKS
    assert "100" not in bot.reply_map
    assert "201" not in bot.msg_to_group
    kotak = bot._embed_balasan("Raphael", "Hi")
    assert "Raphael" in kotak.description
    assert "> Hi" in kotak.description
    assert bot._embed_balasan("", "") is None
    bot.reply_map.clear()
    bot.msg_to_group.clear()
    print("Tes 11 (peta balasan) LULUS: indeks + pruning 200 grup + kotak reply jalan")


class _WebhookPalsu:
    def __init__(self):
        self.kwargs = None

    async def send(self, **kwargs):
        self.kwargs = kwargs
        return py_types.SimpleNamespace(id=999)


async def tes_kirim_webhook_tanpa_embed():
    palsu = _WebhookPalsu()
    asli = bot._webhook_global

    async def _wh_palsu(channel):
        return palsu

    bot._webhook_global = _wh_palsu
    try:
        pesan = py_types.SimpleNamespace(
            author=py_types.SimpleNamespace(
                display_name="Uji",
                display_avatar=py_types.SimpleNamespace(url="https://x/y.png")),
        )
        view = bot._tombol_server("Server", "https://discord.com/channels/1/2")
        hasil = await bot._kirim_relay_webhook(object(), pesan, "halo", view, None)
        assert hasil is not None and hasil.id == 999
        assert "embeds" not in palsu.kwargs or palsu.kwargs["embeds"] is not None
        kotak = bot._embed_balasan("A", "hi")
        hasil2 = await bot._kirim_relay_webhook(object(), pesan, "balas", view, kotak)
        assert palsu.kwargs.get("embeds") == [kotak]
        print("Tes 12 (kirim webhook) LULUS: tanpa kotak tidak ada embeds=None, dengan kotak embed ikut")
    finally:
        bot._webhook_global = asli


asyncio.run(tes_router())
asyncio.run(tes_fallback())
asyncio.run(tes_failover())
asyncio.run(tes_sse())
asyncio.run(tes_coding())
asyncio.run(tes_coding_failover())
asyncio.run(tes_gerbang_pemilik())
asyncio.run(tes_potong())
asyncio.run(tes_kirim_webhook_tanpa_embed())
tes_relay()
tes_tombol_server()
tes_peta_balasan()
server.shutdown()
print("SEMUA TES LULUS")
