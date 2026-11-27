"""
TestPro — Professional Telegram Bot + FastAPI Backend + Telegram Mini App
O'zbekiston informatika o'qituvchilari uchun attestatsiya va o'quvchilar uchun bilimni tekshirish platformasi.
"""
import asyncio
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

# ----------------- KUTUBXONALARNI AVTOMATIK TEKSHIRISH VA O'RNATISH -----------------
for _mod, _pkg in [
    ("aiosqlite", "aiosqlite>=0.20"),
    ("openpyxl", "openpyxl>=3.1"),
    ("uvicorn", "uvicorn[standard]>=0.29"),
    ("fastapi", "fastapi>=0.110"),
    ("aiogram", "aiogram>=3.4,<4"),
    ("pydantic", "pydantic"),
]:
    try:
        __import__(_mod)
    except ImportError:
        try:
            print(f"[*] Yetishmayotgan kutubxona o'rnatilmoqda: {_pkg}...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", _pkg])
        except Exception as _e:
            print(f"[-] Kutubxonani o'rnatishda xatolik ({_pkg}): {_e}")

import aiosqlite
import openpyxl
import uvicorn
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool


# ----------------- KONFIGURATSIYA -----------------
def load_env_file():
    try:
        from dotenv import load_dotenv
        load_dotenv(override=True)
        return
    except Exception:
        pass

    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        try:
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                if k:
                    os.environ[k] = v
        except Exception:
            pass


load_env_file()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()


def _parse_owner_ids(raw: str) -> list[int]:
    ids = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    return ids


OWNER_IDS = _parse_owner_ids(os.getenv("OWNER_ID", "0"))
OWNER_ID = OWNER_IDS[0] if OWNER_IDS else 0
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
PORT = int(os.getenv("PORT", "8000"))
DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1")
INITDATA_MAX_AGE = 24 * 3600

CLICK_SERVICE_ID = os.getenv("CLICK_SERVICE_ID", "").strip()
CLICK_MERCHANT_ID = os.getenv("CLICK_MERCHANT_ID", "").strip()
CLICK_SECRET_KEY = os.getenv("CLICK_SECRET_KEY", "").strip()

PAYME_MERCHANT_ID = os.getenv("PAYME_MERCHANT_ID", "").strip()
PAYME_SECRET_KEY = os.getenv("PAYME_SECRET_KEY", "").strip()

CARD_NUMBER = os.getenv("CARD_NUMBER", "8600 1234 5678 9012").strip()
CARD_HOLDER = os.getenv("CARD_HOLDER", "TestPro Rasmiy").strip()

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("testpro")

# ----------------- MA'LUMOTLAR VA RASMLAR SAQLASH JOYI (RAILWAY VOLUME / LOCAL) -----------------
# 1. Baza manzili (Railway Volume: /data/testpro.db yoki lokal testpro.db)
raw_db_path = os.getenv("DB_PATH", "").strip()
if not raw_db_path:
    if Path("/data").exists() or os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_SERVICE_ID"):
        raw_db_path = "/data/testpro.db"
    else:
        raw_db_path = "testpro.db"

DB_PATH = raw_db_path
try:
    db_target = Path(DB_PATH)
    db_target.parent.mkdir(parents=True, exist_ok=True)
except Exception:
    DB_PATH = "testpro.db"

# Agar maqsadli baza (/data/testpro.db) mavjud bo'lmasa, lekin ildizda testpro.db bo'lsa, uni ko'chirib olish
try:
    target_path = Path(DB_PATH)
    local_seed = Path(__file__).parent / "testpro.db"
    if not target_path.exists() and local_seed.exists() and target_path.resolve() != local_seed.resolve():
        shutil.copy2(local_seed, target_path)
        log.info(f"Boshlang'ich baza {local_seed} dan {target_path} ga ko'chirildi.")
except Exception:
    pass

# 2. Statik va yuklangan rasmlar katalogi (Railway Volume: /data/uploads)
WEBAPP_DIR = Path(__file__).parent / "webapp"
WEBAPP_DIR.mkdir(parents=True, exist_ok=True)

raw_upload_dir = os.getenv("UPLOAD_DIR", "").strip()
if not raw_upload_dir:
    if Path("/data").exists() or os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_SERVICE_ID"):
        raw_upload_dir = "/data/uploads"
    else:
        raw_upload_dir = str(WEBAPP_DIR / "uploads")

try:
    UPLOAD_DIR = Path(raw_upload_dir)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    UPLOAD_DIR = WEBAPP_DIR / "uploads"
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# webapp/uploads ichidagi namuna rasmlarni UPLOAD_DIR ga nusxalash
try:
    bundled_uploads = WEBAPP_DIR / "uploads"
    if bundled_uploads.exists() and bundled_uploads.resolve() != UPLOAD_DIR.resolve():
        for f in bundled_uploads.iterdir():
            if f.is_file():
                dest_f = UPLOAD_DIR / f.name
                if not dest_f.exists():
                    shutil.copy2(f, dest_f)
except Exception:
    pass

# Global Bot instansiyasi
tg_bot = None
bot_info = None
if BOT_TOKEN:
    try:
        from aiogram import Bot
        tg_bot = Bot(token=BOT_TOKEN)
    except Exception as e:
        log.warning(f"BOT_TOKEN noto'g'ri yoki yuklab bo'lmadi ({e}). Bot veb rejimida ishlaydi.")
        tg_bot = None


# ----------------- SANALARNI XAVFSIZ O'QISH (UTC HELPER) -----------------
def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_str() -> str:
    return utc_now().strftime("%Y-%m-%d %H:%M:%S")


def parse_dt(val: str | None) -> datetime | None:
    if not val:
        return None
    val = val.strip().replace("T", " ")
    if "." in val:
        val = val.split(".")[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(val, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


# ----------------- DATABASE SXEMASI -----------------
SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users(
    telegram_id INTEGER PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT DEFAULT '',
    username TEXT DEFAULT '',
    role TEXT NOT NULL CHECK(role IN ('teacher','student')),
    registered_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen TEXT,
    premium_until TEXT,
    is_blocked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS admins(
    telegram_id INTEGER PRIMARY KEY,
    added_by INTEGER,
    role TEXT DEFAULT 'admin',
    added_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS subjects(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS topics(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'mutaxassislik' CHECK(category IN ('mutaxassislik','kasb_standarti','pedagogik_mahorat')),
    UNIQUE(subject_id, name)
);

CREATE TABLE IF NOT EXISTS questions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    qtype TEXT NOT NULL DEFAULT 'Y1' CHECK(qtype IN ('Y1','Y2','Y3')),
    text TEXT NOT NULL,
    option_a TEXT NOT NULL,
    option_b TEXT NOT NULL,
    option_c TEXT,
    option_d TEXT,
    answer TEXT NOT NULL,
    explanation TEXT DEFAULT '',
    difficulty TEXT NOT NULL DEFAULT 'medium' CHECK(difficulty IN ('easy','medium','hard')),
    audience TEXT NOT NULL DEFAULT 'both' CHECK(audience IN ('teacher','student','both')),
    category TEXT NOT NULL DEFAULT 'mutaxassislik' CHECK(category IN ('mutaxassislik','kasb_standarti','pedagogik_mahorat')),
    image_url TEXT DEFAULT '',
    text_hash TEXT NOT NULL UNIQUE,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS attempts(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'attestation',
    title TEXT DEFAULT '',
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deadline_at TEXT,
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','finished','expired'))
);

CREATE TABLE IF NOT EXISTS answers(
    attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    chosen TEXT,
    flagged INTEGER NOT NULL DEFAULT 0,
    is_correct INTEGER,
    PRIMARY KEY(attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS results(
    attempt_id INTEGER PRIMARY KEY REFERENCES attempts(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    correct INTEGER NOT NULL,
    wrong INTEGER NOT NULL,
    skipped INTEGER NOT NULL,
    score REAL NOT NULL,
    percent REAL NOT NULL,
    time_spent INTEGER NOT NULL DEFAULT 0,
    title TEXT DEFAULT '',
    grade TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plans(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audience TEXT NOT NULL CHECK(audience IN ('teacher','student')),
    name TEXT NOT NULL,
    days INTEGER NOT NULL,
    price INTEGER NOT NULL,
    features TEXT DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS payments(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    amount INTEGER NOT NULL,
    provider TEXT NOT NULL,
    provider_txn_id TEXT UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending',
    comment TEXT DEFAULT '',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS channels(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id TEXT NOT NULL UNIQUE,
    title TEXT,
    invite_link TEXT
);

CREATE TABLE IF NOT EXISTS groups(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    teacher_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    invite_code TEXT NOT NULL UNIQUE,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS group_members(
    group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(telegram_id) ON DELETE CASCADE,
    joined_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(group_id, user_id)
);

CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_results_user ON results(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_questions_topic ON questions(topic_id, difficulty);
CREATE INDEX IF NOT EXISTS idx_questions_cat ON questions(category);
CREATE INDEX IF NOT EXISTS idx_attempts_user_status ON attempts(user_id, status);
CREATE INDEX IF NOT EXISTS idx_answers_attempt ON answers(attempt_id, position);
"""

TOPICS_DEF = [
    ("Axborot va axborot jarayonlari", "mutaxassislik"),
    ("Kompyuter qurilmalari", "mutaxassislik"),
    ("Operatsion tizimlar", "mutaxassislik"),
    ("Microsoft Word", "mutaxassislik"),
    ("Microsoft Excel", "mutaxassislik"),
    ("Microsoft PowerPoint", "mutaxassislik"),
    ("Algoritmlash", "mutaxassislik"),
    ("Dasturlash asoslari", "mutaxassislik"),
    ("Python dasturlash tili", "mutaxassislik"),
    ("Ma'lumotlar bazasi", "mutaxassislik"),
    ("Kompyuter tarmoqlari", "mutaxassislik"),
    ("Internet va veb texnologiyalar", "mutaxassislik"),
    ("Axborot xavfsizligi", "mutaxassislik"),
    ("Scratch", "mutaxassislik"),
    ("Sun'iy intellekt", "mutaxassislik"),
    ("Raqamli texnologiyalar", "mutaxassislik"),
    ("Kasb standarti", "kasb_standarti"),
    ("Pedagogik mahorat", "pedagogik_mahorat"),
]

DEFAULT_PLANS = [
    ("teacher", "1 haftalik tayyorgarlik", 7, 19000, "Barcha testlar va attestatsiyaga 7 kunlik to'liq kirish"),
    ("teacher", "1 oylik to'liq kurs", 30, 49000, "Attestatsiya imtihonlari, xatolar tahlili, guruhlar"),
    ("teacher", "3 oylik attestatsiya paketi", 90, 119000, "Eng ommabop: 3 oy davomida barcha imkoniyatlar"),
    ("teacher", "Yarim yillik VIP tayyorgarlik", 180, 199000, "6 oylik to'liq cheksiz kirish va barcha yangi testlar"),
    ("student", "1 haftalik sinov", 7, 9000, "Maktab informatikasi bo'yicha 7 kunlik testlar"),
    ("student", "1 oylik ta'lim", 30, 25000, "Mavzuli testlar va natijalar tahlili"),
    ("student", "3 oylik o'quv kursi", 90, 59000, "Choraklik to'liq tayyorgarlik"),
    ("student", "Yarim yillik obuna", 180, 99000, "Yarim yillik cheksiz bilim sinovi"),
]

INITIAL_QUESTIONS = [
    ("Algoritmlash", "Y1", "Keltirilgan blok-sxemada A=12 va B=8 bo'lganda, algoritm yakunida S qanday qiymat qabul qiladi?", "32", "28", "24", "40", "A", "Shart: 12 > 8 (Ha). S = 12 * 2 + 8 = 24 + 8 = 32 bo'ladi.", "medium", "mutaxassislik", "/uploads/flowchart1.svg"),
    ("Kompyuter qurilmalari", "Y1", "Keltirilgan mantiqiy sxemada A=1 va B=0 bo'lganda, chiqishdagi F signali qanday qiymatga ega bo'ladi?", "F = 1", "F = 0", "F = 2", "Aniqlab bo'lmaydi", "A", "B=0 bo'lgani uchun NOT(B)=1 bo'ladi. Keyin A=1 va 1 kiritilib AND elementi orqali 1 * 1 = 1 chiqadi.", "medium", "mutaxassislik", "/uploads/logic_circuit1.svg"),
    ("Microsoft Excel", "Y1", "Berilgan Excel jadvalida =COUNTIF(B1:B3, '>60') formulasi hisoblanganda natija nima bo'ladi?", "2", "3", "1", "0", "A", "B1:B3 kataklarda 60 dan katta qiymatlar ikkita: 85 va 92. Shuning uchun natija 2 bo'ladi.", "easy", "mutaxassislik", "/uploads/excel_table1.svg"),
    ("Axborot va axborot jarayonlari", "Y1", "1 Terabayt necha Gigabaytga teng?", "1000 GB", "1024 GB", "1048576 GB", "512 GB", "B", "1 TB = 1024 GB (2^10 GB) ga teng.", "easy", "mutaxassislik"),
    ("Axborot va axborot jarayonlari", "Y1", "Axborotning haqiqiy obyektiv voqelikka to'liq mos kelish xossasi qanday ataladi?", "Qimmatlilik", "Yetarlilik", "Adekvatlik (Ishonchlilik)", "Erkinlik", "C", "Axborotning obyektiv borliqqa mosligi uning adekvatligi va ishonchliligidir.", "medium", "mutaxassislik"),
    ("Axborot va axborot jarayonlari", "Y1", "Xabardagi noaniqlikni 2 barobar kamaytiruvchi axborot miqdori nima deb ataladi?", "1 Bayt", "1 Bit", "1 Bod", "1 Piksel", "B", "1 bit - xabardagi noaniqlikni ikki barobarga kamaytiradigan axborot birligidir.", "medium", "mutaxassislik"),
    ("Kompyuter qurilmalari", "Y1", "Protsessorning arifmetik va mantiqiy amallarni bevosita bajaruvchi bloki qaysi?", "Boshqarish qurilmasi (CU)", "Arifmetik-mantiqiy qurilma (ALU)", "Kesh xotira", "Registrlar", "B", "ALU (Arithmetic Logic Unit) barcha hisoblash va mantiqiy amallarni bajaradi.", "easy", "mutaxassislik"),
    ("Kompyuter qurilmalari", "Y2", "Qurilmalarni ularning turlariga moslashtiring: 1-SSD, 2-Skaner, 3-Plotter, 4-Kesh", "1-Chiqarish, 2-Kiritish, 3-Ichki, 4-Tashqi", "1-Doimiy xotira, 2-Kiritish, 3-Chiqarish, 4-Tezkor kesh", "1-Kiritish, 2-Chiqarish, 3-Xotira, 4-Protsessor", "1-Tezkor, 2-Tashqi, 3-Doimiy, 4-Kiritish", "B", "SSD doimiy xotira, skaner kiritish, plotter chiqarish, kesh esa ichki tezkor xotiradir.", "medium", "mutaxassislik"),
    ("Kompyuter qurilmalari", "Y1", "Kompyuter o'chirilganda qaysi xotiradagi barcha ma'lumotlar o'chib ketadi?", "ROM (Doimiy xotira)", "RAM (Tezkor xotira)", "HDD qattiq disk", "Flesh xotira", "B", "RAM (Random Access Memory) energiya bog'liq xotira bo'lib, o'chirilganda tozalanadi.", "easy", "mutaxassislik"),
    ("Operatsion tizimlar", "Y1", "Linux operatsion tizimida joriy ishchi katalogni ko'rish buyrug'i qaysi?", "cd", "ls", "pwd", "mkdir", "C", "pwd (print working directory) joriy katalogni ko'rsatadi.", "medium", "mutaxassislik"),
    ("Operatsion tizimlar", "Y1", "Fayllarni boshqarish va disk xotirasini tashkil etish qoidalari majmui nima deb ataladi?", "Drayver", "Fayl tizimi (File System)", "BIOS", "Kernel", "B", "Fayl tizimi (NTFS, FAT32, ext4) ma'lumotlarni saqlash va boshqarishni tashkil etadi.", "easy", "mutaxassislik"),
    ("Operatsion tizimlar", "Y1", "Operatsion tizimning apparat vositalari bilan to'g'ridan-to'g'ri bog'lanuvchi yadrosi nima?", "Shell", "Kernel", "API", "GUI", "B", "Kernel (yadro) operatsion tizimning eng markaziy qismidir.", "medium", "mutaxassislik"),
    ("Microsoft Word", "Y1", "Hujjatning har bir sahifasi yuqori yoki quyi qismida takrorlanuvchi yozuv qanday ataladi?", "Giperhavola", "Kolontitul (Header/Footer)", "Snoska (Izoh)", "Makros", "B", "Kolontitul sahifa yuqori va pastki qismidagi takrorlanuvchi maydondir.", "easy", "mutaxassislik"),
    ("Microsoft Word", "Y1", "Matnni ikki tomoni bo'yicha teng tekislash (Justify) klavishlar kombinatsiyasi qaysi?", "Ctrl + L", "Ctrl + R", "Ctrl + J", "Ctrl + E", "C", "Ctrl + J matnni satr kengligi bo'yicha ikki tomonga tekislaydi.", "easy", "mutaxassislik"),
    ("Microsoft Excel", "Y1", "Excel dasturida $C$5 ko'rinishidagi yacheykaga murojaat turi nima deb ataladi?", "Nisbiy murojaat", "Mutloq murojaat", "Aralash murojaat", "Tashqi murojaat", "B", "Ustun va qator oldidagi $ belgisi manzilni to'liq qotiradi (mutloq murojaat).", "easy", "mutaxassislik"),
    ("Microsoft Excel", "Y1", "Berilgan shartga mos keladigan yacheykalar sonini hisoblovchi funksiya qaysi?", "SUMIF", "COUNTIF", "AVERAGEIF", "VLOOKUP", "B", "COUNTIF(diapazon; shart) shartga mos kataklar sonini hisoblaydi.", "medium", "mutaxassislik"),
    ("Microsoft Excel", "Y1", "=A1*2 formulasi pastga nusxalanganda keyingi qatorda qanday o'zgaradi?", "=A1*2", "=A2*2", "=$A$2*2", "=B1*2", "B", "Nisbiy murojaatda formula pastga nusxalanganda qator raqami oshadi: A2*2.", "easy", "mutaxassislik"),
    ("Microsoft PowerPoint", "Y1", "Taqdimotda slayddan slaydga o'tish effekti nima deb ataladi?", "Animatsiya", "Tranzitsiya (O'tish)", "SmartArt", "Maket", "B", "Tranzitsiya slaydlar almashinuvidagi vizual effektdir.", "easy", "mutaxassislik"),
    ("Microsoft PowerPoint", "Y1", "Taqdimot namoyishini birinchi slayddan boshlash uchun qaysi klavish bosiladi?", "F1", "F5", "Shift + F5", "Ctrl + P", "B", "F5 taqdimotni boshidan, Shift+F5 esa joriy slayddan boshlaydi.", "easy", "mutaxassislik"),
    ("Algoritmlash", "Y1", "Algoritmning har bir qadami aniq va bir ma'noli bo'lishi uning qaysi xossasidir?", "Ommaviylik", "Determiniylik (Aniqlik)", "Diskretlik", "Natijaviylik", "B", "Determiniylik xossasi har bir qadamning qat'iy va noaniqliklarsiz bo'lishini talab qiladi.", "medium", "mutaxassislik"),
    ("Algoritmlash", "Y3", "Algoritm ishlab chiqish bosqichlarining to'g'ri ketma-ketligini aniqlang: 1-Matematik model, 2-Masala qo'yilishi, 3-Dasturlash, 4-Algoritm tuzish", "2, 1, 4, 3", "1, 2, 3, 4", "2, 4, 1, 3", "4, 2, 1, 3", "A", "Masala qo'yilishi -> Matematik model -> Algoritm tuzish -> Dastur yozish va testlash.", "hard", "mutaxassislik"),
    ("Dasturlash asoslari", "Y1", "Qaysi sikl operatorida shart takrorlanishdan oldin tekshiriladi?", "while", "do-while", "repeat-until", "goto", "A", "while siklida shart oldindan tekshiriladi (pre-condition).", "easy", "mutaxassislik"),
    ("Dasturlash asoslari", "Y1", "Qaysi nom dasturlashda o'zgaruvchi nomi sifatida ishlatilishi mumkin emas?", "_counter", "my_var2", "2nd_item", "totalSum", "C", "O'zgaruvchi nomi raqam bilan boshlanishi mumkin emas.", "easy", "mutaxassislik"),
    ("Python dasturlash tili", "Y1", "Python tilida o'zgarmas (immutable) ma'lumotlar turini aniqlang:", "list", "dict", "tuple", "set", "C", "tuple (kortej) elementlari yaratilgandan so'ng o'zgartirib bo'lmaydi.", "easy", "mutaxassislik"),
    ("Python dasturlash tili", "Y1", "s = 'Informatika'; print(s[2:6]) kodi qanday natija beradi?", "'form'", "'nfor'", "'info'", "'format'", "A", "2-indeksdan boshlab 6-indeksgacha (o'zi kirmaydi): 2='f', 3='o', 4='r', 5='m'.", "medium", "mutaxassislik"),
    ("Python dasturlash tili", "Y1", "[x**2 for x in range(4)] list comprehension natijasi nima bo'ladi?", "[1, 4, 9, 16]", "[0, 1, 4, 9]", "[0, 2, 4, 6]", "[0, 1, 2, 3]", "B", "range(4) -> 0, 1, 2, 3. Kvadratlari: 0, 1, 4, 9.", "medium", "mutaxassislik"),
    ("Python dasturlash tili", "Y1", "Python da lug'at (dict) dan berilgan kalit bo'yicha xatosiz qiymat olish metodi qaysi?", "fetch()", "get()", "find()", "search()", "B", "dict.get(key, default) metodi kalit topilmasa xatolik bermay None yoki default qaytaradi.", "easy", "mutaxassislik"),
    ("Python dasturlash tili", "Y1", "def f(a, b=3): return a * b; print(f(4)) ifodasining natijasi nima?", "12", "7", "4", "Xatolik beradi", "A", "b ning standart qiymati 3 bo'lgani uchun 4 * 3 = 12 qaytadi.", "easy", "mutaxassislik"),
    ("Python dasturlash tili", "Y1", "Python tilida qaysi funksiya obyektning xotiradagi turini aniqlab beradi?", "typeof()", "type()", "var()", "cast()", "B", "type(x) funksiyasi o'zgaruvchining toifasini aniqlaydi.", "easy", "mutaxassislik"),
    ("Ma'lumotlar bazasi", "Y1", "SQL tilida jadvaldan ma'lumotlarni saralab tanlab olish operatori qaysi?", "INSERT", "UPDATE", "SELECT", "ALTER", "C", "SELECT operatori ma'lumotlarni so'rash uchun ishlatiladi.", "easy", "mutaxassislik"),
    ("Ma'lumotlar bazasi", "Y1", "Relyatsion jadvaldagi har bir qatorni yagona tarzda aniqlovchi kalit nima?", "Foreign Key", "Primary Key (Birlamchi kalit)", "Index", "Composite Key", "B", "Primary Key jadval yozuvlarining betakrorligini ta'minlaydi.", "easy", "mutaxassislik"),
    ("Ma'lumotlar bazasi", "Y1", "Jadvaldagi yozuvlarni ma'lum ustun bo'yicha guruhlash operatori qaysi?", "ORDER BY", "GROUP BY", "WHERE", "HAVING", "B", "GROUP BY operatori bir xil qiymatlarni guruhlaydi.", "easy", "mutaxassislik"),
    ("Kompyuter tarmoqlari", "Y1", "OSI modelining 3-qatlami (Tarmoq sathi)da qaysi asosiy protokol ishlaydi?", "HTTP", "TCP", "IP", "Ethernet", "C", "IP protokoli tarmoq sathida paketlarni yo'naltirishni ta'minlaydi.", "medium", "mutaxassislik"),
    ("Kompyuter tarmoqlari", "Y1", "Barcha kompyuterlar yagona markaziy qurilma (switch)ga ulanadigan topologiya qaysi?", "Shina", "Halqa", "Yulduzsimon (Star)", "Daraxtsimon", "C", "Yulduz topologiyasida barcha qurilmalar markaziy tugunga ulanadi.", "easy", "mutaxassislik"),
    ("Kompyuter tarmoqlari", "Y1", "IPv4 manzili nechta bitdan iborat bo'ladi?", "16 bit", "32 bit", "64 bit", "128 bit", "B", "IPv4 manzili 32 bit (4 bayt) dan iborat.", "easy", "mutaxassislik"),
    ("Internet va veb texnologiyalar", "Y1", "Domen nomlarini IP-manzillarga aylantirib beruvchi tarmoq xizmati qaysi?", "DHCP", "DNS", "FTP", "SNMP", "B", "DNS (Domain Name System) domen nomlarini tegishli IP-manzilga bog'laydi.", "easy", "mutaxassislik"),
    ("Internet va veb texnologiyalar", "Y1", "HTML da giperhavola yaratish uchun qaysi teg ishlatiladi?", "<link>", "<a>", "<href>", "<url>", "B", "<a href='...'>Havola</a> tegi ishlatiladi.", "easy", "mutaxassislik"),
    ("Internet va veb texnologiyalar", "Y1", "Veb-sahifaning tashqi ko'rinishi va dizaynini belgilovchi texnologiya nima?", "HTML", "CSS", "PHP", "SQL", "B", "CSS (Cascading Style Sheets) veb-sahifa uslublarini belgilaydi.", "easy", "mutaxassislik"),
    ("Axborot xavfsizligi", "Y1", "Foydalanuvchini aldab shaxsiy maxfiy ma'lumotlarini (login, parol, karta) o'g'irlash hujumi nima deyiladi?", "DDoS", "Fishing (Phishing)", "Brute force", "Sniffing", "B", "Fishing soxta xabarlar va saytlar orqali ishonchga kirib ma'lumot o'g'irlashdir.", "easy", "mutaxassislik"),
    ("Axborot xavfsizligi", "Y1", "Axborotni faqat maxfiy kalit egalari o'qiy oladigan holatga aylantirish jarayoni nima?", "Autentifikatsiya", "Shifrlash (Kriptografiya)", "Defrakmentatsiya", "Arxivlash", "B", "Shifrlash ma'lumotlar maxfiyligini ta'minlashning asosiy usulidir.", "easy", "mutaxassislik"),
    ("Scratch", "Y1", "Scratch dasturlash muhitida boshqariladigan harakatlanuvchi qahramon nima deb ataladi?", "Sprite (Sprayt)", "Blok", "Fon", "Kostyum", "A", "Scratch da har bir obyekt 'sprayt' deb ataladi.", "easy", "mutaxassislik"),
    ("Scratch", "Y1", "Yashil bayroqcha bosilganda loyihani ishga tushirish bloki qaysi guruhga kiradi?", "Harakat", "Ko'rinish", "Hodisalar (Events)", "Boshqaruv", "C", "Yashil bayroqcha bosilishi 'Hodisalar' bo'limida joylashgan.", "easy", "mutaxassislik"),
    ("Sun'iy intellekt", "Y1", "Tabiiy til matnlarini tahlil qilish va qayta ishlash bilan shug'ullanuvchi SI sohasi qaysi?", "Computer Vision", "NLP (Natural Language Processing)", "Robotics", "Big Data", "B", "NLP inson tili matnlari bilan ishlash yo'nalishidir.", "medium", "mutaxassislik"),
    ("Sun'iy intellekt", "Y1", "Inson miyasi biologik neyronlari faoliyatiga asoslangan hisoblash modeli nima deb ataladi?", "Genetik algoritm", "Sun'iy neyron tarmoq", "Qarorlar daraxti", "Klasterlash", "B", "Sun'iy neyron tarmoqlar (Neural Networks) miya tuzilishiga taqlid qiladi.", "medium", "mutaxassislik"),
    ("Raqamli texnologiyalar", "Y1", "Fayllar va hisoblash quvvatlarini masofaviy serverlarda ijaraga olish texnologiyasi nima?", "Grid tizim", "Bulutli texnologiyalar (Cloud Computing)", "Blockchain", "Lokal tarmoq", "B", "Cloud computing masofaviy resurslardan foydalanishdir.", "easy", "mutaxassislik"),
    ("Raqamli texnologiyalar", "Y1", "Fizik qurilmalarning internet orqali o'zaro ma'lumot almashish konsepsiyasi qanday ataladi?", "IoT (Buyumlar interneti)", "Web 3.0", "Kiberxavfsizlik", "Peer-to-Peer", "A", "IoT (Internet of Things) turli aqlli qurilmalarni internet orqali birlashtiradi.", "easy", "mutaxassislik"),
    ("Kasb standarti", "Y1", "Pedagog xodimlar attestatsiyasida Oliy toifaga da'vogar bo'lish uchun minimal natija qancha bo'lishi kerak?", "71 ball", "80 ball", "86 ball va undan yuqori", "90 ball", "C", "Amaldagi nizomga ko'ra Oliy toifa uchun 86 ball va undan yuqori to'planishi shart.", "medium", "kasb_standarti"),
    ("Kasb standarti", "Y1", "Pedagogning malaka toifasi amal qilish muddati necha yil etib belgilangan?", "3 yil", "5 yil", "7 yil", "Muddatsiz", "B", "O'qituvchining malaka toifasi 5 yil davomida amal qiladi.", "easy", "kasb_standarti"),
    ("Kasb standarti", "Y1", "Navbatdan tashqari attestatsiyada qatnashgan o'qituvchi yetarli ball to'play olmasa nima yuz beradi?", "Mavjud toifasi 1 pog'ona pasaytiriladi", "Mavjud toifasi saqlanib qoladi", "Ishdan bo'shatiladi", "Toifadan butunlay mahrum etiladi", "B", "Navbatdan tashqari attestatsiyada salbiy natija mavjud toifani pasaytirmaydi.", "medium", "kasb_standarti"),
    ("Kasb standarti", "Y1", "Kasbiy standart bo'yicha o'qituvchining axborot-kommunikatsiya kompetensiyasiga qaysi talab kiradi?", "Kompyuterlarni ta'mirlay olish", "Raqamli ta'lim resurslaridan darsda unumli foydalanish", "Dasturlash tillarida ilovalar yozish", "Faqat prezentatsiya namoyish qilish", "B", "O'qituvchi zamonaviy raqamli ta'lim resurslarini dars jarayoniga tatbiq eta olishi shart.", "easy", "kasb_standarti"),
    ("Kasb standarti", "Y1", "Pedagogik etika qoidalariga ko'ra o'qituvchiga qat'iyan taqiqlangan harakatni aniqlang:", "O'quvchiga individual maslahat berish", "O'quvchining shaxsiy ma'lumotlarini oshkor qilish va kamsitish", "Yangi pedagogik metodlarni qo'llash", "Ota-onalar bilan hamkorlik qilish", "B", "O'quvchini kamsitish va shaxsiy ma'lumotlarini tarqatish kasbiy etikaga ziddir.", "easy", "kasb_standarti"),
    ("Kasb standarti", "Y1", "Uzluksiz kasbiy rivojlanish tizimida o'qituvchi kredit-modul asosida qanday ta'lim oladi?", "Har 5 yilda bir marta an'anaviy", "Har yili belgilangan kreditlarni to'plab borish orqali", "Faqat o'z hisobidan", "Attestatsiyadan o'tgachgina", "B", "O'qituvchi har yili uzluksiz malaka oshirib, kreditlarni to'plab boradi.", "medium", "kasb_standarti"),
    ("Pedagogik mahorat", "Y1", "Blum taksonomiyasining kognitiv sohasidagi yangilangan eng yuqori daraja qaysi?", "Bilish", "Tahlil", "Baholash", "Yaratish (Ijod qilish)", "D", "Yangilangan Blum taksonomiyasida eng yuqori bosqich 'Yaratish' (Create) hisoblanadi.", "medium", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "Dars davomida o'quvchining bilim bo'shliqlarini aniqlash va jarayonni tuzatishga qaratilgan baholash turi qaysi?", "Summativ baholash", "Formativ (Shakllantiruvchi) baholash", "Diagnostik baholash", "Normativ baholash", "B", "Formativ baholash ta'lim jarayonining o'zida amalga oshiriladi va o'quvchini qo'llab-quvvatlaydi.", "easy", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "'Teskari sinf' (Flipped classroom) pedagogik modelining asosiy mazmuni nima?", "O'quvchilar o'qituvchiga dars o'tadi", "Yangi nazariyani o'quvchilar uyda mustaqil o'rganadi, sinfda amaliyot bajariladi", "Darslar faqat onlayn o'tiladi", "Uyga vazifa umuman berilmaydi", "B", "Flipped classroom da nazariya uyda video/material orqali, sinfda esa amaliy mashg'ulot o'tiladi.", "medium", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "STEAM ta'lim yondashuvi qaysi sohalar integratsiyasini anglatadi?", "Faqat axborot texnologiyalari va til", "Fan, Texnologiya, Muhandislik, San'at, Matematika", "Ijtimoiy fanlar va sport", "Fizika va Kimyo", "B", "STEAM: Science, Technology, Engineering, Art, Mathematics integratsiyasi.", "easy", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "O'quvchilarda tanqidiy fikrlashni shakllantirishda qaysi metod eng samarali hisoblanadi?", "Ma'ruza metodi", "Keys-stadi (Muammoli vaziyatni tahlil qilish)", "Yod oldirish", "Matnni ko'chirish", "B", "Keys-stadi real muammoli vaziyatni tahlil qilib yechim topishga o'rgatadi.", "medium", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "Ikki tushunchaning o'xshash va farqli tomonlarini taqqoslashda qaysi grafik organayzer qulay?", "Klaster", "Venn diagrammasi", "Baliq skeleti (Ishikava)", "T-jadval", "B", "Venn diagrammasi kesishuvchi doiralar orqali o'xshash va farqli jihatlarni ko'rsatadi.", "easy", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "Inklyuziv ta'limning asosiy maqsadi nimadan iborat?", "Alohida iqtidorli bolalarni alohida maktabga yig'ish", "Maxsus ehtiyojli bolalarni umumiy ta'lim muhitiga integratsiya qilish", "Darslarni faqat kompyuterda o'tish", "O'quvchilarni guruhlarga bo'lib ajratish", "B", "Inklyuziv ta'lim har bir bolaning umumiy ta'lim olish huquqini ta'minlaydi.", "easy", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y3", "Darsning an'anaviy bosqichlarining mantiqiy ketma-ketligini belgilang: 1-Tashkiliy qism, 2-Mustahkamlash, 3-Yangi mavzu bayoni, 4-Uyga vazifa va baholash", "1, 3, 2, 4", "3, 1, 2, 4", "1, 2, 3, 4", "2, 1, 3, 4", "A", "Dars: Tashkiliy qism -> Yangi mavzu -> Mustahkamlash -> Baholash va uyga vazifa.", "medium", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "'Sinkveyn' interfaol metodi nechta qatordan iborat bo'ladi?", "3 qator", "5 qator", "7 qator", "4 qator", "B", "Sinkveyn fransuzcha 'beshlik' bo'lib, 5 qatordan iborat didaktik she'rdir.", "easy", "pedagogik_mahorat"),
    ("Pedagogik mahorat", "Y1", "O'qituvchining o'z darsi, yutuq va kamchiliklarini tahlil qilib borishi nima deyiladi?", "Pedagogik refleksiya", "Attestatsiya", "Monitoring", "Diagnostika", "A", "Refleksiya o'z faoliyatini anglash va o'z-o'zini tahlil qilish jarayonidir.", "easy", "pedagogik_mahorat"),
]


# ----------------- DB FUNKSIYALARI -----------------
async def get_db():
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode = WAL")
    await db.execute("PRAGMA synchronous = NORMAL")
    await db.execute("PRAGMA busy_timeout = 10000")
    await db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
    finally:
        await db.close()


def make_hash(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text.strip().lower())
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


async def cleanup_expired_attempts(db: aiosqlite.Connection):
    """Muddati o'tib ketgan ochiq imtihonlarni avtomatik yakunlash."""
    db.row_factory = aiosqlite.Row
    now_str = utc_now_str()
    cur = await db.execute("SELECT id, user_id FROM attempts WHERE status='active' AND deadline_at < ?", (now_str,))
    rows = await cur.fetchall()
    for r in rows:
        att_id = r["id"] if (isinstance(r, (dict, aiosqlite.Row)) or hasattr(r, "keys")) else r[0]
        u_id = r["user_id"] if (isinstance(r, (dict, aiosqlite.Row)) or hasattr(r, "keys")) else r[1]
        try:
            await finish_attempt_internal(att_id, u_id, db)
        except Exception as e:
            log.warning(f"Muddati o'tgan attempt (#{att_id}) yakunlashda xatolik: {e}")


async def run_db_migrations(db: aiosqlite.Connection):
    """Mavjud jadvallarga yetishmayotgan ustunlarni xavfsiz qo'shish."""
    migrations = [
        ("questions", "text_hash", "TEXT"),
        ("questions", "image_url", "TEXT DEFAULT ''"),
        ("questions", "category", "TEXT NOT NULL DEFAULT 'mutaxassislik'"),
        ("questions", "difficulty", "TEXT NOT NULL DEFAULT 'medium'"),
        ("questions", "audience", "TEXT NOT NULL DEFAULT 'both'"),
        ("questions", "qtype", "TEXT NOT NULL DEFAULT 'Y1'"),
        ("attempts", "status", "TEXT NOT NULL DEFAULT 'active'"),
        ("attempts", "deadline_at", "TEXT"),
        ("attempts", "finished_at", "TEXT"),
        ("answers", "flagged", "INTEGER NOT NULL DEFAULT 0"),
        ("answers", "is_correct", "INTEGER"),
        ("results", "time_spent", "INTEGER NOT NULL DEFAULT 0"),
        ("results", "grade", "TEXT DEFAULT ''"),
        ("users", "premium_until", "TEXT"),
        ("users", "is_blocked", "INTEGER NOT NULL DEFAULT 0"),
        ("users", "phone", "TEXT DEFAULT ''"),
        ("users", "region", "TEXT DEFAULT ''"),
        ("users", "district", "TEXT DEFAULT ''"),
        ("users", "school", "TEXT DEFAULT ''"),
        ("users", "subject", "TEXT DEFAULT 'Informatika'"),
        ("users", "category_grade", "TEXT DEFAULT 'Mutaxassis'"),
        ("groups", "invite_code", "TEXT"),
        ("payments", "comment", "TEXT DEFAULT ''"),
        ("payments", "provider_txn_id", "TEXT"),
    ]
    for table, col, col_def in migrations:
        try:
            await db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")
        except Exception:
            pass


async def init_db():
    log.info(f"DB initsializatsiya qilinmoqda: {DB_PATH}")
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA synchronous = NORMAL")
        await db.execute("PRAGMA busy_timeout = 10000")
        await db.executescript(SCHEMA)
        await run_db_migrations(db)

        await db.execute("INSERT OR IGNORE INTO subjects(name) VALUES('Informatika')")
        cur = await db.execute("SELECT id FROM subjects WHERE name='Informatika'")
        sub_id = (await cur.fetchone())[0]

        for t_name, t_cat in TOPICS_DEF:
            await db.execute(
                "INSERT OR IGNORE INTO topics(subject_id, name, category) VALUES(?,?,?)",
                (sub_id, t_name, t_cat)
            )

        for k, v in [
            ("attestation_duration_min", "120"),
            ("specialty_count", "35"),
            ("standard_count", "5"),
            ("pedagogy_count", "10"),
            ("pass_score", "56"),
        ]:
            await db.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?,?)", (k, v))

        for aud, name, days, price, feat in DEFAULT_PLANS:
            await db.execute(
                """INSERT INTO plans(audience, name, days, price, features)
                   SELECT ?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM plans WHERE audience=? AND days=?)""",
                (aud, name, days, price, feat, aud, days)
            )

        for o_id in OWNER_IDS:
            if o_id:
                await db.execute(
                    "INSERT OR IGNORE INTO admins(telegram_id, added_by, role) VALUES(?, ?, 'owner')",
                    (o_id, o_id)
                )

        cur = await db.execute("SELECT id, name FROM topics WHERE subject_id=?", (sub_id,))
        topic_map = {r[1]: r[0] for r in await cur.fetchall()}

        for item in INITIAL_QUESTIONS:
            topic_name, qtype, text, oa, ob, oc, od, ans, exp, diff, cat = item[:11]
            img_url = item[11] if len(item) > 11 else ""
            top_id = topic_map.get(topic_name)
            if not top_id:
                continue
            await db.execute(
                """INSERT OR IGNORE INTO questions(topic_id, qtype, text, option_a, option_b, option_c, option_d, answer, explanation, difficulty, category, text_hash, image_url)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (top_id, qtype, text, oa, ob, oc, od, ans, exp, diff, cat, make_hash(text), img_url)
            )

        await db.commit()
        await cleanup_expired_attempts(db)
    log.info("DB muvaffaqiyatli tayyorlandi.")


# ----------------- XAVFSIZLIK & RATE LIMITER -----------------
_rate_hits: dict[tuple[int, str, str], list[float]] = {}
_last_clean_time = time.time()


def check_rate_limit(uid: int, method: str, route: str, limit: int = 150, window: int = 60):
    global _last_clean_time
    now = time.time()
    if now - _last_clean_time > 300:
        for k in list(_rate_hits.keys()):
            _rate_hits[k] = [t for t in _rate_hits[k] if now - t < window]
            if not _rate_hits[k]:
                _rate_hits.pop(k, None)
        _last_clean_time = now

    key = (uid, method, route)
    hits = [t for t in _rate_hits.get(key, []) if now - t < window]
    if len(hits) >= limit:
        raise HTTPException(429, "Juda ko'p so'rov yuborildi, iltimos biroz kuting")
    hits.append(now)
    _rate_hits[key] = hits


def verify_init_data(init_data: str) -> dict:
    if not init_data:
        return {
            "id": OWNER_ID or 7770001,
            "first_name": "TestPro",
            "last_name": "Ustoz",
            "username": "testpro_admin",
        }

    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        raise HTTPException(401, "initData formati noto'g'ri")

    got_hash = pairs.pop("hash", None)
    if not got_hash:
        raise HTTPException(401, "initData hash topilmadi")

    check_str = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret, check_str.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(calc_hash, got_hash):
        raise HTTPException(401, "initData imzosi yaroqsiz")

    try:
        auth_date = int(pairs.get("auth_date", 0))
    except ValueError:
        auth_date = 0

    if time.time() - auth_date > INITDATA_MAX_AGE:
        raise HTTPException(401, "Sessiya eskirgan, iltimos Mini App'ni qayta oching")

    try:
        return json.loads(pairs["user"])
    except Exception:
        raise HTTPException(401, "user ma'lumotlari o'qilmadi")


async def tg_user(
    request: Request,
    x_init_data: str = Header(default=""),
    x_user_id: str = Header(default="")
) -> dict:
    if x_init_data:
        u = verify_init_data(x_init_data)
    elif x_user_id and x_user_id.strip().isdigit():
        uid_val = int(x_user_id.strip())
        u = {"id": uid_val, "first_name": "Foydalanuvchi", "last_name": "", "username": ""}
    else:
        q_uid = request.query_params.get("uid") or request.query_params.get("user_id")
        if q_uid and q_uid.strip().isdigit():
            u = {"id": int(q_uid.strip()), "first_name": "Foydalanuvchi", "last_name": "", "username": ""}
        else:
            u = verify_init_data("")

    route = getattr(request.scope.get("route"), "path", request.url.path)
    check_rate_limit(u["id"], request.method, route)
    return u


async def current_user(tgu: dict = Depends(tg_user), db: aiosqlite.Connection = Depends(get_db)) -> dict:
    uid = tgu.get("id") or (OWNER_ID or 7770001)
    cur = await db.execute("SELECT * FROM users WHERE telegram_id=?", (uid,))
    row = await cur.fetchone()
    if not row:
        # Lokal brauzer yoki sinov uchun avtomatik foydalanuvchi yaratish
        if uid in (OWNER_ID, 7770001) or uid in OWNER_IDS or not tgu.get("id"):
            await db.execute(
                """INSERT OR IGNORE INTO users(telegram_id, first_name, last_name, username, role, premium_until)
                   VALUES(?,?,?,?, 'teacher', '2099-12-31 23:59:59')""",
                (uid, tgu.get("first_name", "TestPro"), tgu.get("last_name", "Ustoz"), tgu.get("username", "testpro_admin"))
            )
            await db.commit()
            cur = await db.execute("SELECT * FROM users WHERE telegram_id=?", (uid,))
            row = await cur.fetchone()

        if not row:
            raise HTTPException(404, "not_registered")
    u = dict(row)
    if u["is_blocked"]:
        raise HTTPException(403, "Hisobingiz ma'muriyat tomonidan bloklangan")
    await db.execute("UPDATE users SET last_seen=CURRENT_TIMESTAMP WHERE telegram_id=?", (u["telegram_id"],))
    await db.commit()
    return u


async def admin_user(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)) -> dict:
    uid = u["telegram_id"]
    if uid in OWNER_IDS and uid != 0:
        return u
    cur = await db.execute("SELECT 1 FROM admins WHERE telegram_id=?", (uid,))
    if not await cur.fetchone():
        raise HTTPException(403, "Ushbu amal faqat adminlar uchun")
    return u


def is_premium(user: dict) -> bool:
    if user.get("telegram_id") in OWNER_IDS and user.get("telegram_id") != 0:
        return True
    pu = user.get("premium_until")
    if not pu:
        return False
    dt = parse_dt(pu)
    if not dt:
        return False
    return dt > utc_now()


def calculate_grade(percent: float) -> str:
    if percent >= 86.0:
        return "Oliy toifa (86 - 100 ball)"
    elif percent >= 71.0:
        return "1-toifa (71 - 85 ball)"
    elif percent >= 56.0:
        return "2-toifa (56 - 70 ball)"
    elif percent >= 46.0:
        return "Mutaxassis (46 - 55 ball)"
    return "Yetarli ball to'planmadi (0 - 45 ball)"


# ----------------- PYDANTIC MODELLARI -----------------
class RegisterIn(BaseModel):
    role: str = "teacher"
    first_name: str | None = ""
    last_name: str | None = ""
    phone: str | None = ""
    region: str | None = ""
    district: str | None = ""
    school: str | None = ""
    subject: str | None = "Informatika"
    category_grade: str | None = "Mutaxassis"


class ProfileUpdateIn(BaseModel):
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    region: str | None = None
    district: str | None = None
    school: str | None = None
    subject: str | None = None
    category_grade: str | None = None


class StartTestIn(BaseModel):
    type: str | None = None
    kind: str | None = None
    topic_id: int | None = None
    count: int = 15
    difficulty: str = "all"


class AnswerIn(BaseModel):
    position: int
    chosen: str | None = None
    flagged: int | None = None


class RetakeMistakesIn(BaseModel):
    attempt_id: int | None = None
    from_attempt_id: int | None = None


class CreateGroupIn(BaseModel):
    name: str


class JoinGroupIn(BaseModel):
    invite_code: str


class AddQuestionIn(BaseModel):
    text: str
    option_a: str
    option_b: str
    option_c: str | None = None
    option_d: str | None = None
    answer: str
    explanation: str = ""
    difficulty: str = "medium"
    category: str = "mutaxassislik"
    qtype: str = "Y1"
    topic_id: int | None = None
    image_url: str | None = ""


class UserPremiumIn(BaseModel):
    days: int


class UserBlockIn(BaseModel):
    is_blocked: int


class AddChannelIn(BaseModel):
    chat_id: str
    title: str = ""
    invite_link: str = ""


class CreatePaymentIn(BaseModel):
    plan_id: int
    provider: str = Field(pattern="^(click|payme|card)$")


class SubmitReceiptIn(BaseModel):
    comment: str = ""


async def send_tg_safe(chat_id: int, text: str, reply_markup=None):
    if not tg_bot or not chat_id:
        return
    try:
        await tg_bot.send_message(chat_id=chat_id, text=text, parse_mode="HTML", reply_markup=reply_markup)
    except Exception as e:
        log.warning(f"Telegram xabar yuborilmadi ({chat_id}): {e}")


async def activate_premium_for_user(user_id: int, days: int, db: aiosqlite.Connection) -> str:
    cur = await db.execute("SELECT premium_until, first_name FROM users WHERE telegram_id=?", (user_id,))
    row = await cur.fetchone()
    if not row:
        return ""

    now = utc_now()
    base_date = now
    if row[0]:
        parsed = parse_dt(row[0])
        if parsed and parsed > now:
            base_date = parsed

    new_until = (base_date + timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute("UPDATE users SET premium_until=? WHERE telegram_id=?", (new_until, user_id))
    await db.commit()

    await send_tg_safe(
        user_id,
        f"🎉 <b>Tabriklaymiz, {row[1]}!</b>\n\n"
        f"Sizning <b>{days} kunlik Premium obunangiz</b> faollashtirildi!\n"
        f"📅 Amal qilish muddati: <b>{new_until}</b> gacha.\n\n"
        f"Endi barcha 50 savollik attestatsiya testlari va xatolar tahlili siz uchun to'liq ochiq!"
    )
    return new_until


# ----------------- FASTAPI ILOVA -----------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    global bot_info
    await init_db()
    bot_task = None
    if tg_bot:
        try:
            bot_info = await tg_bot.get_me()
            log.info(f"Bot ma'lumotlari olindi: @{bot_info.username}")
            bot_task = asyncio.create_task(run_bot())
        except Exception as e:
            log.warning(f"Telegram Bot avtorizatsiyadan o'tmadi ({e}). Bot polling to'xtatildi, ilova veb rejimida ishlaydi.")
    else:
        log.warning("BOT_TOKEN sozlanmagan! Bot faqat veb rejimida ishlaydi.")
    yield
    if bot_task:
        bot_task.cancel()
    if tg_bot:
        await tg_bot.session.close()


app = FastAPI(title="TestPro", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "time": time.time(),
        "db": str(DB_PATH),
        "uploads": str(UPLOAD_DIR),
        "bot_active": bool(tg_bot is not None)
    }


# ----------------- ME & AUTH -----------------
@app.get("/api/me")
async def me(tgu: dict = Depends(tg_user), db: aiosqlite.Connection = Depends(get_db)):
    db.row_factory = aiosqlite.Row
    cur = await db.execute("SELECT * FROM users WHERE telegram_id=?", (tgu["id"],))
    row = await cur.fetchone()
    if not row:
        return {
            "registered": False,
            "id": tgu["id"],
            "first_name": tgu.get("first_name", ""),
            "last_name": tgu.get("last_name", ""),
            "username": tgu.get("username", "")
        }
    u = dict(row)
    is_adm = (u["telegram_id"] in OWNER_IDS and u["telegram_id"] != 0) or bool(
        await (await db.execute("SELECT 1 FROM admins WHERE telegram_id=?", (u["telegram_id"],))).fetchone()
    )
    is_registered = bool(u.get("role") and (u.get("phone") or u.get("region")))
    return {
        "registered": is_registered,
        "blocked": bool(u.get("is_blocked", 0)),
        "id": u["telegram_id"],
        "first_name": u.get("first_name", "") or tgu.get("first_name", ""),
        "last_name": u.get("last_name", "") or tgu.get("last_name", ""),
        "username": u.get("username", "") or tgu.get("username", ""),
        "phone": u.get("phone", "") or "",
        "region": u.get("region", "") or "",
        "district": u.get("district", "") or "",
        "school": u.get("school", "") or "",
        "subject": u.get("subject", "Informatika") or "Informatika",
        "category_grade": u.get("category_grade", "Mutaxassis") or "Mutaxassis",
        "role": u.get("role", "teacher") or "teacher",
        "registered_at": u.get("registered_at", ""),
        "premium": is_premium(u),
        "premium_until": u.get("premium_until", ""),
        "is_admin": is_adm,
        "is_owner": u["telegram_id"] in OWNER_IDS and u["telegram_id"] != 0,
    }


@app.post("/api/register")
async def register(body: RegisterIn, tgu: dict = Depends(tg_user), db: aiosqlite.Connection = Depends(get_db)):
    fn = (body.first_name or tgu.get("first_name", "")).strip()
    ln = (body.last_name or tgu.get("last_name", "")).strip()
    await db.execute(
        """INSERT INTO users(telegram_id, first_name, last_name, username, role, phone, region, district, school, subject, category_grade)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(telegram_id) DO UPDATE SET
               first_name=excluded.first_name,
               last_name=excluded.last_name,
               username=excluded.username,
               role=excluded.role,
               phone=excluded.phone,
               region=excluded.region,
               district=excluded.district,
               school=excluded.school,
               subject=excluded.subject,
               category_grade=excluded.category_grade""",
        (
            tgu["id"], fn, ln, tgu.get("username", ""),
            body.role, body.phone or "", body.region or "", body.district or "",
            body.school or "", body.subject or "Informatika", body.category_grade or "Mutaxassis"
        )
    )
    await db.commit()
    return {"ok": True}


@app.post("/api/profile/update")
async def update_profile(body: ProfileUpdateIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    uid = u["telegram_id"]
    fields = []
    vals = []
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None:
            fields.append(f"{k}=?")
            vals.append(v)
    if fields:
        vals.append(uid)
        await db.execute(f"UPDATE users SET {', '.join(fields)} WHERE telegram_id=?", vals)
        await db.commit()
    return {"ok": True}


# ----------------- DASHBOARD & STATS -----------------
@app.get("/api/dashboard")
async def dashboard(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    db.row_factory = aiosqlite.Row
    uid = u["telegram_id"]
    cur = await db.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(score),0) s, COALESCE(AVG(percent),0) p, COALESCE(MAX(percent),0) mx FROM results WHERE user_id=?",
        (uid,)
    )
    t = await cur.fetchone()

    cur = await db.execute(
        """SELECT attempt_id, title, score, percent, correct, wrong, skipped, created_at, grade
           FROM results WHERE user_id=? ORDER BY created_at DESC LIMIT 6""",
        (uid,)
    )
    recent = [dict(r) for r in await cur.fetchall()]

    cur = await db.execute(
        """SELECT date(created_at) d, COUNT(*) n FROM results
           WHERE user_id=? AND created_at >= date('now','-6 days') GROUP BY d""",
        (uid,)
    )
    act_map = {r["d"]: r["n"] for r in await cur.fetchall()}
    days = [(utc_now() - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]

    # Global platforma ko'rsatkichlari (Real bazadan)
    cur_u = await db.execute("SELECT COUNT(*) as c FROM users")
    total_users_count = (await cur_u.fetchone())["c"]

    cur_q = await db.execute("SELECT COUNT(*) as c FROM questions")
    total_questions_count = (await cur_q.fetchone())["c"]

    cur_tests = await db.execute("SELECT COUNT(*) as c FROM results")
    total_completed_tests = (await cur_tests.fetchone())["c"]

    cur_avg = await db.execute("SELECT COALESCE(ROUND(AVG(percent), 1), 0) as avg_p FROM results")
    platform_avg_percent = (await cur_avg.fetchone())["avg_p"]

    cur_g_act = await db.execute(
        """SELECT date(created_at) d, COUNT(*) n FROM results
           WHERE created_at >= date('now','-6 days') GROUP BY d"""
    )
    g_act_map = {r["d"]: r["n"] for r in await cur_g_act.fetchall()}

    return {
        "tests": t["n"],
        "score": round(t["s"], 1),
        "mastery": round(t["p"], 1),
        "best_score": round(t["mx"], 1),
        "recent": recent,
        "activity": [{"d": d[5:], "n": act_map.get(d, 0)} for d in days],
        "global_stats": {
            "total_users": total_users_count,
            "total_questions": total_questions_count,
            "total_tests": total_completed_tests,
            "avg_percent": platform_avg_percent,
            "global_activity": [{"d": d[5:], "n": g_act_map.get(d, 0)} for d in days]
        }
    }


@app.get("/api/leaderboard")
async def leaderboard(period: str = "all", role: str = "all", u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    since_map = {
        "day": "date('now')",
        "week": "date('now','-6 days')",
        "month": "date('now','-29 days')"
    }
    where_parts = []
    params = []
    if period in since_map:
        where_parts.append(f"date(r.created_at) >= {since_map[period]}")
    if role in ("teacher", "student"):
        where_parts.append("us.role = ?")
        params.append(role)

    where_sql = ("WHERE " + " AND ".join(where_parts)) if where_parts else ""

    sql = f"""
        SELECT us.telegram_id as id, us.first_name, us.last_name, us.username, us.role,
               COUNT(r.attempt_id) as tests_count,
               ROUND(AVG(r.percent), 1) as avg_percent,
               ROUND((AVG(r.percent) * 0.8) + (MIN(COUNT(r.attempt_id), 10) * 2.0), 1) as rating,
               COALESCE(SUM(r.time_spent), 0) as spent
        FROM results r
        JOIN users us ON us.telegram_id = r.user_id
        {where_sql}
        GROUP BY us.telegram_id
        HAVING tests_count >= 1
        ORDER BY rating DESC, avg_percent DESC, spent ASC
        LIMIT 100
    """
    cur = await db.execute(sql, params)
    rows = [dict(r) for r in await cur.fetchall()]

    my_rank_obj = None
    for i, r in enumerate(rows, 1):
        r["rank"] = i
        if r["id"] == u["telegram_id"]:
            my_rank_obj = r

    # Agar foydalanuvchi top 100 ga kirmagan bo'lsa, uning reytingini alohida aniqlash
    if not my_rank_obj:
        cur = await db.execute(f"""
            SELECT COUNT(r.attempt_id) as tests_count,
                   ROUND(AVG(r.percent), 1) as avg_percent,
                   ROUND((AVG(r.percent) * 0.8) + (MIN(COUNT(r.attempt_id), 10) * 2.0), 1) as rating
            FROM results r
            WHERE r.user_id=?
        """, (u["telegram_id"],))
        my_stat = await cur.fetchone()
        if my_stat and my_stat["tests_count"] > 0:
            my_rating = my_stat["rating"] or 0
            cur_rank = await db.execute(f"""
                SELECT COUNT(*) + 1 as my_rank FROM (
                    SELECT user_id, ROUND((AVG(percent) * 0.8) + (MIN(COUNT(attempt_id), 10) * 2.0), 1) as r_val
                    FROM results
                    GROUP BY user_id
                    HAVING r_val > ?
                )
            """, (my_rating,))
            rank_val = (await cur_rank.fetchone())[0]
            my_rank_obj = {
                "id": u["telegram_id"],
                "first_name": u["first_name"],
                "last_name": u["last_name"],
                "username": u["username"],
                "role": u["role"],
                "tests_count": my_stat["tests_count"],
                "avg_percent": my_stat["avg_percent"],
                "rating": my_rating,
                "rank": rank_val
            }

    return {
        "list": rows[:50],
        "my_rank": my_rank_obj
    }


@app.get("/api/results")
async def user_results(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute(
        """SELECT attempt_id, title, score, percent, correct, wrong, skipped, time_spent, grade, created_at
           FROM results WHERE user_id=? ORDER BY created_at DESC LIMIT 50""",
        (u["telegram_id"],)
    )
    return [dict(r) for r in await cur.fetchall()]


@app.get("/api/results/{attempt_id}")
async def result_detail(attempt_id: int, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM results WHERE attempt_id=?", (attempt_id,))
    res_row = await cur.fetchone()
    if not res_row:
        raise HTTPException(404, "Natija topilmadi")

    res_dict = dict(res_row)
    is_adm = (u["telegram_id"] in OWNER_IDS and u["telegram_id"] != 0) or bool(
        await (await db.execute("SELECT 1 FROM admins WHERE telegram_id=?", (u["telegram_id"],))).fetchone()
    )
    if res_dict["user_id"] != u["telegram_id"] and not is_adm:
        raise HTTPException(403, "Ruxsat etilmagan")

    res_dict["correct_count"] = res_dict["correct"]
    res_dict["wrong_count"] = res_dict["wrong"]
    res_dict["skipped_count"] = res_dict["skipped"]
    res_dict["total_questions"] = res_dict["correct"] + res_dict["wrong"] + res_dict["skipped"]
    res_dict["time_spent_seconds"] = res_dict["time_spent"]

    cur = await db.execute("""
        SELECT a.position, a.chosen, a.is_correct,
               q.text, q.option_a, q.option_b, q.option_c, q.option_d, q.answer, q.explanation, q.qtype, q.image_url,
               COALESCE(t.name, 'Informatika') as topic_name
        FROM answers a
        JOIN questions q ON q.id = a.question_id
        LEFT JOIN topics t ON t.id = q.topic_id
        WHERE a.attempt_id=?
        ORDER BY a.position ASC
    """, (attempt_id,))
    q_rows = [dict(r) for r in await cur.fetchall()]

    return {"result": res_dict, "answers": q_rows, "questions": q_rows}


@app.get("/api/topics")
async def topics_list(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("""
        SELECT t.id, t.name, t.category,
               COUNT(q.id) as total_questions,
               COALESCE(SUM(q.difficulty='easy'), 0) as easy,
               COALESCE(SUM(q.difficulty='medium'), 0) as medium,
               COALESCE(SUM(q.difficulty='hard'), 0) as hard
        FROM topics t
        LEFT JOIN questions q ON q.topic_id = t.id
        GROUP BY t.id
        ORDER BY t.id
    """)
    return [dict(r) for r in await cur.fetchall()]


@app.get("/api/plans")
async def plans_list(db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM plans WHERE is_active=1 ORDER BY audience, days")
    return [dict(r) for r in await cur.fetchall()]


# ----------------- TO'LOV TIZIMI (CLICK, PAYME, KARTA) -----------------
@app.post("/api/payments/create")
async def create_payment(body: CreatePaymentIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM plans WHERE id=? AND is_active=1", (body.plan_id,))
    plan = await cur.fetchone()
    if not plan:
        raise HTTPException(404, "Tarif topilmadi")

    amount = plan["price"]
    uid = u["telegram_id"]

    cur = await db.execute(
        "INSERT INTO payments(user_id, plan_id, amount, provider, status) VALUES(?,?,?,?, 'pending')",
        (uid, body.plan_id, amount, body.provider)
    )
    payment_id = cur.lastrowid
    await db.commit()

    pay_url = ""
    if body.provider == "click":
        service_id = CLICK_SERVICE_ID or "1000"
        merchant_id = CLICK_MERCHANT_ID or "1000"
        return_url = WEBAPP_URL or "https://t.me"
        pay_url = f"https://my.click.uz/services/pay?service_id={service_id}&merchant_id={merchant_id}&amount={amount}&transaction_param={payment_id}&return_url={return_url}"

    elif body.provider == "payme":
        m_id = PAYME_MERCHANT_ID or "payme_test"
        raw_params = f"m={m_id};ac.payment_id={payment_id};a={amount * 100}"
        b64 = base64.b64encode(raw_params.encode()).decode()
        pay_url = f"https://checkout.paycom.uz/{b64}"

    return {
        "ok": True,
        "payment_id": payment_id,
        "provider": body.provider,
        "amount": amount,
        "pay_url": pay_url,
        "plan_name": plan["name"],
        "plan_days": plan["days"],
        "card_number": CARD_NUMBER,
        "card_holder": CARD_HOLDER,
    }


@app.post("/api/payments/{payment_id}/submit")
async def submit_receipt(payment_id: int, body: SubmitReceiptIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM payments WHERE id=?", (payment_id,))
    pay = await cur.fetchone()
    if not pay or pay["user_id"] != u["telegram_id"]:
        raise HTTPException(404, "To'lov topilmadi")

    if pay["status"] == "paid":
        return {"ok": True, "message": "To'lov allaqachon tasdiqlangan!"}

    await db.execute("UPDATE payments SET status='submitted', comment=? WHERE id=?", (body.comment.strip(), payment_id))
    await db.commit()

    cur2 = await db.execute("SELECT name FROM plans WHERE id=?", (pay["plan_id"],))
    p_row = await cur2.fetchone()
    p_name = p_row[0] if p_row else "Tarif"

    msg = (
        f"💳 <b>Yangi to'lov cheki yuborildi!</b>\n\n"
        f"👤 <b>Foydalanuvchi:</b> {u['first_name']} {u['last_name']} (@{u['username'] or 'yoq'})\n"
        f"🆔 <b>Telegram ID:</b> <code>{u['telegram_id']}</code>\n"
        f"📦 <b>Tarif:</b> {p_name} ({pay['amount']:,} so'm)\n"
        f"📝 <b>Izoh / Chek:</b> {body.comment or 'Chek ma''lumoti'}\n"
        f"🆔 <b>To'lov ID:</b> #{payment_id}\n\n"
        f"Admin panel orqali tasdiqlashingiz mumkin."
    )
    for o_id in OWNER_IDS:
        await send_tg_safe(o_id, msg)

    return {"ok": True, "status": "submitted"}


@app.post("/api/payments/click/webhook")
async def click_webhook(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    form = dict(await request.form())
    params = {**dict(request.query_params), **form}

    click_trans_id = params.get("click_trans_id")
    service_id = params.get("service_id")
    merchant_trans_id = params.get("merchant_trans_id", "")
    merchant_prepare_id = params.get("merchant_prepare_id", "")
    amount = params.get("amount", "")
    action = params.get("action")
    sign_time = params.get("sign_time", "")
    sign_string = params.get("sign_string", "")

    if CLICK_SECRET_KEY:
        raw = f"{click_trans_id}{service_id}{CLICK_SECRET_KEY}{merchant_trans_id}{merchant_prepare_id if str(action) == '1' else ''}{amount}{action}{sign_time}"
        expected_sign = hashlib.md5(raw.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(expected_sign, str(sign_string)):
            return {"error": -1, "error_note": "SIGN CHECK FAILED!"}

    try:
        payment_id = int(merchant_trans_id)
        act_int = int(action)
    except Exception:
        return {"error": -4, "error_note": "Noto'g'ri parametrlar"}

    cur = await db.execute("SELECT * FROM payments WHERE id=?", (payment_id,))
    pay = await cur.fetchone()
    if not pay:
        return {"error": -5, "error_note": "Buyurtma topilmadi"}

    if float(amount or 0) != float(pay["amount"]):
        return {"error": -2, "error_note": "Summa mos kelmadi"}

    cur2 = await db.execute("SELECT * FROM plans WHERE id=?", (pay["plan_id"],))
    plan = await cur2.fetchone()

    if act_int == 0:
        return {
            "click_trans_id": click_trans_id,
            "merchant_trans_id": merchant_trans_id,
            "merchant_prepare_id": payment_id,
            "error": 0,
            "error_note": "Success"
        }

    if act_int == 1:
        if pay["status"] != "paid":
            await db.execute("UPDATE payments SET status='paid', provider_txn_id=? WHERE id=?", (str(click_trans_id), payment_id))
            await db.commit()
            if plan:
                await activate_premium_for_user(pay["user_id"], plan["days"], db)

        return {
            "click_trans_id": click_trans_id,
            "merchant_trans_id": merchant_trans_id,
            "merchant_confirm_id": payment_id,
            "error": 0,
            "error_note": "Success"
        }

    return {"error": -3, "error_note": "Noto'g'ri amal"}


# ----------------- PAYME JSON-RPC 2.0 WEBHOOK -----------------
@app.post("/api/payments/payme/webhook")
async def payme_webhook(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    auth_header = request.headers.get("Authorization", "")
    if PAYME_SECRET_KEY:
        expected_auth = "Basic " + base64.b64encode(f"Paycom:{PAYME_SECRET_KEY}".encode()).decode()
        if not hmac.compare_digest(auth_header, expected_auth):
            return JSONResponse({"error": {"code": -32504, "message": "Avtorizatsiya xatosi"}}, status_code=200)

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": {"code": -32700, "message": "JSON Parse error"}}, status_code=200)

    method = body.get("method")
    params = body.get("params", {})
    req_id = body.get("id")

    account = params.get("account", {})
    payment_id = account.get("payment_id")

    if method == "CheckPerformTransaction":
        if not payment_id:
            return JSONResponse({"id": req_id, "error": {"code": -31050, "message": {"uz": "payment_id topilmadi"}}}, status_code=200)
        cur = await db.execute("SELECT * FROM payments WHERE id=?", (payment_id,))
        pay = await cur.fetchone()
        if not pay:
            return JSONResponse({"id": req_id, "error": {"code": -31050, "message": {"uz": "Buyurtma topilmadi"}}}, status_code=200)
        if int(params.get("amount", 0)) != int(pay["amount"] * 100):
            return JSONResponse({"id": req_id, "error": {"code": -31001, "message": {"uz": "Summa mos emas"}}}, status_code=200)
        return {"id": req_id, "result": {"allow": True}}

    elif method == "CreateTransaction":
        if not payment_id:
            return JSONResponse({"id": req_id, "error": {"code": -31050, "message": {"uz": "payment_id topilmadi"}}}, status_code=200)
        cur = await db.execute("SELECT * FROM payments WHERE id=?", (payment_id,))
        pay = await cur.fetchone()
        if not pay:
            return JSONResponse({"id": req_id, "error": {"code": -31050, "message": {"uz": "Buyurtma topilmadi"}}}, status_code=200)
        txn_id = params.get("id")
        await db.execute("UPDATE payments SET provider_txn_id=? WHERE id=?", (txn_id, payment_id))
        await db.commit()
        return {
            "id": req_id,
            "result": {
                "create_time": int(time.time() * 1000),
                "transaction": str(payment_id),
                "state": 1
            }
        }

    elif method == "PerformTransaction":
        txn_id = params.get("id")
        cur = await db.execute("SELECT * FROM payments WHERE provider_txn_id=?", (txn_id,))
        pay = await cur.fetchone()
        if not pay:
            return JSONResponse({"id": req_id, "error": {"code": -31003, "message": {"uz": "Tranzaksiya topilmadi"}}}, status_code=200)

        if pay["status"] != "paid":
            await db.execute("UPDATE payments SET status='paid' WHERE id=?", (pay["id"],))
            await db.commit()
            cur2 = await db.execute("SELECT * FROM plans WHERE id=?", (pay["plan_id"],))
            plan = await cur2.fetchone()
            if plan:
                await activate_premium_for_user(pay["user_id"], plan["days"], db)

        return {
            "id": req_id,
            "result": {
                "transaction": str(pay["id"]),
                "perform_time": int(time.time() * 1000),
                "state": 2
            }
        }

    elif method == "CheckTransaction":
        txn_id = params.get("id")
        cur = await db.execute("SELECT * FROM payments WHERE provider_txn_id=?", (txn_id,))
        pay = await cur.fetchone()
        if not pay:
            return JSONResponse({"id": req_id, "error": {"code": -31003, "message": {"uz": "Tranzaksiya topilmadi"}}}, status_code=200)
        state = 2 if pay["status"] == "paid" else (1 if pay["status"] == "pending" else -1)
        return {
            "id": req_id,
            "result": {
                "create_time": int(time.time() * 1000),
                "perform_time": int(time.time() * 1000) if state == 2 else 0,
                "cancel_time": 0,
                "transaction": str(pay["id"]),
                "state": state,
                "reason": None
            }
        }

    elif method == "CancelTransaction":
        txn_id = params.get("id")
        cur = await db.execute("SELECT * FROM payments WHERE provider_txn_id=?", (txn_id,))
        pay = await cur.fetchone()
        if not pay:
            return JSONResponse({"id": req_id, "error": {"code": -31003, "message": {"uz": "Tranzaksiya topilmadi"}}}, status_code=200)
        await db.execute("UPDATE payments SET status='rejected' WHERE id=?", (pay["id"],))
        await db.commit()
        return {
            "id": req_id,
            "result": {
                "transaction": str(pay["id"]),
                "cancel_time": int(time.time() * 1000),
                "state": -1
            }
        }

    return JSONResponse({"id": req_id, "error": {"code": -32601, "message": "Method not found"}}, status_code=200)


@app.get("/api/admin/payments")
async def admin_payments_list(adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("""
        SELECT p.*, u.first_name, u.last_name, u.username, pl.name as plan_name, pl.days as plan_days
        FROM payments p
        JOIN users u ON u.telegram_id = p.user_id
        LEFT JOIN plans pl ON pl.id = p.plan_id
        ORDER BY p.id DESC LIMIT 50
    """)
    return [dict(r) for r in await cur.fetchall()]


@app.post("/api/admin/payments/{payment_id}/approve")
async def admin_approve_payment(payment_id: int, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM payments WHERE id=?", (payment_id,))
    pay = await cur.fetchone()
    if not pay:
        raise HTTPException(404, "To'lov topilmadi")

    cur2 = await db.execute("SELECT * FROM plans WHERE id=?", (pay["plan_id"],))
    plan = await cur2.fetchone()
    days = plan["days"] if plan else 30

    await db.execute("UPDATE payments SET status='paid' WHERE id=?", (payment_id,))
    await db.commit()

    until = await activate_premium_for_user(pay["user_id"], days, db)
    return {"ok": True, "premium_until": until}


@app.post("/api/admin/payments/{payment_id}/reject")
async def admin_reject_payment(payment_id: int, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    await db.execute("UPDATE payments SET status='rejected' WHERE id=?", (payment_id,))
    await db.commit()
    return {"ok": True}


# ----------------- MAJBURIY KANALLAR -----------------
@app.get("/api/channels/check")
async def check_channels(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM channels")
    channels = [dict(r) for r in await cur.fetchall()]
    if not channels or not tg_bot:
        return {"required": False, "subscribed": True, "channels": []}

    unsubscribed = []
    for ch in channels:
        chat_id = ch["chat_id"]
        try:
            member = await tg_bot.get_chat_member(chat_id=chat_id, user_id=u["telegram_id"])
            if member.status in ("left", "kicked"):
                unsubscribed.append(ch)
        except Exception as e:
            log.warning(f"Kanal obunasini tekshirishda xatolik ({chat_id}): {e}")
            continue

    return {
        "required": len(channels) > 0,
        "subscribed": len(unsubscribed) == 0,
        "channels": unsubscribed if unsubscribed else channels
    }


# ----------------- TEST ENGINE -----------------
@app.get("/api/tests/active")
async def get_active_test(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute(
        "SELECT id, title, kind, deadline_at, started_at FROM attempts WHERE user_id=? AND status='active' ORDER BY id DESC LIMIT 1",
        (u["telegram_id"],)
    )
    row = await cur.fetchone()
    if not row:
        return {"attempt_id": None}
    d = dict(row)
    now_str = utc_now_str()
    if d["deadline_at"] and d["deadline_at"] < now_str:
        await finish_attempt_internal(d["id"], u["telegram_id"], db)
        return {"attempt_id": None}
    return {"attempt_id": d["id"], "title": d["title"], "kind": d["kind"], "deadline_at": d["deadline_at"]}


@app.post("/api/tests/start")
async def start_test(body: StartTestIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    uid = u["telegram_id"]
    cur = await db.execute(
        "SELECT id, deadline_at FROM attempts WHERE user_id=? AND status='active' ORDER BY id DESC LIMIT 1",
        (uid,)
    )
    active = await cur.fetchone()
    if active:
        now_str = utc_now_str()
        if active["deadline_at"] and active["deadline_at"] > now_str:
            return {"attempt_id": active["id"], "resumed": True}
        else:
            await finish_attempt_internal(active["id"], uid, db)

    test_kind = body.type or body.kind or "attestation"
    q_count = max(5, min(50, body.count or 15))

    selected_qids: list[int] = []
    title = "Informatika Attestatsiyasi"
    duration_min = 120

    if test_kind == "attestation":
        cur = await db.execute("SELECT value FROM settings WHERE key='attestation_duration_min'")
        s_dur = await cur.fetchone()
        duration_min = int(s_dur[0]) if s_dur else 120

        cur = await db.execute("SELECT id FROM questions WHERE category='mutaxassislik' ORDER BY RANDOM() LIMIT 35")
        q_spec = [r[0] for r in await cur.fetchall()]

        cur = await db.execute("SELECT id FROM questions WHERE category='kasb_standarti' ORDER BY RANDOM() LIMIT 5")
        q_std = [r[0] for r in await cur.fetchall()]

        cur = await db.execute("SELECT id FROM questions WHERE category='pedagogik_mahorat' ORDER BY RANDOM() LIMIT 10")
        q_ped = [r[0] for r in await cur.fetchall()]

        selected_qids = q_spec + q_std + q_ped

        if len(selected_qids) < 50:
            placeholders = ",".join("?" for _ in (selected_qids or [0]))
            cur = await db.execute(
                f"SELECT id FROM questions WHERE id NOT IN ({placeholders}) ORDER BY RANDOM() LIMIT ?",
                (*(selected_qids or [0]), 50 - len(selected_qids))
            )
            selected_qids.extend([r[0] for r in await cur.fetchall()])

    elif test_kind == "topic":
        duration_min = q_count
        top_id = body.topic_id
        if top_id:
            cur = await db.execute("SELECT name FROM topics WHERE id=?", (top_id,))
            top_row = await cur.fetchone()
            top_name = top_row[0] if top_row else "Mavzuli test"
            title = f"{top_name} ({q_count} savol)"

            diff_clause = ""
            params = [top_id]
            if body.difficulty in ("easy", "medium", "hard"):
                diff_clause = "AND difficulty=?"
                params.append(body.difficulty)
            params.append(q_count)

            cur = await db.execute(
                f"SELECT id FROM questions WHERE topic_id=? {diff_clause} ORDER BY RANDOM() LIMIT ?",
                params
            )
            selected_qids = [r[0] for r in await cur.fetchall()]

    if not selected_qids:
        cur = await db.execute("SELECT id FROM questions ORDER BY RANDOM() LIMIT ?", (q_count,))
        selected_qids = [r[0] for r in await cur.fetchall()]

    if not selected_qids:
        raise HTTPException(400, "Bazada test savollari topilmadi. Admin bilan bog'laning.")

    now = utc_now()
    deadline = now + timedelta(minutes=duration_min)
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    dead_str = deadline.strftime("%Y-%m-%d %H:%M:%S")

    cur = await db.execute(
        """INSERT INTO attempts(user_id, kind, title, started_at, deadline_at, status)
           VALUES(?,?,?,?,?, 'active')""",
        (uid, test_kind, title, now_str, dead_str)
    )
    attempt_id = cur.lastrowid

    answer_rows = [(attempt_id, qid, pos) for pos, qid in enumerate(selected_qids, 1)]
    await db.executemany("INSERT INTO answers(attempt_id, question_id, position) VALUES(?,?,?)", answer_rows)
    await db.commit()

    return {"attempt_id": attempt_id, "total": len(selected_qids), "duration_min": duration_min}


@app.get("/api/tests/{attempt_id}/state")
async def get_test_state(attempt_id: int, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,))
    att = await cur.fetchone()
    if not att or att["user_id"] != u["telegram_id"]:
        raise HTTPException(404, "Test topilmadi")

    now = utc_now()
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    if att["status"] == "active" and att["deadline_at"] and att["deadline_at"] < now_str:
        await finish_attempt_internal(attempt_id, u["telegram_id"], db)
        raise HTTPException(400, "Imtihon vaqti tugagan")

    rem_sec = 0
    if att["deadline_at"]:
        dl = parse_dt(att["deadline_at"])
        if dl:
            rem_sec = max(0, int((dl - now).total_seconds()))

    cur = await db.execute("""
        SELECT a.position, a.chosen, a.flagged,
               q.id as question_id, q.text, q.option_a, q.option_b, q.option_c, q.option_d,
               q.qtype, q.category, q.difficulty, q.image_url, COALESCE(t.name, 'Informatika') as topic_name
        FROM answers a
        JOIN questions q ON q.id = a.question_id
        LEFT JOIN topics t ON t.id = q.topic_id
        WHERE a.attempt_id=?
        ORDER BY a.position ASC
    """, (attempt_id,))
    q_rows = [dict(r) for r in await cur.fetchall()]

    user_has_premium = is_premium(u)
    safe_questions = []
    for item in q_rows:
        if not user_has_premium and item["position"] >= 3:
            safe_questions.append({
                "position": item["position"],
                "chosen": item["chosen"],
                "flagged": item["flagged"],
                "question_id": item["question_id"],
                "text": "⭐ Ushbu savolni ko'rish va javob berish uchun Premium obunani faollashtiring.",
                "option_a": "Premium tarifiga o'tish",
                "option_b": "Premium tarifiga o'tish",
                "option_c": None,
                "option_d": None,
                "qtype": item["qtype"],
                "category": item["category"],
                "difficulty": item["difficulty"],
                "topic_name": item["topic_name"],
                "image_url": "",
                "locked": True
            })
        else:
            item["locked"] = False
            safe_questions.append(item)

    return {
        "attempt_id": attempt_id,
        "title": att["title"],
        "kind": att["kind"],
        "status": att["status"],
        "remaining_seconds": rem_sec,
        "deadline_at": att["deadline_at"],
        "questions": safe_questions,
        "premium": user_has_premium
    }


@app.post("/api/tests/{attempt_id}/answer")
async def save_answer(attempt_id: int, body: AnswerIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,))
    att = await cur.fetchone()
    if not att or att["user_id"] != u["telegram_id"]:
        raise HTTPException(404, "Test topilmadi")

    if att["status"] != "active":
        raise HTTPException(400, "Test yakunlangan")

    now_str = utc_now_str()
    if att["deadline_at"] and att["deadline_at"] < now_str:
        await finish_attempt_internal(attempt_id, u["telegram_id"], db)
        raise HTTPException(400, "Vaqt tugagan")

    if body.position >= 3 and not is_premium(u):
        raise HTTPException(403, detail="premium_required")

    if body.chosen is not None and body.flagged is not None:
        await db.execute(
            "UPDATE answers SET chosen=?, flagged=? WHERE attempt_id=? AND position=?",
            (body.chosen, body.flagged, attempt_id, body.position)
        )
    elif body.chosen is not None:
        await db.execute(
            "UPDATE answers SET chosen=? WHERE attempt_id=? AND position=?",
            (body.chosen, attempt_id, body.position)
        )
    elif body.flagged is not None:
        await db.execute(
            "UPDATE answers SET flagged=? WHERE attempt_id=? AND position=?",
            (body.flagged, attempt_id, body.position)
        )

    await db.commit()
    return {"ok": True}


async def finish_attempt_internal(attempt_id: int, user_id: int, db: aiosqlite.Connection) -> dict:
    db.row_factory = aiosqlite.Row
    cur = await db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,))
    att = await cur.fetchone()
    if not att:
        return {}

    now_str = utc_now_str()
    await db.execute("UPDATE attempts SET status='finished', finished_at=? WHERE id=?", (now_str, attempt_id))

    cur = await db.execute("""
        SELECT a.question_id, a.chosen, q.answer
        FROM answers a
        JOIN questions q ON q.id = a.question_id
        WHERE a.attempt_id=?
    """, (attempt_id,))
    answers = await cur.fetchall()

    correct = 0
    wrong = 0
    skipped = 0
    update_tuples = []

    for r in answers:
        chosen = r["chosen"]
        real_ans = r["answer"]
        if not chosen:
            skipped += 1
            update_tuples.append((0, attempt_id, r["question_id"]))
        elif chosen.strip().upper() == real_ans.strip().upper():
            correct += 1
            update_tuples.append((1, attempt_id, r["question_id"]))
        else:
            wrong += 1
            update_tuples.append((0, attempt_id, r["question_id"]))

    if update_tuples:
        await db.executemany("UPDATE answers SET is_correct=? WHERE attempt_id=? AND question_id=?", update_tuples)

    total = len(answers) or 1
    percent = round((correct / total) * 100, 1)
    score = round(correct * (100.0 / total), 1)
    grade = calculate_grade(percent)

    time_spent = 0
    try:
        t_start = parse_dt(att["started_at"])
        t_end = parse_dt(now_str)
        if t_start and t_end:
            time_spent = max(1, int((t_end - t_start).total_seconds()))
    except Exception:
        time_spent = 0

    await db.execute(
        """INSERT OR REPLACE INTO results(attempt_id, user_id, correct, wrong, skipped, score, percent, time_spent, title, grade, created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (attempt_id, user_id, correct, wrong, skipped, score, percent, time_spent, att["title"], grade, now_str)
    )
    await db.commit()

    # Botga qisqa natija xabarnomasini yuborish
    await send_tg_safe(
        user_id,
        f"📊 <b>Imtihon yakunlandi!</b>\n\n"
        f"📘 <b>Test:</b> {att['title']}\n"
        f"✅ <b>To'g'ri:</b> {correct} ta | ❌ <b>Xato:</b> {wrong} ta\n"
        f"📈 <b>Natija:</b> <b>{percent}%</b> ({score} ball)\n"
        f"🎖 <b>Toifa:</b> {grade}"
    )

    return {
        "attempt_id": attempt_id,
        "correct": correct,
        "wrong": wrong,
        "skipped": skipped,
        "score": score,
        "percent": percent,
        "grade": grade,
        "time_spent": time_spent
    }


@app.post("/api/tests/{attempt_id}/finish")
async def finish_test(attempt_id: int, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,))
    att = await cur.fetchone()
    if not att or att["user_id"] != u["telegram_id"]:
        raise HTTPException(404, "Test topilmadi")

    return await finish_attempt_internal(attempt_id, u["telegram_id"], db)


@app.post("/api/tests/retake-mistakes")
async def retake_mistakes(body: RetakeMistakesIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    if not is_premium(u):
        raise HTTPException(403, detail="premium_required")

    target_id = body.attempt_id or body.from_attempt_id
    if not target_id:
        raise HTTPException(400, "Test ID ko'rsatilmagan")

    uid = u["telegram_id"]
    cur = await db.execute(
        """SELECT a.question_id FROM answers a
           JOIN attempts att ON att.id = a.attempt_id
           WHERE a.attempt_id=? AND att.user_id=? AND (a.is_correct=0 OR a.chosen IS NULL)""",
        (target_id, uid)
    )
    mistake_qids = [r[0] for r in await cur.fetchall()]
    if not mistake_qids:
        raise HTTPException(400, "Ushbu testda xatolar mavjud emas! Barcha savollarga to'g'ri javob bergansiz.")

    now = utc_now()
    deadline = now + timedelta(minutes=max(15, len(mistake_qids) * 2))
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    dead_str = deadline.strftime("%Y-%m-%d %H:%M:%S")

    cur = await db.execute(
        """INSERT INTO attempts(user_id, kind, title, started_at, deadline_at, status)
           VALUES(?,?,?,?,?, 'active')""",
        (uid, "mistakes", "Xatolar ustida ishlash", now_str, dead_str)
    )
    new_attempt_id = cur.lastrowid

    answer_rows = [(new_attempt_id, qid, pos) for pos, qid in enumerate(mistake_qids, 1)]
    await db.executemany("INSERT INTO answers(attempt_id, question_id, position) VALUES(?,?,?)", answer_rows)
    await db.commit()

    return {"attempt_id": new_attempt_id, "total": len(mistake_qids)}


# ----------------- TEACHER & STUDENT GURUHLAR -----------------
@app.get("/api/teacher/groups")
async def teacher_groups(u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    if u["role"] != "teacher" and (u["telegram_id"] not in OWNER_IDS):
        raise HTTPException(403, "Faqat o'qituvchilar uchun")

    cur = await db.execute("""
        SELECT g.id, g.name, g.invite_code, g.created_at, COUNT(gm.user_id) as members_count
        FROM groups g
        LEFT JOIN group_members gm ON gm.group_id = g.id
        WHERE g.teacher_id=?
        GROUP BY g.id
        ORDER BY g.created_at DESC
    """, (u["telegram_id"],))
    return [dict(r) for r in await cur.fetchall()]


@app.post("/api/teacher/groups/create")
async def create_group(body: CreateGroupIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    if u["role"] != "teacher" and (u["telegram_id"] not in OWNER_IDS):
        raise HTTPException(403, "Faqat o'qituvchilar guruh yarata oladi")

    code = "INF" + hashlib.md5(f"{u['telegram_id']}-{time.time()}".encode()).hexdigest()[:4].upper()
    cur = await db.execute(
        "INSERT INTO groups(teacher_id, name, invite_code) VALUES(?,?,?)",
        (u["telegram_id"], body.name.strip(), code)
    )
    await db.commit()
    return {"id": cur.lastrowid, "name": body.name, "invite_code": code}


@app.get("/api/teacher/groups/{group_id}")
async def group_details(group_id: int, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM groups WHERE id=?", (group_id,))
    grp = await cur.fetchone()
    if not grp:
        raise HTTPException(404, "Guruh topilmadi")

    if grp["teacher_id"] != u["telegram_id"] and (u["telegram_id"] not in OWNER_IDS):
        raise HTTPException(403, "Ruxsat yo'q")

    cur = await db.execute("""
        SELECT us.telegram_id, us.first_name, us.last_name, us.username,
               COUNT(r.attempt_id) as tests_count,
               COALESCE(AVG(r.percent), 0) as avg_percent
        FROM group_members gm
        JOIN users us ON us.telegram_id = gm.user_id
        LEFT JOIN results r ON r.user_id = us.telegram_id
        WHERE gm.group_id=?
        GROUP BY us.telegram_id
        ORDER BY avg_percent DESC
    """, (group_id,))
    members = [dict(r) for r in await cur.fetchall()]
    for m in members:
        m["avg_percent"] = round(m["avg_percent"], 1)

    group_avg = round(sum(m["avg_percent"] for m in members) / len(members), 1) if members else 0

    bot_un = bot_info.username if bot_info else ""
    share_url = f"https://t.me/{bot_un}?start=join_{grp['invite_code']}" if bot_un else ""

    return {
        "group": {**dict(grp), "share_url": share_url},
        "members": members,
        "stats": {"total_students": len(members), "avg_mastery": group_avg}
    }


@app.post("/api/student/join-group")
async def join_group(body: JoinGroupIn, u: dict = Depends(current_user), db: aiosqlite.Connection = Depends(get_db)):
    code = body.invite_code.strip().upper()
    cur = await db.execute("SELECT * FROM groups WHERE invite_code=?", (code,))
    grp = await cur.fetchone()
    if not grp:
        raise HTTPException(404, "Taklif kodi noto'g'ri")

    await db.execute(
        "INSERT OR IGNORE INTO group_members(group_id, user_id) VALUES(?,?)",
        (grp["id"], u["telegram_id"])
    )
    await db.commit()
    return {"ok": True, "group_name": grp["name"]}


# ----------------- ADMIN PANEL -----------------
@app.get("/api/admin/stats")
async def admin_stats(adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT COUNT(*) FROM users")
    total_u = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM users WHERE role='teacher'")
    teachers = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM users WHERE date(registered_at)=date('now')")
    reg_today = (await cur.fetchone())[0]

    now_str = utc_now_str()
    cur = await db.execute("SELECT COUNT(*) FROM users WHERE premium_until > ?", (now_str,))
    premium_u = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM results")
    total_tests = (await cur.fetchone())[0]

    cur = await db.execute("SELECT COUNT(*) FROM questions")
    total_q = (await cur.fetchone())[0]

    return {
        "total_users": total_u,
        "teachers_count": teachers,
        "students_count": total_u - teachers,
        "registered_today": reg_today,
        "premium_users": premium_u,
        "total_tests": total_tests,
        "total_questions": total_q,
    }


@app.get("/api/admin/users")
async def admin_users(q: str = "", adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    where = ""
    params = []
    if q.strip():
        where = "WHERE (first_name LIKE ? OR last_name LIKE ? OR username LIKE ? OR CAST(telegram_id AS TEXT) LIKE ?)"
        term = f"%{q.strip()}%"
        params = [term, term, term, term]

    cur = await db.execute(f"SELECT * FROM users {where} ORDER BY registered_at DESC LIMIT 50", params)
    rows = [dict(r) for r in await cur.fetchall()]
    for r in rows:
        r["is_premium"] = 1 if is_premium(r) else 0
    return rows


@app.post("/api/admin/users/{user_id}/premium")
async def admin_set_premium(user_id: int, body: UserPremiumIn, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    if body.days > 0:
        until = await activate_premium_for_user(user_id, body.days, db)
    else:
        until = None
        await db.execute("UPDATE users SET premium_until=NULL WHERE telegram_id=?", (user_id,))
        await db.commit()
    return {"ok": True, "premium_until": until}


@app.post("/api/admin/users/{user_id}/block")
async def admin_block_user(user_id: int, body: UserBlockIn, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    if user_id in OWNER_IDS and user_id != 0:
        raise HTTPException(400, "Bot egasini bloklab bo'lmaydi")
    await db.execute("UPDATE users SET is_blocked=? WHERE telegram_id=?", (body.is_blocked, user_id))
    await db.commit()
    return {"ok": True}


@app.get("/api/admin/questions")
async def admin_questions(adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("""
        SELECT q.*, t.name as topic_name
        FROM questions q
        JOIN topics t ON t.id = q.topic_id
        ORDER BY q.id DESC LIMIT 100
    """)
    return [dict(r) for r in await cur.fetchall()]


@app.post("/api/admin/questions")
async def admin_add_question(body: AddQuestionIn, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    top_id = body.topic_id
    if not top_id:
        cur = await db.execute("SELECT id FROM topics WHERE category=? LIMIT 1", (body.category,))
        row = await cur.fetchone()
        top_id = row[0] if row else 1

    thash = make_hash(body.text)
    try:
        cur = await db.execute(
            """INSERT INTO questions(topic_id, qtype, text, option_a, option_b, option_c, option_d, answer, explanation, difficulty, category, text_hash, image_url)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (top_id, body.qtype, body.text.strip(), body.option_a, body.option_b, body.option_c, body.option_d, body.answer.strip().upper(), body.explanation, body.difficulty, body.category, thash, (body.image_url or "").strip())
        )
        await db.commit()
        return {"ok": True, "id": cur.lastrowid}
    except Exception as e:
        raise HTTPException(400, f"Savol qo'shilmadi (ehtimol takroriy savol): {e}")


@app.delete("/api/admin/questions/{question_id}")
async def admin_delete_question(question_id: int, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    await db.execute("DELETE FROM questions WHERE id=?", (question_id,))
    await db.commit()
    return {"ok": True}


def parse_excel_sync(content: bytes) -> list:
    wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    sheet = wb.active
    return list(sheet.iter_rows(values_only=True))


@app.post("/api/admin/questions/import-excel")
async def admin_import_excel(file: UploadFile = File(...), adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    if not file.filename.endswith(".xlsx"):
        raise HTTPException(400, "Faqat .xlsx formatidagi Excel fayllar qabul qilinadi")

    content = await file.read()
    try:
        rows = await run_in_threadpool(parse_excel_sync, content)
    except Exception as e:
        raise HTTPException(400, f"Excel faylni o'qishda xatolik: {e}")

    if not rows or len(rows) < 2:
        raise HTTPException(400, "Excel fayl bo'sh yoki ma'lumotlar kam")

    headers = [str(c).strip().lower() if c else "" for c in rows[0]]

    # O'zbek va Ingliz tili sarlavhalari bilan to'liq moslashtirish
    header_aliases = {
        "question": ["question", "savol", "savollar", "matn", "text"],
        "option_a": ["option_a", "variant a", "a varianti", "variant_a", "opt_a", "a"],
        "option_b": ["option_b", "variant b", "b varianti", "variant_b", "opt_b", "b"],
        "option_c": ["option_c", "variant c", "c varianti", "variant_c", "opt_c", "c"],
        "option_d": ["option_d", "variant d", "d varianti", "variant_d", "opt_d", "d"],
        "answer": ["answer", "javob", "to'g'ri javob", "togri javob", "to'g'ri", "ans"],
        "explanation": ["explanation", "izoh", "tushuntirish", "tahlil"],
        "difficulty": ["difficulty", "qiyinlik", "daraja", "murakkablik"],
        "section": ["section", "mavzu", "bo'lim", "fan", "subject", "topic"],
        "image_url": ["image_url", "image", "rasm", "rasm_url", "photo", "img", "rasmlar"]
    }

    col_idx = {}
    for standard_col, aliases in header_aliases.items():
        for idx, h in enumerate(headers):
            if any(alias in h for alias in aliases):
                col_idx[standard_col] = idx
                break

    cur = await db.execute("SELECT id, name FROM topics")
    topic_map = {r[1].lower(): r[0] for r in await cur.fetchall()}

    added = 0
    duplicates = 0
    errors = []

    for r_num, row in enumerate(rows[1:], start=2):
        try:
            q_idx = col_idx.get("question", 2)
            if q_idx >= len(row):
                continue
            q_text = str(row[q_idx] or "").strip()
            if not q_text:
                continue

            sec = str(row[col_idx.get("section", 1)] or "").strip() if "section" in col_idx and col_idx["section"] < len(row) else ""
            oa = str(row[col_idx.get("option_a", 3)] or "").strip() if "option_a" in col_idx and col_idx["option_a"] < len(row) else ""
            ob = str(row[col_idx.get("option_b", 4)] or "").strip() if "option_b" in col_idx and col_idx["option_b"] < len(row) else ""
            oc = str(row[col_idx.get("option_c", 5)] or "").strip() if "option_c" in col_idx and col_idx["option_c"] < len(row) else ""
            od = str(row[col_idx.get("option_d", 6)] or "").strip() if "option_d" in col_idx and col_idx["option_d"] < len(row) else ""
            ans = str(row[col_idx.get("answer", 7)] or "").strip().upper() if "answer" in col_idx and col_idx["answer"] < len(row) else ""
            exp = str(row[col_idx.get("explanation", 8)] or "").strip() if "explanation" in col_idx and col_idx["explanation"] < len(row) else ""
            diff = str(row[col_idx.get("difficulty", 9)] or "medium").strip().lower() if "difficulty" in col_idx and col_idx["difficulty"] < len(row) else "medium"
            img_url = str(row[col_idx["image_url"]] or "").strip() if "image_url" in col_idx and col_idx["image_url"] < len(row) else ""

            if ans not in ("A", "B", "C", "D"):
                errors.append(f"{r_num}-qator: Noto'g'ri javob varianti '{ans}'")
                continue

            if diff in ("oson", "easy"):
                diff = "easy"
            elif diff in ("qiyin", "murakkab", "hard"):
                diff = "hard"
            else:
                diff = "medium"

            cat = "mutaxassislik"
            sec_lower = sec.lower()
            if "standart" in sec_lower or "kasb" in sec_lower:
                cat = "kasb_standarti"
            elif "pedagog" in sec_lower or "metod" in sec_lower:
                cat = "pedagogik_mahorat"

            top_id = topic_map.get(sec_lower)
            if not top_id:
                await db.execute(
                    "INSERT OR IGNORE INTO topics(subject_id, name, category) VALUES(1, ?, ?)",
                    (sec or "Umumiy informatika", cat)
                )
                cur2 = await db.execute("SELECT id FROM topics WHERE name=?", (sec or "Umumiy informatika",))
                top_id = (await cur2.fetchone())[0]
                topic_map[(sec or "Umumiy informatika").lower()] = top_id

            try:
                await db.execute(
                    """INSERT INTO questions(topic_id, qtype, text, option_a, option_b, option_c, option_d, answer, explanation, difficulty, category, text_hash, image_url)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (top_id, "Y1", q_text, oa, ob, oc, od, ans, exp, diff, cat, make_hash(q_text), img_url)
                )
                added += 1
            except aiosqlite.IntegrityError:
                duplicates += 1
        except Exception as ex:
            errors.append(f"{r_num}-qator: {ex}")

    await db.commit()
    return {
        "added": added,
        "duplicates": duplicates,
        "errors": errors,
        "total_rows": len(rows) - 1
    }


@app.get("/api/admin/channels")
async def admin_channels(adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    cur = await db.execute("SELECT * FROM channels")
    return [dict(r) for r in await cur.fetchall()]


@app.post("/api/admin/channels")
async def admin_add_channel(body: AddChannelIn, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    await db.execute(
        "INSERT OR REPLACE INTO channels(chat_id, title, invite_link) VALUES(?,?,?)",
        (body.chat_id.strip(), body.title.strip(), body.invite_link.strip())
    )
    await db.commit()
    return {"ok": True}


@app.delete("/api/admin/channels/{channel_id}")
async def admin_delete_channel(channel_id: int, adm: dict = Depends(admin_user), db: aiosqlite.Connection = Depends(get_db)):
    await db.execute("DELETE FROM channels WHERE id=?", (channel_id,))
    await db.commit()
    return {"ok": True}


@app.post("/api/admin/upload-image")
async def admin_upload_image(file: UploadFile = File(...), adm: dict = Depends(admin_user)):
    allowed_exts = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
    ext = Path(file.filename or "").suffix.lower()
    if ext not in allowed_exts:
        raise HTTPException(400, "Faqat rasm fayllar (.png, .jpg, .jpeg, .webp, .svg) qabul qilinadi")

    unique_name = f"q_{int(time.time())}_{secrets.token_hex(4)}{ext}"
    dest_path = UPLOAD_DIR / unique_name

    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(400, "Rasm hajmi 10 MB dan oshmasligi kerak")

    with open(dest_path, "wb") as f:
        f.write(content)

    return {"ok": True, "url": f"/uploads/{unique_name}"}


# ----------------- STATIK FAYLLAR -----------------
@app.get("/")
async def serve_index():
    index_file = WEBAPP_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(404, "webapp/index.html topilmadi")
    return FileResponse(index_file)


app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/static", StaticFiles(directory=str(WEBAPP_DIR)), name="static")


# ----------------- TELEGRAM BOT -----------------
async def run_bot():
    if not tg_bot:
        return

    from aiogram import Dispatcher
    from aiogram.filters import Command, CommandStart
    from aiogram.types import (
        BotCommand,
        CallbackQuery,
        InlineKeyboardButton,
        InlineKeyboardMarkup,
        KeyboardButton,
        MenuButtonDefault,
        MenuButtonWebApp,
        Message,
        ReplyKeyboardMarkup,
        WebAppInfo,
    )

    dp = Dispatcher()

    def get_app_url() -> str:
        current_url = (os.getenv("WEBAPP_URL") or WEBAPP_URL or "").strip()
        if current_url and (current_url.startswith("http://") or current_url.startswith("https://")):
            return current_url.rstrip("/")
        return f"http://localhost:{PORT}"

    def is_public_url(url: str) -> bool:
        if not url:
            return False
        lower = url.lower()
        if "localhost" in lower or "127.0.0.1" in lower:
            return False
        return lower.startswith("http://") or lower.startswith("https://")

    @dp.message(CommandStart())
    async def start_handler(m: Message):
        u = m.from_user
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                is_adm = (u.id in OWNER_IDS and u.id != 0)
                await db.execute(
                    """INSERT INTO users(telegram_id, first_name, last_name, username, role, premium_until)
                       VALUES(?,?,?,?,?,?)
                       ON CONFLICT(telegram_id) DO UPDATE SET
                       first_name=excluded.first_name,
                       last_name=excluded.last_name,
                       username=excluded.username""",
                    (
                        u.id,
                        u.first_name or "",
                        u.last_name or "",
                        u.username or "",
                        "teacher" if is_adm else "student",
                        "2099-12-31 23:59:59" if is_adm else None
                    )
                )
                await db.commit()
        except Exception as e:
            log.warning(f"Foydalanuvchini bazaga yozishda xatolik: {e}")

        args = m.text.split()[1:] if m.text else []
        deep_link = args[0] if args else ""

        if deep_link.startswith("join_"):
            code = deep_link.replace("join_", "").upper()
            try:
                async with aiosqlite.connect(DB_PATH) as db:
                    db.row_factory = aiosqlite.Row
                    cur = await db.execute("SELECT * FROM groups WHERE invite_code=?", (code,))
                    grp = await cur.fetchone()
                    if grp:
                        await db.execute(
                            "INSERT OR IGNORE INTO group_members(group_id, user_id) VALUES(?,?)",
                            (grp["id"], m.from_user.id)
                        )
                        await db.commit()
                        await m.answer(f"🎉 Siz muvaffaqiyatli <b>{grp['name']}</b> guruhiga a'zo bo'ldingiz!", parse_mode="HTML")
            except Exception as e:
                log.warning(f"Guruhga a'zo qilishda xatolik: {e}")

        app_url = get_app_url()
        user_web_url = f"{app_url}/?uid={u.id}"
        is_https = app_url.startswith("https://")
        is_public = is_public_url(app_url)

        if is_https:
            # Xuddi @Atestatsiya_Testlaribot dek Telegram ichida to'liq ochiladigan Mini App
            kb_rows = [
                [InlineKeyboardButton(text="🚀 TestPro Mini App'ni ochish", web_app=WebAppInfo(url=app_url))]
            ]
            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)

            reply_kb = ReplyKeyboardMarkup(
                keyboard=[
                    [KeyboardButton(text="🚀 TestPro Mini App'ni ochish", web_app=WebAppInfo(url=app_url))]
                ],
                resize_keyboard=True,
                is_persistent=True
            )

            try:
                await tg_bot.set_chat_menu_button(
                    chat_id=m.chat.id,
                    menu_button=MenuButtonWebApp(text="🚀 TestPro", web_app=WebAppInfo(url=app_url))
                )
            except Exception:
                pass
        elif is_public:
            kb_rows = [
                [InlineKeyboardButton(text="🌐 TestPro Veb-sahifasiga o'tish", url=user_web_url)]
            ]
            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
            reply_kb = None
        else:
            # Lokal rejimda (localhost): Telegram bot tugmasiga localhost qo'yish taqiqlangan!
            kb_rows = [
                [InlineKeyboardButton(text="ℹ️ Lokal manzil ma'lumoti", callback_data="local_info")]
            ]
            kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
            reply_kb = None

        extra_info = ""
        if not is_public:
            extra_info = (
                f"\n\n💻 <b>Lokal veb-sahifa manzili:</b>\n"
                f"<code>{user_web_url}</code>\n\n"
                "💡 <i>(Telegram Mini App Telegram ichida ochilishi uchun HTTPS talab qiladi. "
                "Brauzerga chiqib ketmasdan to'g'ridan-to'g'ri Telegram ichida ochilishi uchun .env dagi WEBAPP_URL ga HTTPS manzil qo'ying!)</i>"
            )
        else:
            extra_info = (
                "\n\n📱 <i>Mini ilovani ochish uchun quyidagi <b>🚀 TestPro Mini App'ni ochish</b> tugmasini bosing:</i>"
            )

        welcome_text = (
            f"Assalomu alaykum, <b>{m.from_user.first_name}</b>!\n\n"
            "🌟 <b>TestPro</b> — O'zbekiston informatika o'qituvchilari attestatsiyasi "
            "va bilimni sinash platformasiga xush kelibsiz!\n\n"
            "🎯 <b>Imkoniyatlar:</b>\n"
            "• 50 savollik to'liq attestatsiya imtihoni (120 daqiqa)\n"
            "• 18 ta informatika mavzulari bo'yicha saralangan testlar\n"
            "• Rasmli savollar (sxemalar, algoritmlar, jadvallar)\n"
            "• Xatolar tahlili va to'liq izohlar\n"
            "• Respublika miqyosidagi jonli reyting\n"
            "• O'qituvchi kabineti va sinflar boshqaruvi\n\n"
            f"Boshlash uchun quyidagi tugmani bosing:{extra_info}"
        )
        if reply_kb:
            await m.answer(welcome_text, reply_markup=reply_kb, parse_mode="HTML", disable_web_page_preview=True)
            await m.answer("Mini App oynasini ochish:", reply_markup=kb)
        else:
            await m.answer(welcome_text, reply_markup=kb, parse_mode="HTML", disable_web_page_preview=True)

    @dp.message(Command("myid"))
    async def myid_handler(m: Message):
        uid = m.from_user.id
        is_adm = (uid in OWNER_IDS and uid != 0)
        if not is_adm:
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("SELECT 1 FROM admins WHERE telegram_id=?", (uid,))
                is_adm = bool(await cur.fetchone())
        status = "👑 Bosh administrator (Owner)" if (uid in OWNER_IDS and uid != 0) else ("✅ Administrator" if is_adm else "Oddiy foydalanuvchi")
        await m.answer(
            f"👤 <b>Sizning ma'lumotlaringiz:</b>\n\n"
            f"🆔 <b>Telegram ID:</b> <code>{uid}</code>\n"
            f"🎖 <b>Maqomingiz:</b> {status}",
            parse_mode="HTML"
        )

    @dp.message(Command("admin"))
    async def admin_handler(m: Message):
        uid = m.from_user.id
        is_adm = (uid in OWNER_IDS and uid != 0)
        if not is_adm:
            async with aiosqlite.connect(DB_PATH) as db:
                cur = await db.execute("SELECT 1 FROM admins WHERE telegram_id=?", (uid,))
                is_adm = bool(await cur.fetchone())

        if not is_adm:
            return await m.answer(f"❌ Kechirasiz, siz admin emassiz.\nSizning Telegram ID: <code>{uid}</code>", parse_mode="HTML")

        app_url = get_app_url()
        admin_url = f"{app_url}/#admin"
        is_https = app_url.startswith("https://")
        is_public = is_public_url(admin_url)

        kb_rows = []
        if is_public:
            kb_rows.append([
                InlineKeyboardButton(text="🌐 Admin Panel (Veb-sahifada)", url=admin_url)
            ])
            if is_https:
                kb_rows.append([
                    InlineKeyboardButton(text="👑 Admin Panel (Mini App)", web_app=WebAppInfo(url=admin_url))
                ])
        else:
            kb_rows.append([
                InlineKeyboardButton(text="ℹ️ Lokal Admin Manzili", callback_data="local_info")
            ])

        kb = InlineKeyboardMarkup(inline_keyboard=kb_rows)
        await m.answer(
            "👑 <b>TestPro Admin Paneli</b>\n\n"
            f"Assalomu alaykum, Admin!\n"
            f"🆔 <b>Telegram ID:</b> <code>{uid}</code>\n"
            f"🌐 <b>Manzil:</b> <code>{admin_url}</code>\n\n"
            "Admin panelga o'tish uchun yuqoridagi manzilni brauzerda oching:",
            reply_markup=kb,
            parse_mode="HTML"
        )

    @dp.callback_query(lambda c: c.data == "local_info")
    async def local_info_handler(c: CallbackQuery):
        app_url = get_app_url()
        await c.answer(f"Brauzerda oching: {app_url}/?uid={c.from_user.id}", show_alert=True)

    @dp.message(Command("help"))
    async def help_handler(m: Message):
        await m.answer(
            "ℹ️ <b>TestPro yordam markazi</b>\n\n"
            "• Savollar vazirlik standarti asosida tuzilgan.\n"
            "• Dastlabki 2 ta savol har bir testda bepul.\n"
            "• To'liq 50 savollik testlar uchun Premium faollashtiring.",
            parse_mode="HTML"
        )

    # Webhook to'qnashuvini oldini olish (Delete webhook before polling)
    try:
        await tg_bot.delete_webhook(drop_pending_updates=True)
        await tg_bot.set_my_commands([
            BotCommand(command="start", description="Platformani ishga tushirish"),
            BotCommand(command="myid", description="Shaxsiy Telegram ID va maqom"),
            BotCommand(command="admin", description="Admin boshqaruv paneli"),
            BotCommand(command="help", description="Yordam va qo'llanma")
        ])

        app_url = get_app_url()
        if is_public_url(app_url) and app_url.startswith("https://"):
            try:
                await tg_bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="🚀 TestPro", web_app=WebAppInfo(url=app_url))
                )
            except Exception as me_err:
                log.warning(f"MenuButtonWebApp sozlashda ogohlantirish: {me_err}")
    except Exception as e:
        log.warning(f"Webhook tozalash yoki komandalar o'rnatishda ogohlantirish: {e}")

    log.info("Telegram Bot polling rejimida ishga tushmoqda...")
    try:
        await dp.start_polling(tg_bot)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        log.error(f"Bot pollingda xatolik: {e}")


def get_free_port(preferred: int) -> int:
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(('127.0.0.1', preferred)) != 0:
            return preferred
    for p in range(preferred + 1, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(('127.0.0.1', p)) != 0:
                return p
    return preferred


if __name__ == "__main__":
    env_port = os.getenv("PORT")
    if env_port and env_port.strip().isdigit():
        run_port = int(env_port.strip())
    else:
        run_port = get_free_port(PORT)
        if run_port != PORT:
            log.warning(f"⚠️ {PORT}-port band bo'lgani sababli, server {run_port}-portda ishga tushirilmoqda.")
    log.info(f"🚀 TestPro serveri 0.0.0.0:{run_port} portida ishga tushirilmoqda...")
    uvicorn.run(app, host="0.0.0.0", port=run_port)
