import os
import re
import json
import time
import uuid
import html
import shutil
import asyncio
import tempfile
import subprocess
import urllib.error
import urllib.request

import yt_dlp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

# ============================== الإعدادات ==============================
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("SUB_BOT_TOKEN", "")   # توكن بوت جديد من BotFather

MAX_FILE_SIZE = int(1.95 * 1024 * 1024 * 1024)    # ~1.95 جيجا
MAX_SUB_SIZE = 5 * 1024 * 1024                     # أقصى حجم لملف الترجمة
UPDATE_EVERY = 3                                   # تحديث رسالة التقدم كل كام ثانية
DATA_DIR = "sub_data"                              # هنا بتتحفظ الإعدادات
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"
)
SEP = "━━━━━━━━━━━━━━━━━━━━"
SUB_EXTS = (".srt", ".ass", ".ssa", ".vtt")
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts")

os.makedirs(DATA_DIR, exist_ok=True)

app = Client(
    "sub_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    parse_mode=ParseMode.HTML,
    max_concurrent_transmissions=4,
)

JOBS = {}                      # job_id -> بيانات
ACTIVE = set()                 # المستخدمين اللي عندهم ملف شغال
PENDING = {}                   # user_id -> {"video": ..., "sub": ...} (اللي استلمناه)
PROC_LOCK = asyncio.Lock()     # ملف واحد بيتعالج في الوقت (عشان الجهاز)

# ---------- خيارات الضبط ----------
# الاسم ، preset ، crf ، أقصى ارتفاع (None = زي الأصل)
SPEEDS = {
    "mini": ("📱 أسرع حاجة (480p)", "ultrafast", 30, 480),
    "turbo": ("⚡ سريع جداً (720p)", "ultrafast", 29, 720),
    "fast": ("🚀 سريع (جودة الأصل)", "ultrafast", 27, None),
    "quality": ("🎞️ جودة أعلى", "veryfast", 23, None),
}
DEFAULTS = {"mode": "burn", "size": 20, "pos": "bottom", "color": "white", "bg": "outline", "speed": "turbo"}

# المفتاح -> (الاختيارات [(القيمة، الاسم)] ، عدد الأزرار في الصف)
OPTIONS = {
    "mode": ([("burn", "🔥 دمج دائم (مكتوبة على الفيديو)"), ("soft", "🧩 ترجمة منفصلة (سريع جداً)")], 1),
    "size": ([(v, str(v)) for v in (12, 14, 16, 18, 20, 22, 24, 26, 28, 32)], 5),
    "pos": ([("bottom", "⬇️ تحت"), ("middle", "⏺️ المنتصف"), ("top", "⬆️ فوق")], 3),
    "color": ([("white", "⚪ أبيض"), ("yellow", "🟡 أصفر")], 2),
    "bg": ([("outline", "✏️ حواف سوداء"), ("box", "⬛ خلفية سوداء")], 2),
    "speed": ([(k, v[0]) for k, v in SPEEDS.items()], 1),
}
FIELDS = [
    ("mode", "🧩 النوع"),
    ("size", "📐 حجم الخط"),
    ("pos", "📍 الموضع"),
    ("color", "🎨 اللون"),
    ("bg", "🔲 الخلفية"),
    ("speed", "🚀 نمط المعالجة"),
]
SHORT = {
    "burn": "دمج دائم", "soft": "منفصلة", "bottom": "تحت", "middle": "المنتصف", "top": "فوق",
    "white": "أبيض", "yellow": "أصفر", "outline": "حواف سوداء", "box": "خلفية سوداء",
}
PICKER_TEXT = {
    "mode": "🧩 <b>اختار نوع الدمج:</b>\n🔥 دائم: الترجمة بتتكتب على الفيديو نفسه وتظهر في تيليجرام (أبطأ).\n🧩 منفصلة: الترجمة بتتحط كمسار منفصل من غير إعادة ترميز (سريع جداً)، بس مش بتظهر في مشغّل تيليجرام نفسه، وبتظهر في برامج زي VLC و MX Player.",
    "size": "📐 <b>اختار حجم الخط:</b>",
    "pos": "📍 <b>اختار مكان الترجمة:</b>",
    "color": "🎨 <b>اختار لون الخط:</b>",
    "bg": "🔲 <b>اختار شكل الخلفية:</b>",
    "speed": "🚀 <b>اختار نمط المعالجة (للدمج الدائم):</b>",
}


class Cancelled(Exception):
    pass


# ============================== أدوات مساعدة ==============================
def human_size(n):
    if not n:
        return "غير معروف"
    n = float(n)
    for unit in ("B", "KB", "MB"):
        if n < 1024:
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} GB"


def human_time(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec} ثانية"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} دقيقة و {s} ثانية"
    h, m = divmod(m, 60)
    return f"{h} ساعة و {m} دقيقة"


def clock(sec):
    sec = int(sec)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def green_bar(p, n=10):
    filled = max(0, min(n, int(p / 100 * n)))
    return "🟩" * filled + "⬜" * (n - filled)


def shade_bar(p, n=15):
    filled = max(0, min(n, int(p / 100 * n)))
    return "[" + "█" * filled + "░" * (n - filled) + "]"


# ---------- أشرطة التقدم ----------
UPLOAD_BAR_STYLE = "boxes"   # شكل شريط الرفع. الاختيارات: "glow" أو "boxes" أو "battery"


def ltr(text):
    """بيمنع تلخبط ترتيب الأرقام والوحدات (MB / KB) وسط الكلام العربي."""
    return "\u200e" + text


def _cells(p, n):
    return max(0, min(n, int(p / 100 * n)))


def rocket_bar(p, n=10):
    """شريط التحميل: مربعات زرقاء والصاروخ على راس التقدم."""
    head = min(_cells(p, n), n - 1)
    return "🟦" * head + "🚀" + "⬛" * (n - head - 1)


def upload_bar(p):
    """شريط الرفع (بيتغيّر من UPLOAD_BAR_STYLE فوق)."""
    if UPLOAD_BAR_STYLE == "boxes":
        n = 10
        head = min(_cells(p, n), n - 1)
        return "🟧" * head + "📦" + "⬛" * (n - head - 1)
    if UPLOAD_BAR_STYLE == "battery":
        n = 10
        f = _cells(p, n)
        return ("🪫" if p < 15 else "🔋") + "🟩" * f + "⬛" * (n - f)
    n = 12
    f = _cells(p, n)
    return "▰" * f + "▱" * (n - f)


def header(title):
    return f"<b>{html.escape(title)}</b>\n{SEP}\n\n"


def dl_text(title, done, total, speed):
    p = (done / total * 100) if total else 0
    speed_txt = f"{human_size(speed)}/s" if speed else "..."
    eta = (total - done) / speed if (total and speed and total > done) else None
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title)
        + "📥 <b>جاري تحميل الفيديو...</b>\n"
        + "🚀 <i>نمط الصاروخ</i>\n\n"
        + f"{rocket_bar(p)}  <b>{p:.1f}%</b>\n"
        + f"📊 الحجم: {ltr((human_size(done) if done else '0 B') + ' / ' + human_size(total))}\n"
        + f"🚀 السرعة: {ltr(speed_txt)}\n"
        + f"⏳ المتبقي: {eta_txt}"
    )


def proc_text(title, cur, total, speed, eta):
    p = (cur / total * 100) if total else 0
    speed_txt = f"{speed:.2f}x" if speed else "..."
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title)
        + "🎬 <b>جاري دمج الترجمة مع الفيديو...</b>\n\n"
        + f"{green_bar(p)}  <b>{p:.1f}%</b>\n"
        + f"🎞️ {clock(cur)} / {clock(total)}\n"
        + f"⚙️ سرعة المعالجة: {speed_txt}\n"
        + f"⏳ المتبقي تقريباً: {eta_txt}"
    )


def up_text(title, done, total, speed, eta):
    p = (done / total * 100) if total else 0
    speed_txt = f"{human_size(speed)}/s" if speed else "..."
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title)
        + "📤 <b>جاري رفع الفيديو إلى تيليجرام...</b>\n\n"
        + f"{upload_bar(p)}  <b>{p:.0f}%</b>\n"
        + f"💾 المرفوع: {ltr((human_size(done) if done else '0 B') + ' / ' + human_size(total))}\n"
        + f"🚀 السرعة: {ltr(speed_txt)}\n"
        + f"⏳ المتبقي: {eta_txt}"
    )


# ============================== أزرار ملونة (Bot API 9.4) ==============================
# style: "success" = أخضر ، "danger" = أحمر ، "primary" = أزرق ، None = عادي
def btn(text, data, style=None):
    b = {"text": text, "callback_data": data}
    if style:
        b["style"] = style
    return b


def plain_markup(rows):
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(b["text"], callback_data=b["callback_data"]) for b in row] for row in rows]
    )


def tg_api(method, payload):
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


async def edit_with_buttons(msg, text, rows=None):
    """بيعدّل الرسالة بأزرار ملونة، ولو فشل بيرجع للأزرار العادية."""
    payload = {
        "chat_id": msg.chat.id,
        "message_id": msg.id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},
    }
    if rows:
        payload["reply_markup"] = {"inline_keyboard": rows}
    try:
        await asyncio.to_thread(tg_api, "editMessageText", payload)
        return
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "ignore")
        except Exception:
            pass
        if "not modified" in body or e.code == 429:
            return
    except Exception:
        pass
    await msg.edit_text(text, reply_markup=plain_markup(rows) if rows else None)


async def safe_edit(msg, text, kb=None):
    try:
        await edit_with_buttons(msg, text, kb)
    except Exception:
        pass


# ============================== ffmpeg ==============================
def probe(path):
    duration = width = height = 0
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration",
                "-of", "json", path,
            ],
            capture_output=True, text=True, timeout=60,
        ).stdout
        data = json.loads(out)
        stream = (data.get("streams") or [{}])[0]
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
        duration = float((data.get("format") or {}).get("duration") or 0)
    except Exception:
        pass
    return duration, width, height


def make_thumb(path, duration, out_path):
    try:
        t = 3 if duration > 10 else 0
        subprocess.run(
            ["ffmpeg", "-y", "-ss", str(t), "-i", path, "-frames:v", "1",
             "-vf", "scale=320:-2", "-q:v", "5", out_path],
            capture_output=True, timeout=60,
        )
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return out_path
    except Exception:
        pass
    return None


def download_url(url, out_dir, hook):
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "nocheckcertificate": True, "format": "best",
        "outtmpl": os.path.join(out_dir, "in.%(ext)s"),
        "progress_hooks": [hook],
        "http_headers": {"User-Agent": BROWSER_UA},
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if not f.endswith((".part", ".ytdl"))]
    if not files:
        raise RuntimeError("لم يتم العثور على الملف بعد التنزيل.")
    title = info.get("title") or "video"
    ext = info.get("ext") or "mp4"
    return max(files, key=os.path.getsize), f"{title}.{ext}"


# ============================== الإعدادات (بتتحفظ لكل مستخدم) ==============================
try:
    with open(SETTINGS_FILE, encoding="utf-8") as f:
        SETTINGS = json.load(f)
except Exception:
    SETTINGS = {}


def save_settings():
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(SETTINGS, f, ensure_ascii=False)
    except Exception:
        pass


def get_user(uid):
    u = SETTINGS.setdefault(str(uid), {})
    for k, v in DEFAULTS.items():
        u.setdefault(k, v)
    return u


def short_value(field, value):
    if field == "speed":
        return SPEEDS.get(value, SPEEDS["turbo"])[0]
    if field == "size":
        return str(value)
    return SHORT.get(value, str(value))


# ============================== الخطوط والترجمة ==============================
FONT_FAMILIES = {
    "tahoma.ttf": "Tahoma", "arial.ttf": "Arial", "segoeui.ttf": "Segoe UI",
    "notonaskharabic-regular.ttf": "Noto Naskh Arabic", "notosansarabic-regular.ttf": "Noto Sans Arabic",
    "notosansarabicui-regular.ttf": "Noto Sans Arabic UI", "dejavusans.ttf": "DejaVu Sans",
}


def find_sub_font():
    """بيدوّر على خط بيدعم العربي على الجهاز (ويندوز / أندرويد / لينكس)."""
    windir = os.environ.get("WINDIR", r"C:\Windows")
    dirs = [
        os.path.join(windir, "Fonts"), "/system/fonts", "/system/font",
        "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF", "/usr/share/fonts",
        os.path.expandvars("$PREFIX/share/fonts"),
    ]
    names = [
        "tahoma.ttf", "arial.ttf", "segoeui.ttf", "NotoNaskhArabic-Regular.ttf",
        "NotoSansArabic-Regular.ttf", "NotoSansArabicUI-Regular.ttf", "DroidSansArabic.ttf", "DejaVuSans.ttf",
    ]
    for n in names:
        for d in dirs:
            p = os.path.join(d, n)
            if os.path.exists(p):
                return p
    for d in dirs:
        if os.path.isdir(d):
            for root, _, files in os.walk(d):
                for f in files:
                    if f.lower().endswith((".ttf", ".otf")) and "arabic" in f.lower():
                        return os.path.join(root, f)
    return None


def font_family(path):
    try:
        from PIL import ImageFont
        return ImageFont.truetype(path, 20).getname()[0]
    except Exception:
        return FONT_FAMILIES.get(os.path.basename(path).lower())


def prepare_font(work_dir):
    """بينسخ الخط جوه مجلد الشغل (عشان ffmpeg يلاقيه) ويرجّع اسمه."""
    os.makedirs(os.path.join(work_dir, "fonts"), exist_ok=True)
    path = find_sub_font()
    if not path:
        return None
    try:
        shutil.copy(path, os.path.join(work_dir, "fonts"))
    except Exception:
        return None
    return font_family(path)


def read_text_guess(path):
    """بيقرا ملف الترجمة بأي ترميز (UTF-8 أو UTF-16 أو ويندوز عربي)."""
    raw = open(path, "rb").read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "cp1256", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def prepare_subtitle(src, work_dir):
    """بيحوّل الترجمة لـ UTF-8 ويحطها جوه مجلد الشغل باسم بسيط."""
    ext = os.path.splitext(src)[1].lower()
    if ext not in SUB_EXTS:
        ext = ".srt"
    name = "sub" + ext
    with open(os.path.join(work_dir, name), "w", encoding="utf-8") as f:
        f.write(read_text_guess(src))
    return name, ext in (".ass", ".ssa")


def build_style(u, family):
    colour = {"white": "&H00FFFFFF", "yellow": "&H0000FFFF"}.get(u["color"], "&H00FFFFFF")
    # ffmpeg بيستخدم ترقيم SSA القديم هنا: 2 تحت ، 10 المنتصف ، 6 فوق (جرّبتها بنفسي)
    align = {"bottom": 2, "middle": 10, "top": 6}.get(u["pos"], 2)
    items = []
    if family:
        items.append(f"FontName={family}")
    items += [f"FontSize={u['size']}", f"PrimaryColour={colour}", f"Alignment={align}", "MarginV=22", "Shadow=0"]
    if u["bg"] == "box":
        items += ["BorderStyle=3", "Outline=2", "OutlineColour=&H80000000"]
    else:
        items += ["BorderStyle=1", "Outline=2", "OutlineColour=&H00000000"]
    return ",".join(items)


def build_sub_filter(u, sub_name, family, src_w, src_h, is_ass):
    max_h = SPEEDS.get(u["speed"], SPEEDS["turbo"])[3]
    parts = []
    if max_h and src_h and src_h > max_h:
        parts.append(f"scale=-2:{max_h}")
    elif src_w % 2 or src_h % 2:
        parts.append(f"scale={src_w - src_w % 2}:{src_h - src_h % 2}")
    sub = f"subtitles={sub_name}:fontsdir=fonts"
    if not is_ass:  # ملفات ASS ليها تنسيقها الخاص، منغيّرهوش
        sub += f":force_style='{build_style(u, family)}'"
    parts.append(sub)
    return ",".join(parts)


# ============================== ffmpeg ==============================
def build_cmd(mode, in_path, sub_name, out_path, u, family, w, h, is_ass):
    base = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
    if mode == "soft":
        return base + [
            "-i", in_path, "-i", sub_name,
            "-map", "0:v:0", "-map", "0:a?", "-map", "1:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text",
            "-metadata:s:s:0", "language=ara", "-movflags", "+faststart", out_path,
        ]
    _, preset, crf, _ = SPEEDS.get(u["speed"], SPEEDS["turbo"])
    return base + [
        "-i", in_path, "-vf", build_sub_filter(u, sub_name, family, w, h, is_ass),
        "-map", "0:v:0", "-map", "0:a?",
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-sn", "-movflags", "+faststart", out_path,
    ]


async def run_ffmpeg(job, cmd, cwd, on_progress):
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    job["proc"] = proc
    err_task = asyncio.create_task(proc.stderr.read())
    cur, speed = 0.0, None
    while True:
        line = await proc.stdout.readline()
        if not line:
            break
        line = line.decode(errors="ignore").strip()
        if line.startswith(("out_time_us=", "out_time_ms=")):
            try:
                cur = int(line.split("=", 1)[1]) / 1_000_000
            except ValueError:
                pass
        elif line.startswith("speed="):
            m = re.match(r"speed=\s*([\d.]+)x", line)
            if m:
                speed = float(m.group(1))
        elif line.startswith("progress="):
            await on_progress(cur, speed)
    rc = await proc.wait()
    err = (await err_task).decode(errors="ignore")
    job["proc"] = None
    if job["cancel"]:
        raise Cancelled()
    if rc != 0:
        raise RuntimeError("ffmpeg: " + err[-600:])


# ============================== لوحة الإعدادات ==============================
def pending_line(uid):
    p = PENDING.get(uid) or {}
    v = "✅" if p.get("video") else "❌"
    s = "✅" if p.get("sub") else "❌"
    return f"📦 اللي استلمته: الفيديو {v}  •  الترجمة {s}"


def panel_text(uid, u):
    return "\n".join([
        "🎬 <b>دمج الترجمة مع الفيديو</b>",
        "",
        f"• النوع: {short_value('mode', u['mode'])}",
        f"• حجم الخط: {u['size']}",
        f"• الموضع: {short_value('pos', u['pos'])}",
        f"• اللون: {short_value('color', u['color'])}",
        f"• الخلفية: {short_value('bg', u['bg'])}",
        f"• نمط المعالجة: {short_value('speed', u['speed'])}",
        "",
        pending_line(uid),
        "",
        "📩 <b>ابعت الفيديو (لحد 2 جيجا) أو رابط مباشر، وابعت ملف الترجمة (srt / ass / vtt). الترتيب مش مهم، وهبدأ أول ما الاتنين يوصلوا.</b>",
    ])


def panel_rows(u):
    def b(field, name):
        return btn(f"{name}: {short_value(field, u[field])}", f"s:open:{field}", "primary")
    return [
        [b("mode", "🧩 النوع"), b("size", "📐 الحجم")],
        [b("pos", "📍 الموضع"), b("color", "🎨 اللون")],
        [b("bg", "🔲 الخلفية"), b("speed", "🚀 النمط")],
        [btn("👁️ معاينة", "s:preview", "success"), btn("🗑️ مسح اللي استلمته", "s:clear", "danger")],
    ]


def picker_rows(u, field):
    rows = [
        [btn(label + (" ✓" if f == field else ""), f"s:open:{f}", "success" if f == field else "primary")]
        for f, label in FIELDS
    ]
    values, per_row = OPTIONS[field]
    row = []
    for value, label in values:
        cur = value == u[field]
        row.append(btn(("✅ " if cur else "") + label, f"s:set:{field}:{value}", "success" if cur else None))
        if len(row) == per_row:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn("👁️ معاينة", "s:preview", "success"), btn("🔙 رجوع", "s:back", "danger")])
    return rows


async def send_panel(message):
    uid = message.from_user.id
    u = get_user(uid)
    m = await message.reply_text(panel_text(uid, u))
    await safe_edit(m, panel_text(uid, u), panel_rows(u))


@app.on_message(filters.command("start") & filters.private)
async def start(client, message):
    await send_panel(message)


@app.on_callback_query(filters.regex(r"^s:"))
async def on_settings(client, cq):
    uid = cq.from_user.id
    u = get_user(uid)
    parts = cq.data.split(":")
    action = parts[1]
    msg = cq.message
    fields = [f for f, _ in FIELDS]

    if action == "open" and len(parts) == 3 and parts[2] in fields:
        await edit_with_buttons(msg, PICKER_TEXT[parts[2]], picker_rows(u, parts[2]))
        await cq.answer()
        return
    if action == "set" and len(parts) == 4 and parts[2] in fields:
        field, raw = parts[2], parts[3]
        match = [v for v, _ in OPTIONS[field][0] if str(v) == raw]
        if not match:
            await cq.answer("اختيار غير صالح.", show_alert=True)
            return
        u[field] = match[0]
        save_settings()
        await edit_with_buttons(msg, PICKER_TEXT[field], picker_rows(u, field))
        await cq.answer("تم ✅")
        return
    if action == "back":
        await edit_with_buttons(msg, panel_text(uid, u), panel_rows(u))
        await cq.answer()
        return
    if action == "clear":
        p = PENDING.pop(uid, None) or {}
        if p.get("sub"):
            try:
                os.remove(p["sub"]["path"])
            except OSError:
                pass
        await edit_with_buttons(msg, panel_text(uid, u), panel_rows(u))
        await cq.answer("اتمسح ✅")
        return
    if action == "preview":
        await cq.answer("جارِ تجهيز المعاينة...")
        asyncio.create_task(send_preview(client, msg.chat.id, uid, dict(u)))
        return
    await cq.answer()


async def send_preview(client, chat_id, uid, u):
    work = tempfile.mkdtemp(prefix="subprev_")
    out = os.path.join(work, "preview.jpg")
    try:
        with open(os.path.join(work, "sub.srt"), "w", encoding="utf-8") as f:
            f.write("1\n00:00:00,000 --> 00:00:03,000\nمعاينة الترجمة - Subtitle preview\nالسطر التاني من الترجمة\n")
        family = prepare_font(work)
        vf = build_sub_filter(u, "sub.srt", family, 1280, 720, False)
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "color=c=0x33475b:s=1280x720:d=2",
            "-vf", vf, "-frames:v", "1", out,
        ]
        r = await asyncio.to_thread(subprocess.run, cmd, cwd=work, capture_output=True, text=True, timeout=60)
        if r.returncode != 0 or not os.path.exists(out):
            raise RuntimeError(r.stderr[-300:])
        await client.send_photo(chat_id, out, caption="👁️ <b>معاينة شكل الترجمة بالإعدادات الحالية</b>")
    except Exception as e:
        await client.send_message(chat_id, f"❌ تعذّر تجهيز المعاينة:\n<code>{html.escape(str(e))[:500]}</code>")
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ============================== استقبال الفيديو والترجمة ==============================
async def register_video(client, message, kind, payload, title):
    uid = message.from_user.id
    p = PENDING.setdefault(uid, {})
    p["video"] = {"kind": kind, "payload": payload, "title": title}
    if p.get("sub"):
        await message.reply_text(f"✅ استلمت الفيديو: <b>{html.escape(title)}</b>\nهبدأ الدمج دلوقتي...")
        await maybe_launch(client, message, uid)
    else:
        await message.reply_text(
            f"✅ استلمت الفيديو: <b>{html.escape(title)}</b>\n📝 ابعت ملف الترجمة دلوقتي (srt / ass / vtt)."
        )


async def register_sub(client, message):
    uid = message.from_user.id
    doc = message.document
    if (doc.file_size or 0) > MAX_SUB_SIZE:
        await message.reply_text("⚠️ ملف الترجمة كبير زيادة، ده مش ملف ترجمة عادي.")
        return
    ext = os.path.splitext(doc.file_name or "")[1].lower() or ".srt"
    path = os.path.join(DATA_DIR, f"pending_{uid}{ext}")
    got = await client.download_media(message, file_name=path)
    if not got:
        await message.reply_text("❌ ماقدرتش أنزّل ملف الترجمة، ابعته تاني.")
        return
    p = PENDING.setdefault(uid, {})
    old = p.get("sub")
    if old and old["path"] != got:
        try:
            os.remove(old["path"])
        except OSError:
            pass
    p["sub"] = {"path": got, "name": doc.file_name or "subtitle" + ext}
    name = html.escape(p["sub"]["name"])
    if p.get("video"):
        await message.reply_text(f"✅ استلمت الترجمة: <b>{name}</b>\nهبدأ الدمج دلوقتي...")
        await maybe_launch(client, message, uid)
    else:
        await message.reply_text(f"✅ استلمت الترجمة: <b>{name}</b>\n🎬 ابعت الفيديو دلوقتي (أو رابط مباشر).")


async def maybe_launch(client, message, uid):
    p = PENDING.get(uid) or {}
    if not (p.get("video") and p.get("sub")):
        return
    if uid in ACTIVE:
        await message.reply_text("⏳ عندك ملف قيد المعالجة. اللي بعتّه محفوظ، ابعته تاني لما يخلص.")
        return
    ACTIVE.add(uid)
    asyncio.create_task(run_job(client, message, uid))


@app.on_message(filters.document & filters.private)
async def on_document(client, message):
    doc = message.document
    name = (doc.file_name or "").lower()
    mime = (doc.mime_type or "").lower()
    if name.endswith(SUB_EXTS):
        await register_sub(client, message)
    elif mime.startswith("video/") or name.endswith(VIDEO_EXTS):
        if (doc.file_size or 0) > MAX_FILE_SIZE:
            await message.reply_text("❌ الفيديو أكبر من 2 جيجا.")
            return
        await register_video(client, message, "tg", message, doc.file_name or "video.mp4")
    else:
        await message.reply_text("⚠️ ابعت فيديو أو ملف ترجمة (srt / ass / vtt) بس.")


@app.on_message(filters.video & filters.private)
async def on_video(client, message):
    v = message.video
    if (v.file_size or 0) > MAX_FILE_SIZE:
        await message.reply_text("❌ الفيديو أكبر من 2 جيجا.")
        return
    await register_video(client, message, "tg", message, v.file_name or "video.mp4")


@app.on_message(filters.text & filters.private & ~filters.command(["start"]))
async def on_text(client, message):
    text = message.text.strip()
    if text.lower().startswith(("http://", "https://")):
        title = text.rsplit("/", 1)[-1].split("?")[0] or "video.mp4"
        await register_video(client, message, "url", text, title)


# ============================== تشغيل الطلب ==============================
@app.on_callback_query(filters.regex(r"^c:"))
async def on_cancel(client, cq):
    job_id = cq.data.split(":", 1)[1]
    job = JOBS.get(job_id)
    if not job:
        await cq.answer("انتهى الطلب.", show_alert=True)
        return
    if cq.from_user.id != job["user_id"]:
        await cq.answer("ده مش طلبك.", show_alert=True)
        return
    job["cancel"] = True
    proc = job.get("proc")
    if proc:
        try:
            proc.kill()
        except Exception:
            pass
    await cq.answer("جارِ الإلغاء...")


async def run_job(client, message, uid):
    u = dict(get_user(uid))
    p = PENDING.pop(uid, None) or {}
    video, sub = p.get("video"), p.get("sub")
    job_id = uuid.uuid4().hex[:10]
    job = {"user_id": uid, "cancel": False, "proc": None}
    JOBS[job_id] = job
    cancel_rows = [[btn("❌ إلغاء", f"c:{job_id}", "danger")]]
    work_dir = tempfile.mkdtemp(prefix="sub_")
    loop = asyncio.get_running_loop()
    status = await message.reply_text("⏳ <b>جارِ التجهيز...</b>", quote=True)

    try:
        if not video or not sub:
            raise RuntimeError("الفيديو أو الترجمة ناقصين.")
        if PROC_LOCK.locked():
            await safe_edit(status, "⏳ <b>فيه ملف بيتعالج قبلك، هبدأ أول ما يخلص...</b>", cancel_rows)
        async with PROC_LOCK:
            if job["cancel"]:
                raise Cancelled()

            # ---------- 1) تحميل الفيديو ----------
            if video["kind"] == "tg":
                src = video["payload"]
                media = src.video or src.document
                title = video["title"]
                size = getattr(media, "file_size", 0) or 0
                in_path = os.path.join(work_dir, "in" + (os.path.splitext(title)[1] or ".mp4"))
                st = {"last": 0.0, "start": time.time()}

                async def dl_progress(current, total):
                    if job["cancel"]:
                        client.stop_transmission()
                    now = time.time()
                    if now - st["last"] < UPDATE_EVERY and current < total:
                        return
                    st["last"] = now
                    el = now - st["start"]
                    await safe_edit(status, dl_text(title, current, total, current / el if el > 0 else 0), cancel_rows)

                await safe_edit(status, dl_text(title, 0, size, None), cancel_rows)
                got = await client.download_media(src, file_name=in_path, progress=dl_progress)
                if not got or job["cancel"]:
                    raise Cancelled()
                in_path = got
            else:
                title = video["title"]
                st = {"last": 0.0}

                def hook(d):
                    if job["cancel"]:
                        raise Cancelled()
                    if d.get("status") != "downloading":
                        return
                    now = time.time()
                    if now - st["last"] < UPDATE_EVERY:
                        return
                    st["last"] = now
                    total = d.get("total_bytes") or d.get("total_bytes_estimate")
                    text = dl_text(title, d.get("downloaded_bytes") or 0, total, d.get("speed"))
                    asyncio.run_coroutine_threadsafe(safe_edit(status, text, cancel_rows), loop)

                await safe_edit(status, dl_text(title, 0, None, None), cancel_rows)
                in_path, title = await asyncio.to_thread(download_url, video["payload"], work_dir, hook)
                if job["cancel"]:
                    raise Cancelled()

            # ---------- 2) تجهيز الترجمة والخط ----------
            duration, w, h = await asyncio.to_thread(probe, in_path)
            if not w or not h:
                raise RuntimeError("الملف مش فيديو صالح أو ماقدرتش أقراه.")
            sub_name, is_ass = await asyncio.to_thread(prepare_subtitle, sub["path"], work_dir)
            family = await asyncio.to_thread(prepare_font, work_dir) if u["mode"] == "burn" else None

            # ---------- 3) الدمج ----------
            out_name = os.path.splitext(title)[0] or "video"
            out_path = os.path.join(work_dir, "out.mp4")
            pr = {"last": 0.0}

            async def on_progress(cur, speed):
                now = time.time()
                if now - pr["last"] < UPDATE_EVERY:
                    return
                pr["last"] = now
                eta = (duration - cur) / speed if speed and duration else None
                await safe_edit(status, proc_text(title, cur, duration, speed, eta), cancel_rows)

            await safe_edit(status, proc_text(title, 0, duration, None, None), cancel_rows)
            cmd = build_cmd(u["mode"], in_path, sub_name, out_path, u, family, w, h, is_ass)
            await run_ffmpeg(job, cmd, work_dir, on_progress)
            os.remove(in_path)  # نفضّي مساحة قبل الرفع

            out_size = os.path.getsize(out_path)
            if out_size > MAX_FILE_SIZE:
                await safe_edit(
                    status,
                    "❌ <b>الفيديو بعد الدمج أكبر من 2 جيجا.</b>\nجرّب نمط ⚡ سريع جداً (720p) من /start.",
                )
                return

            # ---------- 4) الرفع ----------
            out_dur, out_w, out_h = await asyncio.to_thread(probe, out_path)
            thumb = await asyncio.to_thread(make_thumb, out_path, out_dur, os.path.join(work_dir, "thumb.jpg"))
            up = {"start": time.time(), "last": 0.0}

            async def up_progress(current, total):
                if job["cancel"]:
                    client.stop_transmission()
                now = time.time()
                if now - up["last"] < UPDATE_EVERY and current < total:
                    return
                up["last"] = now
                el = now - up["start"]
                speed = current / el if el > 0 else 0
                eta = (total - current) / speed if speed else None
                await safe_edit(status, up_text(title, current, total, speed, eta), cancel_rows)

            await safe_edit(status, up_text(title, 0, out_size, None, None), cancel_rows)
            sent = await client.send_video(
                chat_id=message.chat.id,
                video=out_path,
                caption=f"<b>{html.escape(out_name[:200])}</b>",
                duration=int(out_dur),
                width=out_w,
                height=out_h,
                thumb=thumb,
                file_name=re.sub(r'[\\/:*?"<>|]', "_", out_name[:100]) + ".mp4",
                supports_streaming=True,
                progress=up_progress,
            )
            if sent is None or job["cancel"]:
                raise Cancelled()
            try:
                await status.delete()
            except Exception:
                pass

    except Cancelled:
        await safe_edit(status, "❌ <b>تم الإلغاء.</b>")
    except Exception as e:
        if job["cancel"]:
            await safe_edit(status, "❌ <b>تم الإلغاء.</b>")
        else:
            err = html.escape(str(e))[:3000]
            await safe_edit(status, f"❌ <b>حدث خطأ أثناء المعالجة:</b>\n<code>{err}</code>")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        if sub:
            try:
                os.remove(sub["path"])
            except OSError:
                pass
        ACTIVE.discard(uid)
        JOBS.pop(job_id, None)


if __name__ == "__main__":
    print("Subtitle bot is running...")
    app.run()
