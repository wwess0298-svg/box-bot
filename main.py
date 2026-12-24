import os
import re
import json
import time
import uuid
import html
import shutil
import base64
import struct
import asyncio
import tempfile
import subprocess
import ssl
import urllib.error
import urllib.parse
import urllib.request

import yt_dlp
from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

# ============================== الإعدادات ==============================
# هات API_ID و API_HASH من https://my.telegram.org  (قسم API development tools)
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")

MAX_FILE_SIZE = int(1.95 * 1024 * 1024 * 1024)  # ~1.95 جيجا (حد تيليجرام للبوتات 2 جيجا)
FORMAT = "best[ext=mp4]/best"
UPDATE_EVERY = 3  # تحديث رسالة التقدم كل كام ثانية
BROWSER_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"
)
SSL_CTX = ssl._create_unverified_context()  # بعض المواقع شهادتها ناقصة
# مواقع الرابط المباشر بتاعها بيرجّع 403 من غير Referer معين (الاختبار بتاعك: 403 -> 206).
# لو لقيت موقع تاني بيدّي 403، ضيف سطر جديد هنا: "دومين_الرابط": "صفحة_التحميل"
VIDEO_EXTS = (".mp4", ".mkv", ".mov", ".avi", ".webm", ".m4v", ".ts", ".flv", ".wmv", ".mpg", ".mpeg", ".3gp")
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
FILE_EXTS = IMAGE_EXTS + (
    ".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".pdf", ".apk", ".exe", ".msi", ".iso", ".dmg",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".epub", ".srt", ".ass", ".vtt",
    ".mp3", ".m4a", ".flac", ".wav", ".ogg", ".opus", ".aac",
)
KNOWN_REFERERS = {
    "cdn-video.xyz": "https://down.vidtube.one/",
}
MAX_QUALITY = 1080   # أعلى جودة بتظهر في قايمة Dailymotion / VK
JOB_TTL = 6 * 3600   # طلبات الجودات اللي ماتكمّلتش بتتمسح بعد 6 ساعات

app = Client(
    "box_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    parse_mode=ParseMode.HTML,
    max_concurrent_transmissions=4,
)

JOBS = {}  # job_id -> بيانات الطلب
SEP = "━━━━━━━━━━━━━━━━━━━━"
DOWNLOAD_CUSTOM_EMOJI = '<tg-emoji emoji-id="6050916674415105265">⬇️</tg-emoji>'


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
    return f"{n:.2f} GB" if n >= 1 else f"{n * 1024:.1f} MB"


def human_time(sec):
    sec = int(sec)
    if sec < 60:
        return f"{sec} ثانية"
    m, s = divmod(sec, 60)
    if m < 60:
        return f"{m} دقيقة و {s} ثانية"
    h, m = divmod(m, 60)
    return f"{h} ساعة و {m} دقيقة"


def fmt_duration(sec):
    if not sec:
        return ""
    sec = int(sec)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def green_bar(p, n=10):
    filled = max(0, min(n, int(p / 100 * n)))
    return "🟩" * filled + "⬜" * (n - filled)


def shade_bar(p, n=15):  # طول شريط الرفع (قلّله لو النسبة نزلت سطر جديد)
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


def header(title, label=None):
    text = f"<b>{html.escape(title)}</b>\n"
    if label:
        text += f"{html.escape(label)}\n"
    return text + f"{SEP}\n\n"


def download_text(title, done, total, speed, kind="فيديو"):
    p = (done / total * 100) if total else 0
    speed_txt = f"{human_size(speed)}/s" if speed else "..."
    eta = (total - done) / speed if (total and speed and total > done) else None
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title)
        + f"{DOWNLOAD_CUSTOM_EMOJI} <b>جاري تحميل {kind}...</b>\n"
        + "🚀 <i>نمط الصاروخ</i>\n\n"
        + f"{rocket_bar(p)}  <b>{p:.1f}%</b>\n"
        + f"📊 الحجم: {ltr((human_size(done) if done else '0 B') + ' / ' + human_size(total))}\n"
        + f"🚀 السرعة: {ltr(speed_txt)}\n"
        + f"⏳ المتبقي: {eta_txt}"
    )


def upload_text(title, done, total, speed, eta, kind="فيديو"):
    p = (done / total * 100) if total else 0
    speed_txt = f"{human_size(speed)}/s" if speed else "..."
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title)
        + f"📤 <b>جاري رفع {kind} إلى تيليجرام...</b>\n\n"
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
            return  # مفيش تغيير أو ضغط مؤقت، عادي
    except Exception:
        pass
    await msg.edit_text(text, reply_markup=plain_markup(rows) if rows else None)


async def edit_markup(msg, rows):
    payload = {
        "chat_id": msg.chat.id,
        "message_id": msg.id,
        "reply_markup": {"inline_keyboard": rows},
    }
    try:
        await asyncio.to_thread(tg_api, "editMessageReplyMarkup", payload)
    except Exception:
        await msg.edit_reply_markup(plain_markup(rows))


async def safe_edit(msg, text, kb=None):
    try:
        await edit_with_buttons(msg, text, kb)
    except Exception:
        pass


async def delete_status(msg):
    """بيمسح رسالة التقدم: Bot API الأول، وبعدها الطريقة العادية، وآخر حل بنشيل الأزرار ونكتب "تم"."""
    for attempt in range(2):
        try:
            await asyncio.to_thread(tg_api, "deleteMessage", {"chat_id": msg.chat.id, "message_id": msg.id})
            return True
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "ignore")
            except Exception:
                body = ""
            if "not found" in body:
                return True  # اتمسحت قبل كده
        except Exception:
            pass
        try:
            await msg.delete()
            return True
        except Exception:
            pass
        await asyncio.sleep(1.5)
    await safe_edit(msg, "✅ <b>تم.</b>")  # من غير أزرار
    return False


# ============================== yt-dlp ==============================
def probe_size(info):
    """يحاول يعرف حجم الملف من الرابط المباشر لو yt-dlp ما عرفوش."""
    try:
        direct = info.get("url")
        if not direct:
            return None
        headers = dict(info.get("http_headers") or {})
        headers.setdefault("User-Agent", BROWSER_UA)
        headers["Range"] = "bytes=0-0"
        req = urllib.request.Request(direct, headers=headers)
        with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as r:
            cr = r.headers.get("Content-Range")
            if cr and "/" in cr:
                total = cr.rsplit("/", 1)[1]
                if total.isdigit():
                    return int(total)
            cl = r.headers.get("Content-Length")
            if cl and cl.isdigit() and r.status == 200:
                return int(cl)
    except Exception:
        pass
    return None


def ytdlp_base_opts():
    return {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "nocheckcertificate": True,
        "http_headers": {"User-Agent": BROWSER_UA},
    }


def quality_text(info, title):
    """بيطلّع نص زي "720p MP4" من اللي معروف عن الفيديو."""
    ext = (info.get("ext") or os.path.splitext(title)[1].lstrip(".") or "").upper()
    h = info.get("height")
    if not h:  # لو مش معروف، نحاول نلاقيه في اسم الملف (زي 1080p)
        m = re.search(r"(?<!\d)(2160|1440|1080|720|576|480|360|240|144)[pP]", title)
        h = int(m.group(1)) if m else None
    parts = ([f"{h}p"] if h else []) + ([ext] if ext else [])
    return " ".join(parts) or "غير معروف"


def fetch_info_ytdlp(url):
    opts = ytdlp_base_opts()
    opts["format"] = FORMAT
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if info.get("entries"):
            info = next(iter(info["entries"]))
        ext = info.get("ext") or "mp4"
        title = info.get("title") or "video"
        if not title.lower().endswith("." + ext.lower()):
            title = f"{title}.{ext}"
        size = info.get("filesize") or info.get("filesize_approx") or probe_size(info)
        w, h = info.get("width"), info.get("height")
        height = min(w, h) if w and h else h
        return {"title": title, "size": size, "direct": False, "ext": ext, "height": height}


def known_referer(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
    except Exception:
        return None
    for suffix, ref in KNOWN_REFERERS.items():
        if host == suffix or host.endswith("." + suffix):
            return ref
    return None


def direct_info(url, referer=None):
    """للروابط المباشرة اللي yt-dlp مش بيعرف يقراها (SSL ناقص / 403)."""
    headers = {"User-Agent": BROWSER_UA, "Range": "bytes=0-0"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype:
            return None
        size = None
        cr = r.headers.get("Content-Range")
        cl = r.headers.get("Content-Length") or ""
        if cr and "/" in cr and cr.rsplit("/", 1)[1].isdigit():
            size = int(cr.rsplit("/", 1)[1])
        elif cl.isdigit() and r.status == 200:
            size = int(cl)
        name = None
        cd = r.headers.get("Content-Disposition") or ""
        m = re.search(r"filename\*?=(?:UTF-8\'\')?\"?([^\";]+)", cd)
        if m:
            name = urllib.parse.unquote(m.group(1))
        if not name:
            name = urllib.parse.unquote(os.path.basename(urllib.parse.urlparse(url).path))
        name = name or "video"
        if not os.path.splitext(name)[1]:
            name += ".mp4"
        return {"title": name, "size": size, "direct": True, "referer": referer}


def _host(url):
    try:
        return urllib.parse.urlparse(url).netloc.lower().split(":")[0]
    except Exception:
        return ""


def _host_is(host, *domains):
    return any(host == d or host.endswith("." + d) for d in domains)


def fetch_html(url):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA})
    with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as r:
        return r.read(2_000_000).decode("utf-8", "ignore")


def has_file_ext(url):
    try:
        return os.path.splitext(urllib.parse.urlparse(url).path.lower())[1] in FILE_EXTS
    except Exception:
        return False


def resolve_file_host(url):
    """بيحوّل روابط Dropbox / Google Drive / OneDrive / MediaFire / Pixeldrain لرابط تحميل مباشر.
    بيرجّع (الرابط المباشر، referer) أو None لو الرابط مش من الأنواع دي."""
    host = _host(url)
    p = urllib.parse.urlparse(url)

    if _host_is(host, "mega.nz", "mega.co.nz", "mega.io"):
        raise RuntimeError("MEGA مش مدعوم لسه.")

    if _host_is(host, "dropbox.com", "dropboxusercontent.com"):
        q = dict(urllib.parse.parse_qsl(p.query, keep_blank_values=True))
        q["dl"] = "1"
        q.pop("raw", None)
        return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q))), None

    if _host_is(host, "drive.google.com"):
        m = re.search(r"/file/d/([-\w]{20,})", p.path) or re.search(r"[?&]id=([-\w]{20,})", url)
        if not m:
            if "/folders/" in p.path:
                raise RuntimeError("روابط المجلدات مش مدعومة، ابعت رابط ملف واحد.")
            raise RuntimeError("مش قادر أقرا رابط Google Drive ده.")
        return f"https://drive.usercontent.google.com/download?id={m.group(1)}&export=download&confirm=t", None

    if _host_is(host, "1drv.ms", "onedrive.live.com"):
        enc = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
        return f"https://api.onedrive.com/v1.0/shares/u!{enc}/root/content", None
    if _host_is(host, "sharepoint.com"):
        q = dict(urllib.parse.parse_qsl(p.query, keep_blank_values=True))
        q["download"] = "1"
        return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q))), None

    if _host_is(host, "pixeldrain.com", "pixeldrain.net", "pixeldra.in"):
        m = re.search(r"/(?:u|file)/([A-Za-z0-9]+)", p.path)
        if not m:
            raise RuntimeError("ابعت رابط ملف واحد من Pixeldrain (الشكل: pixeldrain.com/u/...).")
        return f"https://pixeldrain.com/api/file/{m.group(1)}?download", None

    if _host_is(host, "mediafire.com"):
        page = fetch_html(url)
        m = re.search(r'href="(https?://download[^"]*mediafire\.com/[^"]+)"', page) or re.search(
            r"(https?://download\d*\.mediafire\.com/[^\s\"'<>]+)", page
        )
        if not m:
            raise RuntimeError("ماقدرتش ألاقي رابط التحميل في صفحة MediaFire (الملف ممكن يكون اتمسح).")
        return html.unescape(m.group(1)), None

    return None


def fetch_info(url):
    resolved = resolve_file_host(url)
    if resolved:
        direct_url, ref = resolved
        info = direct_info(direct_url, ref)
        if not info:
            raise RuntimeError(
                "الرابط ده مش بيدّي ملف مباشر (ممكن يكون خاص، أو محتاج تسجيل دخول، أو وصل لحد التحميل)."
            )
        info["download_url"] = direct_url
        return info
    if has_file_ext(url):
        try:
            info = direct_info(url, known_referer(url))
        except Exception:
            info = None
        if info:
            return info

    # موقع معروف إنه بيحتاج Referer: نجرّبه الأول على طول
    ref = known_referer(url)
    if ref:
        try:
            info = direct_info(url, ref)
        except Exception:
            info = None
        if info:
            return info
    try:
        return fetch_info_ytdlp(url)
    except Exception as first_error:
        # آخر محاولة: من غير Referer، وبعدين بكل Referer معروف
        tries = [None] + [r for r in dict.fromkeys(KNOWN_REFERERS.values()) if r != ref]
        for r in tries:
            try:
                info = direct_info(url, r)
            except Exception:
                info = None
            if info:
                return info
        raise first_error


def direct_download(url, tmp_dir, title, referer=None):
    ext = os.path.splitext(title)[1] or ".mp4"
    name = "video" + ext
    path = os.path.join(tmp_dir, name)
    if shutil.which("aria2c"):
        r = subprocess.run(
            [
                "aria2c", "-x16", "-s16", "-k1M", "--file-allocation=none", "--auto-save-interval=1", "--disable-ipv6=true",
                "--max-tries=3", "--check-certificate=false",
                f"--user-agent={BROWSER_UA}",
                *([f"--referer={referer}"] if referer else []),
                "--console-log-level=error", "--summary-interval=0",
                "--download-result=hide",
                "-d", tmp_dir, "-o", name, url,
            ],
            capture_output=True, text=True,
        )
        if r.returncode != 0 or not os.path.exists(path):
            raise RuntimeError("aria2c: " + (r.stderr or r.stdout or "failed")[-300:])
        return path
    headers = {"User-Agent": BROWSER_UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as r, open(path, "wb") as f:
        shutil.copyfileobj(r, f, 1024 * 1024)
    return path


def download(url, tmp_dir, hook, direct=False, title="video.mp4", referer=None):
    if direct:
        return direct_download(url, tmp_dir, title, referer)
    opts = ytdlp_base_opts()
    opts.update({
        "format": FORMAT,
        "outtmpl": os.path.join(tmp_dir, "%(id)s.%(ext)s"),
        "progress_hooks": [hook],
    })
    if shutil.which("aria2c"):
        opts["external_downloader"] = {"default": "aria2c"}
        opts["external_downloader_args"] = {
            "aria2c": ["-x16", "-s16", "-k1M", "--file-allocation=none", "--auto-save-interval=1", "--disable-ipv6=true"]
        }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = [
        os.path.join(tmp_dir, f)
        for f in os.listdir(tmp_dir)
        if not f.endswith((".aria2", ".part", ".ytdl"))
    ]
    if not files:
        raise RuntimeError("لم يتم العثور على الملف بعد التنزيل.")
    return max(files, key=os.path.getsize)


def kill_by_path(path):
    """بيوقف أي برنامج (زي aria2c) شغال على المجلد ده. بيشتغل على أندرويد/لينكس وويندوز."""
    try:
        if os.name == "nt":
            safe = path.replace("'", "''")
            ps = (
                "Get-CimInstance Win32_Process | Where-Object { "
                f"$_.CommandLine -like '*{safe}*' -and $_.ProcessId -ne $PID }} | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
            )
            subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, timeout=30)
        else:
            subprocess.run(["pkill", "-f", path], capture_output=True)
    except Exception:
        pass


def aria_progress(ctl_path):
    """بيقرا ملف المتابعة بتاع aria2 (.aria2) ويرجّع الحجم اللي اتحمّل فعلاً، أو None لو مقدرش."""
    try:
        with open(ctl_path, "rb") as f:
            data = f.read()
        pos = 6  # النسخة + الامتداد
        (hlen,) = struct.unpack(">I", data[pos:pos + 4])
        pos += 4 + hlen
        (plen,) = struct.unpack(">I", data[pos:pos + 4])
        pos += 4
        (total,) = struct.unpack(">Q", data[pos:pos + 8])
        pos += 16  # الحجم الكلي + حجم الرفع
        (blen,) = struct.unpack(">I", data[pos:pos + 4])
        pos += 4
        bitfield = data[pos:pos + blen]
        pos += blen
        if plen <= 0 or total <= 0:
            return None
        pieces = (total + plen - 1) // plen
        if blen != (pieces + 7) // 8 or len(bitfield) != blen:
            return None
        done = 0
        for i in range(pieces):
            if bitfield[i >> 3] & (0x80 >> (i & 7)):
                done += plen if i < pieces - 1 else total - plen * (pieces - 1)
        # القطع اللي لسه بتتحمّل (بتتحسب بالبلوكات 16 كيلو)
        try:
            (n,) = struct.unpack(">I", data[pos:pos + 4])
            pos += 4
            for _ in range(n):
                _idx, length, bl = struct.unpack(">III", data[pos:pos + 12])
                pos += 12
                bits = data[pos:pos + bl]
                pos += bl
                blocks = sum(bin(b).count("1") for b in bits)
                done += min(blocks * 16384, length)
        except Exception:
            pass
        return min(done, total)
    except Exception:
        return None


def dir_bytes(tmp_dir):
    """حجم اللي اتنزّل فعلاً (بيتجاهل المساحات الفاضية) عشان شريط التقدم."""
    total = 0
    try:
        for f in os.listdir(tmp_dir):
            if f.endswith(".aria2"):
                continue
            path = os.path.join(tmp_dir, f)
            st = os.stat(path)
            blocks = getattr(st, "st_blocks", 0)  # مش موجودة على ويندوز
            if blocks:
                total += blocks * 512
                continue
            # ويندوز: الحجم الظاهري مش دقيق مع aria2، فنقرا ملف المتابعة بتاعه
            real = aria_progress(path + ".aria2")
            total += real if real is not None else st.st_size
    except Exception:
        pass
    return total


async def monitor_download(msg, job, tmp_dir, kb):
    """بيتابع حجم الملف كل كام ثانية ويحدّث الرسالة، ويوقف aria2 لو اتضغط إلغاء."""
    title = job["title"]
    last_bytes, last_t = 0, time.time()
    while True:
        await asyncio.sleep(UPDATE_EVERY)
        if job["cancel"]:
            kill_by_path(tmp_dir)
            return
        done = dir_bytes(tmp_dir)
        now = time.time()
        speed = (done - last_bytes) / (now - last_t) if now > last_t else 0
        last_bytes, last_t = done, now
        total = job["size"]
        if total and done > total:
            done = total
        await safe_edit(msg, download_text(title, done, total, speed, job.get("kind_ar", "فيديو")), kb)


# ============================== ffprobe / ffmpeg ==============================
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
        duration = int(float((data.get("format") or {}).get("duration") or 0))
    except Exception:
        pass
    return duration, width, height


def make_thumb(path, duration, out_path):
    try:
        t = 3 if duration > 10 else 0
        subprocess.run(
            [
                "ffmpeg", "-y", "-ss", str(t), "-i", path,
                "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "5", out_path,
            ],
            capture_output=True, timeout=60,
        )
        if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return out_path
    except Exception:
        pass
    return None


# ============================== Dailymotion / VK (اختيار الجودات) ==============================
QUALITY_SITES = (
    # فيديو
    "youtube.com", "youtu.be", "ok.ru", "streamable.com", "twitch.tv", "dailymotion.com", "dai.ly",
    # تواصل اجتماعي
    "9gag.com", "bsky.app", "facebook.com", "fb.watch", "fb.com", "imgur.com", "instagram.com",
    "pinterest.com", "pin.it", "snapchat.com", "tiktok.com", "vk.com", "vk.ru", "vkvideo.ru",
    "x.com", "twitter.com",
    # موسيقى
    "bandcamp.com", "soundcloud.com",
)


def is_quality_site(url):
    try:
        host = urllib.parse.urlparse(url).netloc.lower().split(":")[0]
    except Exception:
        return False
    return any(host == d or host.endswith("." + d) for d in QUALITY_SITES)


def is_hls_url(url):
    """رابط HLS (m3u8)؟"""
    return bool(re.search(r"\.m3u8(?:$|[?#&])", url, re.I))


def referer_headers(referer):
    """هيدرز الطلب لو الرابط محتاج Referer (شائع في روابط m3u8)."""
    if not referer:
        return {}
    parts = urllib.parse.urlparse(referer)
    headers = {"User-Agent": BROWSER_UA, "Referer": referer}
    if parts.scheme and parts.netloc:
        headers["Origin"] = f"{parts.scheme}://{parts.netloc}"
    return headers


def impersonation_available():
    """curl_cffi متنزّلة؟ (بتخلّي yt-dlp يتعامل كأنه متصفح حقيقي عشان يعدّي حماية Cloudflare)"""
    try:
        import curl_cffi  # noqa: F401
        from yt_dlp.networking.impersonate import ImpersonateTarget  # noqa: F401
        return True
    except Exception:
        return False


CLOUDFLARE_HELP = (
    "الموقع ده محمي بـ Cloudflare (حماية ضد البوتات). لتجاوزها لازم مكتبة curl_cffi:\n"
    "على اللابتوب: py -3.12 -m pip install -U curl_cffi ثم أعد تشغيل البوت.\n"
    "على الموبايل (Termux) غالباً مش بتتثبّت."
)


def quality_opts(referer=None, impersonate=False):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "nocheckcertificate": True,
    }
    # يوتيوب محتاج Node.js عشان yt-dlp يفك التشفير (لو متنزّل على الجهاز)
    if shutil.which("node"):
        opts["js_runtimes"] = {"node": {}}
    if referer:
        opts["http_headers"] = referer_headers(referer)
    if impersonate and impersonation_available():
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts["impersonate"] = ImpersonateTarget.from_str("chrome")
        opts["extractor_args"] = {"generic": {"impersonate": [""]}}
    return opts


def guess_referers(url):
    """لو السيرفر رفض بـ 403 ومفيش Referer، بنجرّب نفترض إنه الموقع نفسه."""
    host = _host(url)
    parts = host.split(".")
    refs = []
    if len(parts) > 2:
        refs.append("https://" + ".".join(parts[-2:]) + "/")
    refs.append(f"https://{host}/")
    return list(dict.fromkeys(refs))


def _extract_q(url, referer, impersonate):
    with yt_dlp.YoutubeDL(quality_opts(referer, impersonate)) as ydl:
        return ydl.extract_info(url, download=False)


def fetch_info_q(url, referer=None):
    can_imp = impersonation_available()
    info, used_ref, imp = None, referer, False
    try:
        info = _extract_q(url, referer, False)
    except Exception as first:
        msg = str(first)
        if not ("anti-bot" in msg or "Cloudflare" in msg or "HTTP Error 403" in msg):
            raise
        # السيرفر رافض: نجرّب بتقليد متصفح، وبعدين بتخمين Referer
        plan = []
        if can_imp:
            plan.append((referer, True))
        if not referer:
            plan += [(r, can_imp) for r in guess_referers(url)]
        last = None
        for r, im in plan:
            try:
                info = _extract_q(url, r, im)
                used_ref, imp = r, im
                break
            except Exception as e2:
                last = e2
        if info is None:
            if not can_imp and ("anti-bot" in msg or "Cloudflare" in msg):
                raise RuntimeError(CLOUDFLARE_HELP)
            raise (last or first)
    if info.get("entries"):
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise RuntimeError("مفيش فيديو في الرابط ده.")
        info = entries[0]
    if info.get("is_live"):
        raise RuntimeError("ده بث مباشر (Live) ومش مدعوم. ابعت رابط فيديو مسجّل.")
    if imp:
        info["_impersonate"] = True
    if used_ref and used_ref != referer:
        info["_referer"] = used_ref
    return info


def q_download_text(title, label, kind_ar, done, total, speed):
    p = (done / total * 100) if total else 0
    speed_txt = f"{human_size(speed)}/s" if speed else "..."
    eta = (total - done) / speed if (total and speed and total > done) else None
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title, label)
        + f"{DOWNLOAD_CUSTOM_EMOJI} <b>جاري تحميل {kind_ar}...</b>\n"
        + "🚀 <i>نمط الصاروخ</i>\n\n"
        + f"{rocket_bar(p)}  <b>{p:.1f}%</b>\n"
        + f"📊 الحجم: {ltr((human_size(done) if done else '0 B') + ' / ' + human_size(total))}\n"
        + f"🚀 السرعة: {ltr(speed_txt)}\n"
        + f"⏳ المتبقي: {eta_txt}"
    )


def q_upload_text(title, label, kind_ar, done, total, speed, eta):
    p = (done / total * 100) if total else 0
    speed_txt = f"{human_size(speed)}/s" if speed else "..."
    eta_txt = human_time(eta) if eta is not None else "..."
    return (
        header(title, label)
        + f"📤 <b>جاري رفع {kind_ar} إلى تيليجرام...</b>\n\n"
        + f"{upload_bar(p)}  <b>{p:.0f}%</b>\n"
        + f"💾 المرفوع: {ltr((human_size(done) if done else '0 B') + ' / ' + human_size(total))}\n"
        + f"🚀 السرعة: {ltr(speed_txt)}\n"
        + f"⏳ المتبقي: {eta_txt}"
    )


def fsize(f, duration):
    size = f.get("filesize") or f.get("filesize_approx")
    if size:
        return int(size)
    tbr = f.get("tbr")
    if tbr and duration:
        return int(tbr * 1000 / 8 * duration)
    return None


def build_options(info):
    """بيطلّع قايمة الجودات (فيديو وصوت) مع الأحجام التقريبية."""
    formats = info.get("formats") or []
    duration = info.get("duration") or 0

    audio_only = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    video_only = [
        f for f in formats
        if f.get("acodec") == "none" and f.get("vcodec") != "none" and f.get("height")
    ]
    combined = [
        f for f in formats
        if f.get("vcodec") != "none" and f.get("acodec") != "none" and f.get("height")
    ]

    # أحسن صوت للدمج مع الفيديو (m4a أفضل للدمج في mp4)
    best_audio = None
    if audio_only:
        best_audio = max(
            audio_only, key=lambda f: (f.get("ext") == "m4a", f.get("abr") or f.get("tbr") or 0)
        )

    # أحسن فورمات لكل جودة (بنفضّل H.264 / mp4 عشان يشتغل في تيليجرام)
    by_q = {}
    for f in video_only + combined:
        w, h = f.get("width"), f.get("height")
        q = min(w, h) if w and h else h
        if not q or q > MAX_QUALITY:
            continue
        vc = f.get("vcodec") or ""
        pref = (
            1 if vc.startswith(("avc1", "h264")) else 0,
            1 if f.get("ext") == "mp4" else 0,
            f.get("tbr") or 0,
        )
        cur = by_q.get(q)
        if cur is None or pref > cur[0]:
            by_q[q] = (pref, f)

    options = []
    for q in sorted(by_q, reverse=True):
        f = by_q[q][1]
        size = fsize(f, duration)
        if f.get("acodec") == "none" and best_audio:
            fmt = f"{f['format_id']}+{best_audio['format_id']}"
            a_size = fsize(best_audio, duration)
            size = (size or 0) + (a_size or 0) or None
        else:
            fmt = f["format_id"]
        options.append({"kind": "video", "label": f"{q}p", "fmt": fmt, "size": size})


    # الصوت: أعلى جودة، وسط، أقل جودة (بحد أقصى 3)
    by_abr = {}
    for f in audio_only:
        abr = f.get("abr") or f.get("tbr")
        if not abr:
            continue
        key = round(abr)
        size = fsize(f, duration)
        cur = by_abr.get(key)
        if cur is None or (size or 0) > (cur[1] or 0):
            by_abr[key] = (f, size)
    abrs = sorted(by_abr, reverse=True)
    if len(abrs) > 3:
        abrs = [abrs[0], abrs[len(abrs) // 2], abrs[-1]]
    for key in abrs:
        f, size = by_abr[key]
        options.append(
            {"kind": "audio", "label": f"{key} kbps", "fmt": f["format_id"], "size": size, "abr": key}
        )
    # لو مفيش جودات واضحة (بعض المنصات) نعرض خيار واحد "الأفضل"
    if not options and formats:
        options.append({"kind": "video", "label": "الأفضل", "fmt": "bv*+ba/b", "size": info.get("filesize") or info.get("filesize_approx")})
    return options


def download_one(url, opt, out_dir, hook, referer=None, impersonate=False):
    opts = quality_opts(referer, impersonate)
    opts.update(
        {
            "format": opt["fmt"],
            "outtmpl": os.path.join(out_dir, "%(id)s.%(ext)s"),
            "progress_hooks": [hook],
            "concurrent_fragment_downloads": 4,
        }
    )
    if opt["kind"] == "video":
        opts["merge_output_format"] = "mp4"
    else:
        quality = str(min(max(int(opt.get("abr") or 192), 64), 320))
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality}
        ]
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = [
        os.path.join(out_dir, f)
        for f in os.listdir(out_dir)
        if not f.endswith((".part", ".ytdl", ".temp"))
    ]
    if not files:
        raise RuntimeError("لم يتم العثور على الملف بعد التنزيل.")
    return max(files, key=os.path.getsize)


def list_text(job):
    lines = [f"<b>{html.escape(job['title'])}</b>"]
    if job.get("duration"):
        lines.append(f"⏱️ {fmt_duration(job['duration'])}")
    lines.append("")
    lines.append("<b>الجودات والأحجام المتاحة:</b>")
    for o in job["options"]:
        icon = "🎬" if o["kind"] == "video" else "🎵"
        if o["size"]:
            size = ("≈ " if o["kind"] == "video" else "") + human_size(o["size"])
        else:
            size = "حجم غير معروف"
        lines.append(f"{icon} {o['label']} — {size}")
    lines.append("")
    lines.append("<b>اضغط على الجودات لتحديدها (يمكنك اختيار أكثر من جودة)، ثم اضغط زر التحميل:</b>")
    return "\n".join(lines)


def build_kb(job_id, job):
    rows, row = [], []
    for i, o in enumerate(job["options"]):
        icon = "🎬" if o["kind"] == "video" else "🎵"
        chosen = i in job["selected"]
        mark = "✅" if chosen else icon
        row.append(btn(f"{mark} {o['label']}", f"q:{job_id}:{i}", "success" if chosen else None))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([btn(f"⬇️ تحميل الجودات المحددة ({len(job['selected'])})", f"go:{job_id}", "success")])
    rows.append([btn("❌ إلغاء", f"x:{job_id}", "danger")])
    return rows



# ============================== حلول بديلة (تيك توك / إنستجرام) ==============================
# لو yt-dlp فشل في تيك توك (مثلاً منشور "حساس" وبيطلب تسجيل دخول) بنجرّب خدمة TikWM.
# الخدمة دي تبع طرف تالت: الرابط بيتبعت ليها. لو مش عايز كده خلّيها False.
USE_TIKWM = True


def fetch_json(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
        return json.loads(r.read().decode("utf-8", "ignore"))


def tikwm_media(url):
    api = "https://www.tikwm.com/api/?" + urllib.parse.urlencode({"url": url, "hd": 1})
    resp = fetch_json(api)
    if resp.get("code") != 0 or not resp.get("data"):
        raise RuntimeError(resp.get("msg") or "TikWM ماقدرش يجيب المنشور ده")
    d = resp["data"]
    title = (d.get("title") or d.get("id") or "tiktok").strip()[:80] or "tiktok"

    def absolute(u):
        return ("https://www.tikwm.com" + u) if u and u.startswith("/") else u

    images = [absolute(u) for u in (d.get("images") or []) if u]
    if images:
        items = []
        for u in images:
            ext = os.path.splitext(urllib.parse.urlparse(u).path)[1].lower()
            items.append({"url": u, "ext": ext if ext in IMAGE_EXTS else ".jpg"})
        return {"kind": "images", "title": title, "items": items}
    video = absolute(d.get("hdplay") or d.get("play"))
    if not video:
        raise RuntimeError("TikWM مرجّعش رابط فيديو")
    size = d.get("hd_size") if d.get("hdplay") else d.get("size")
    return {"kind": "video", "title": title, "items": [{"url": video, "ext": ".mp4", "size": size or None}]}


def instagram_images(url):
    """منشورات الصور في إنستجرام (العامة بس): بنقرا صفحة الـ embed ونطلّع روابط الصور."""
    m = re.search(r"instagram\.com/(?:[^/]+/)?(?:p|tv|reel)/([A-Za-z0-9_-]+)", url)
    if not m:
        raise RuntimeError("مش قادر أقرا رابط إنستجرام ده")
    page = fetch_html(f"https://www.instagram.com/p/{m.group(1)}/embed/captioned/")
    urls = []
    for raw in re.findall(r'"display_url"\s*:\s*"(https:[^"]+)"', page):
        try:
            u = json.loads('"' + raw + '"')
        except ValueError:
            continue
        if u not in urls:
            urls.append(u)
    if not urls:
        for raw in re.findall(r'class="EmbeddedMediaImage"[^>]*\ssrc="([^"]+)"', page):
            u = html.unescape(raw)
            if u not in urls:
                urls.append(u)
    if not urls:
        raise RuntimeError("المنشور ده مش عام أو إنستجرام مدّاش الصور")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("img_index")
    if q and q[0].isdigit() and 1 <= int(q[0]) <= len(urls):
        urls = [urls[int(q[0]) - 1]]   # الرابط بيحدد صورة معيّنة
    return {
        "kind": "images",
        "title": f"instagram_{m.group(1)}",
        "items": [{"url": u, "ext": ".jpg"} for u in urls],
    }


def fallback_media(url, error_text=""):
    """بيجرّب طرق بديلة لما yt-dlp يفشل. بيرجّع وصف الوسائط أو None."""
    host = _host(url)
    path = urllib.parse.urlparse(url).path
    if USE_TIKWM and _host_is(host, "tiktok.com"):
        return tikwm_media(url)
    if _host_is(host, "instagram.com") and re.search(r"/(p|tv)/", path) and "No video formats" in error_text:
        return instagram_images(url)
    return None


def fetch_file(url, path, referer=None, limit=100 * 1024 * 1024):
    headers = {"User-Agent": BROWSER_UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=40, context=SSL_CTX) as r, open(path, "wb") as f:
        total = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise RuntimeError("الصورة كبيرة زيادة")
            f.write(chunk)


def looks_like_image(path):
    try:
        head = open(path, "rb").read(16)
    except OSError:
        return False
    return (
        head.startswith(b"\xff\xd8\xff") or head.startswith(b"\x89PNG") or head.startswith(b"GIF8")
        or (head[:4] == b"RIFF" and head[8:12] == b"WEBP") or head.startswith(b"BM")
    )


async def present_media(status, message, url, media):
    """بيعرض نتيجة الحل البديل بنفس شاشة الاختيار (فيديو واحد / صورة / مجموعة صور)."""
    items = media["items"]
    title = media["title"]
    if media["kind"] == "images" and len(items) > 1:
        info = {"title": title, "size": None, "direct": True, "items": items}
    else:
        it = items[0]
        info = {
            "title": title + it["ext"], "size": it.get("size"), "direct": True,
            "download_url": it["url"], "referer": it.get("referer"),
        }
    await present_choice(status, message, url, info)


async def run_items_job(client, msg, job_id, job):
    items, title = job["items"], job["title"]
    n = len(items)
    cancel_kb = [[btn("❌ إلغاء التحميل", f"cancel:{job_id}", "danger")]]
    tmp_dir = tempfile.mkdtemp(prefix="img_")
    try:
        for i, it in enumerate(items, 1):
            if job["cancel"]:
                raise Cancelled()
            pct = (i - 1) / n * 100
            await safe_edit(
                msg,
                header(title) + f"{DOWNLOAD_CUSTOM_EMOJI} <b>جاري تحميل الصور ({i}/{n})...</b>\n\n{rocket_bar(pct)}  <b>{pct:.0f}%</b>",
                cancel_kb,
            )
            ext = it.get("ext") or ".jpg"
            path = os.path.join(tmp_dir, f"{i}{ext}")
            await asyncio.to_thread(fetch_file, it["url"], path, it.get("referer"))
            if job["cancel"]:
                raise Cancelled()
            if not looks_like_image(path):
                raise RuntimeError("الرابط ماجابش صورة (ممكن يكون انتهى أو محتاج تسجيل دخول).")
            caption = f"<b>{html.escape(title[:150])}</b>" + (f"  ({i}/{n})" if n > 1 else "")
            if ext != ".gif" and os.path.getsize(path) <= 10 * 1024 * 1024:
                try:
                    await client.send_photo(chat_id=msg.chat.id, photo=path, caption=caption)
                    continue
                except Exception:
                    pass  # الصورة مش مناسبة كصورة: هنبعتها كملف
            await client.send_document(
                chat_id=msg.chat.id, document=path, caption=caption, file_name=f"{title[:60]}_{i}{ext}"
            )
        await delete_status(msg)
    except Cancelled:
        await safe_edit(msg, "❌ <b>تم الإلغاء.</b>")
    except Exception as e:
        err = html.escape(str(e))[:3000]
        await safe_edit(msg, f"❌ <b>حدث خطأ أثناء المعالجة:</b>\n<code>{err}</code>")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        JOBS.pop(job_id, None)


async def handle_quality_link(message, url, referer=None):
    now = time.time()
    for jid in [j for j, v in JOBS.items() if now - v.get("created", now) > JOB_TTL]:
        JOBS.pop(jid, None)

    status = await message.reply_text("⏳ <b>جارِ جلب الجودات المتاحة...</b>", quote=True)

    try:
        info = await asyncio.to_thread(fetch_info_q, url, referer)
        options = build_options(info)
    except Exception as e:
        try:
            media = await asyncio.to_thread(fallback_media, url, str(e))
        except Exception:
            media = None
        if media:
            await present_media(status, message, url, media)
            return
        err = html.escape(str(e))[:3000]
        await status.edit_text(f"❌ <b>تعذّر قراءة الرابط:</b>\n<code>{err}</code>")
        return

    if not options:
        await status.edit_text("❌ <b>ماقدرتش ألاقي جودات متاحة للرابط ده.</b>")
        return

    job_id = uuid.uuid4().hex[:10]
    job = {
        "url": url,
        "title": info.get("title") or "video",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration"),
        "options": options,
        "referer": info.get("_referer") or referer,
        "impersonate": bool(info.get("_impersonate")),
        "selected": set(),
        "user_id": message.from_user.id,
        "cancel": False,
        "started": False,
        "created": now,
    }
    JOBS[job_id] = job
    await edit_with_buttons(status, list_text(job), build_kb(job_id, job))


@app.on_callback_query(filters.regex(r"^(q|go|x):"))
async def on_quality_button(client, cq):
    parts = cq.data.split(":")
    action, job_id = parts[0], parts[1]
    job = JOBS.get(job_id)

    if not job:
        await cq.answer("انتهت صلاحية الطلب، ابعت الرابط تاني.", show_alert=True)
        return
    if cq.from_user.id != job["user_id"]:
        await cq.answer("ده مش طلبك.", show_alert=True)
        return

    if action == "q":
        if job["started"]:
            await cq.answer("التحميل بدأ بالفعل.")
            return
        idx = int(parts[2])
        if idx in job["selected"]:
            job["selected"].discard(idx)
        else:
            job["selected"].add(idx)
        try:
            await edit_markup(cq.message, build_kb(job_id, job))
        except Exception:
            pass
        await cq.answer()
        return

    if action == "x":
        job["cancel"] = True
        if not job["started"]:
            JOBS.pop(job_id, None)
            await safe_edit(cq.message, "❌ <b>تم الإلغاء.</b>")
        await cq.answer("جارِ الإلغاء...")
        return

    # action == "go"
    if job["started"]:
        await cq.answer("التحميل بدأ بالفعل.")
        return
    if not job["selected"]:
        await cq.answer("اختار جودة واحدة على الأقل.", show_alert=True)
        return
    job["started"] = True
    await cq.answer()
    asyncio.create_task(q_run_job(client, cq.message, job_id, job))


async def q_process_one(client, msg, job, opt, idx, n, work_dir, loop, cancel_kb):
    title = job["title"]
    icon = "🎬" if opt["kind"] == "video" else "🎵"
    label = f"{icon} {opt['label']}  ({idx}/{n})"
    kind_ar = "فيديو" if opt["kind"] == "video" else "صوت"
    os.makedirs(work_dir, exist_ok=True)

    await safe_edit(msg, q_download_text(title, label, kind_ar, 0, opt["size"], None), cancel_kb)

    state = {"last": 0, "files": {}}

    def hook(d):
        if job["cancel"]:
            raise Cancelled()
        state["files"][d.get("filename") or ""] = d.get("downloaded_bytes") or 0
        if d.get("status") != "downloading":
            return
        now = time.time()
        if now - state["last"] < UPDATE_EVERY:
            return
        state["last"] = now
        done = sum(state["files"].values())
        total = opt["size"] or d.get("total_bytes") or d.get("total_bytes_estimate")
        if total and done > total:
            done = total
        text = q_download_text(title, label, kind_ar, done, total, d.get("speed"))
        asyncio.run_coroutine_threadsafe(safe_edit(msg, text, cancel_kb), loop)

    path = await asyncio.to_thread(
        download_one, job["url"], opt, work_dir, hook, job.get("referer"), job.get("impersonate", False)
    )
    if job["cancel"]:
        raise Cancelled()

    real_size = os.path.getsize(path)
    if real_size > MAX_FILE_SIZE:
        return "too_big"

    up = {"start": time.time(), "last": 0}

    async def upload_progress(current, total):
        if job["cancel"]:
            client.stop_transmission()
        now = time.time()
        if now - up["last"] < UPDATE_EVERY and current < total:
            return
        up["last"] = now
        elapsed = now - up["start"]
        speed = current / elapsed if elapsed > 0 else 0
        eta = (total - current) / speed if speed else None
        await safe_edit(msg, q_upload_text(title, label, kind_ar, current, total, speed, eta), cancel_kb)

    await safe_edit(msg, q_upload_text(title, label, kind_ar, 0, real_size, None, None), cancel_kb)

    short = title[:150]
    safe_name = re.sub(r'[\\/:*?"<>|]', "_", title[:100]).strip() or "video"
    caption = f"<b>{html.escape(short)}</b>\n{icon} {html.escape(opt['label'])}"

    if opt["kind"] == "audio":
        duration, _, _ = await asyncio.to_thread(probe, path)
        sent = await client.send_audio(
            chat_id=msg.chat.id,
            audio=path,
            caption=caption,
            title=short,
            performer=job.get("uploader") or None,
            duration=duration,
            file_name=f"{safe_name}.mp3",
            progress=upload_progress,
        )
    else:
        duration, width, height = await asyncio.to_thread(probe, path)
        thumb = await asyncio.to_thread(
            make_thumb, path, duration, os.path.join(work_dir, "thumb.jpg")
        )
        if path.lower().endswith((".mp4", ".mov", ".m4v")):
            sent = await client.send_video(
                chat_id=msg.chat.id,
                video=path,
                caption=caption,
                duration=duration,
                width=width,
                height=height,
                thumb=thumb,
                file_name=f"{safe_name}.mp4",
                supports_streaming=True,
                progress=upload_progress,
            )
        else:
            sent = await client.send_document(
                chat_id=msg.chat.id,
                document=path,
                caption=caption,
                thumb=thumb,
                progress=upload_progress,
            )

    if sent is None or job["cancel"]:
        raise Cancelled()
    return "ok"


async def q_run_job(client, msg, job_id, job):
    loop = asyncio.get_running_loop()
    tmp_root = tempfile.mkdtemp(prefix="q_")
    cancel_kb = [[btn("❌ إلغاء التحميل", f"x:{job_id}", "danger")]]
    chosen = [job["options"][i] for i in sorted(job["selected"])]
    n = len(chosen)
    skipped, errors = [], []

    try:
        for idx, opt in enumerate(chosen, 1):
            if job["cancel"]:
                raise Cancelled()
            work_dir = os.path.join(tmp_root, str(idx))
            try:
                if opt["size"] and opt["size"] > MAX_FILE_SIZE:
                    skipped.append(opt["label"])
                    continue
                result = await q_process_one(client, msg, job, opt, idx, n, work_dir, loop, cancel_kb)
                if result == "too_big":
                    skipped.append(opt["label"])
            except Cancelled:
                raise
            except Exception as e:
                if job["cancel"]:
                    raise Cancelled()
                errors.append((opt["label"], str(e)))
            finally:
                shutil.rmtree(work_dir, ignore_errors=True)

        try:
            await delete_status(msg)
        except Exception:
            pass

        notes = []
        if skipped:
            notes.append("⚠️ الجودات دي أكبر من 2 جيجا واتخطّيتها: " + "، ".join(skipped))
        for label, err in errors:
            notes.append(f"❌ فشل تحميل {label}:\n<code>{html.escape(err)[:500]}</code>")
        if notes:
            await client.send_message(msg.chat.id, "\n\n".join(notes))

    except Cancelled:
        await safe_edit(msg, "❌ <b>تم الإلغاء.</b>")
    except Exception as e:
        err = html.escape(str(e))[:3000]
        await safe_edit(msg, f"❌ <b>حدث خطأ أثناء المعالجة:</b>\n<code>{err}</code>")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
        JOBS.pop(job_id, None)


# ============================== الهاندلرز ==============================
# رسالة الترحيب اللي بتظهر لما حد يدوس /start. غيّر الكلام اللي بين العلامتين زي ما تحب.
# {name} هيتبدل باسم الشخص، فسيبها لو عايز الاسم يظهر.
WELCOME_TEXT = """👋 مرحباً ({name})

━━━━━━━━━━━━━━━

📥 أرسل أي رابط وسأحمله لك فوراً

👑 المميزات البوت :

🌐 مواقع افلام او مسلسلات

🌐 المنصات التنزيل سوشيال ميديال

⛓️‍💥 الروابط مباشره التحميل

🚀 تنزيل و رفع  الفيديو على البوت

🌐 متاح تنزيل الجودات متعدد فديو او موسيقي

📥 تنزيل الحجم لحد 2 جيجا

━━━━━━━━━━━━━━━

⛓️‍💥 يلا ابعت الرابط التنزيل  🚀

✅ المطور : http://t.me/Ahmed536Elsaka"""

# المواقع المدعومة (الاسم في الزرار ، الاسم في العنوان ، المواقع)
SITE_CATEGORIES = {
    "video": ("الفيديو 🎬", "🎬 الفيديو", ["OK.ru", "Streamable", "Twitch", "YouTube"]),
    "social": ("التواصل الاجتماعي 📱", "📱 التواصل الاجتماعي",
               ["9GAG", "Bluesky", "Facebook", "Imgur", "Instagram", "Pinterest", "Snapchat", "TikTok", "VK", "X"]),
    "files": ("الملفات والتخزين ☁️", "☁️ الملفات والتخزين",
              ["Direct file link", "Dropbox", "Google Drive", "MediaFire", "MEGA (قريباً)", "OneDrive", "Pixeldrain"]),
    "music": ("الموسيقى 🎵", "🎵 الموسيقى", ["Bandcamp", "SoundCloud"]),
}
SITES_MENU_TEXT = (
    "🌐 <b>المواقع المدعومة</b>\n"
    "أرسل الرابط كما هو، ولا تحتاج أي أمر.\n"
    "اختر قسماً:"
)


def welcome_rows():
    return [[btn("🌐 المواقع المدعومة", "sites:menu", "primary")]]


def sites_menu_rows():
    return [
        [btn(SITE_CATEGORIES["video"][0], "sites:cat:video", "primary"),
         btn(SITE_CATEGORIES["social"][0], "sites:cat:social", "primary")],
        [btn(SITE_CATEGORIES["files"][0], "sites:cat:files", "primary"),
         btn(SITE_CATEGORIES["music"][0], "sites:cat:music", "primary")],
        [btn("رجوع ◀️", "sites:home", "danger")],
    ]


def sites_category_text(key):
    _, title, names = SITE_CATEGORIES[key]
    lines = "\n".join(f"• {html.escape(n)}" for n in names)
    return f"<b>{title}</b>\n{SEP}\n\n{lines}\n\nأرسل الرابط كما هو."


@app.on_callback_query(filters.regex(r"^sites:"))
async def on_sites(client, cq):
    parts = cq.data.split(":")
    action = parts[1]
    msg = cq.message
    if action == "home":
        name = html.escape(cq.from_user.first_name or "")
        await edit_with_buttons(msg, WELCOME_TEXT.replace("{name}", name), welcome_rows())
    elif action == "menu":
        await edit_with_buttons(msg, SITES_MENU_TEXT, sites_menu_rows())
    elif action == "cat" and len(parts) == 3 and parts[2] in SITE_CATEGORIES:
        await edit_with_buttons(
            msg, sites_category_text(parts[2]), [[btn("رجوع ◀️", "sites:menu", "danger")]]
        )
    await cq.answer()


@app.on_message(filters.command("start") & filters.private)
async def start(client, message):
    name = html.escape(message.from_user.first_name or "")
    text = WELCOME_TEXT.replace("{name}", name)
    payload = {
        "chat_id": message.chat.id,
        "text": text,
        "parse_mode": "HTML",
        "link_preview_options": {"is_disabled": True},   # من غير كارت معاينة للرابط
        "reply_markup": {"inline_keyboard": welcome_rows()},
    }
    try:
        await asyncio.to_thread(tg_api, "sendMessage", payload)
    except Exception:
        await message.reply_text(text, reply_markup=plain_markup(welcome_rows()))


async def present_choice(status, message, url, info):
    """بيعرض رسالة المعلومات وزرار التحميل (فيديو / ملف / صورة / مجموعة صور)."""
    size = info.get("size")
    if size and size > MAX_FILE_SIZE:
        await status.edit_text(
            "❌ <b>حجم الملف أكبر من 2 جيجا!</b>\n"
            "تيليجرام لا يسمح للبوتات برفع ملفات بالحجم ده."
        )
        return

    items = info.get("items")
    ext = os.path.splitext(info["title"])[1].lower()
    is_file = bool(items) or (bool(info.get("direct")) and ext not in VIDEO_EXTS)   # ملف عادي (zip / pdf / صورة ...)
    is_image = bool(items) or (is_file and ext in IMAGE_EXTS)
    kind_ar = "الصور" if items else ("الصورة" if is_image else ("الملف" if is_file else "فيديو"))

    job_id = uuid.uuid4().hex[:10]
    JOBS[job_id] = {
        "url": info.get("download_url") or url,
        "title": info["title"],
        "size": size,
        "user_id": message.from_user.id,
        "cancel": False,
        "started": False,
        "direct": info.get("direct", False),
        "referer": info.get("referer"),
        "is_file": is_file,
        "is_image": is_image,
        "kind_ar": kind_ar,
        "items": items,
    }

    if items:
        label = f"🖼️ تحميل الصور ({len(items)})"
        text = (
            f"🖼️ <b>المنشور:</b> {html.escape(info['title'])}\n"
            f"{SEP}\n\n"
            f"🧩 <b>عدد الصور:</b> {len(items)}\n"
            "👇 <b>اضغط لبدء التنزيل:</b>"
        )
    elif is_file:
        icon = "🖼️" if is_image else "📄"
        label = ("🖼️ تحميل الصورة" if is_image else "📥 تحميل الملف") + f" ({ltr(human_size(size))})"
        text = (
            f"{icon} <b>الملف:</b> {html.escape(info['title'])}\n"
            f"{SEP}\n\n"
            f"📊 <b>الحجم الكلي:</b> {ltr(human_size(size))}\n"
            f"🧩 <b>النوع:</b> {ltr(ext.lstrip('.').upper() or 'غير معروف')}\n"
            "👇 <b>اضغط لبدء التنزيل:</b>"
        )
    else:
        label = f"🎬 تحميل الفيديو ({ltr(human_size(size))})"
        text = (
            f"🎬 <b>الملف:</b> {html.escape(info['title'])}\n"
            f"{SEP}\n\n"
            f"📊 <b>الحجم الكلي:</b> {ltr(human_size(size))}\n"
            f"⚙️ <b>الجودة:</b> {ltr(quality_text(info, info['title']))}\n"
            "👇 <b>اختر الصيغة لبدء التنزيل:</b>"
        )
    kb = [
        [btn(label, f"dl:{job_id}", "primary")],
        [btn("❌ إلغاء", f"cancel:{job_id}", "danger")],
    ]
    await edit_with_buttons(status, text, kb)


@app.on_message(filters.text & filters.private & filters.incoming & ~filters.command(["start"]))
async def on_link(client, message):
    if getattr(message, "outgoing", False) is True:
        return  # رسالة البوت نفسه (زي رسالة الترحيب) مش رابط من مستخدم
    urls = re.findall(r"https?://\S+", message.text or "")
    if not urls:
        return  # مفيش رابط: نتجاهل الرسالة من غير أي رد
    url = urls[0]

    # روابط المنصات (يوتيوب / تيك توك / ...) وروابط HLS (m3u8) بتعرض قايمة جودات تختار منها
    if is_hls_url(url):
        # رابط تاني بعد الأول (اختياري) بيتستخدم كـ Referer
        await handle_quality_link(message, url, urls[1] if len(urls) > 1 else None)
        return
    if is_quality_site(url):
        await handle_quality_link(message, url)
        return

    status = await message.reply_text("⏳ <b>جارِ التحقق من الرابط...</b>", quote=True)

    try:
        info = await asyncio.to_thread(fetch_info, url)
    except Exception as e:
        err = html.escape(str(e))[:3000]
        await status.edit_text(f"❌ <b>تعذّر قراءة الرابط:</b>\n<code>{err}</code>")
        return

    await present_choice(status, message, url, info)


@app.on_callback_query(filters.regex(r"^(dl|cancel):"))
async def on_button(client, cq):
    action, job_id = cq.data.split(":", 1)
    job = JOBS.get(job_id)

    if not job:
        await cq.answer("انتهت صلاحية الطلب.", show_alert=True)
        return
    if cq.from_user.id != job["user_id"]:
        await cq.answer("ده مش طلبك.", show_alert=True)
        return

    if action == "cancel":
        job["cancel"] = True
        if not job["started"]:
            JOBS.pop(job_id, None)
            await safe_edit(cq.message, "❌ <b>تم الإلغاء.</b>")
        await cq.answer("جارِ الإلغاء...")
        return

    if job["started"]:
        await cq.answer("العملية بدأت بالفعل.")
        return

    job["started"] = True
    await cq.answer()
    asyncio.create_task(run_job(client, cq.message, job_id, job))


async def run_job(client, msg, job_id, job):
    if job.get("items"):
        return await run_items_job(client, msg, job_id, job)
    loop = asyncio.get_running_loop()
    tmp_dir = tempfile.mkdtemp(prefix="dl_")
    title = job["title"]
    kind_ar = job.get("kind_ar", "فيديو")
    cancel_kb = [[btn("❌ إلغاء التحميل", f"cancel:{job_id}", "danger")]]

    try:
        await safe_edit(msg, download_text(title, 0, job["size"], None, kind_ar), cancel_kb)

        # ---------- التحميل ----------
        state = {"last": 0}

        def hook(d):
            if job["cancel"]:
                raise Cancelled()
            if d.get("status") != "downloading":
                return
            now = time.time()
            if now - state["last"] < UPDATE_EVERY:
                return
            state["last"] = now
            done = d.get("downloaded_bytes") or 0
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or job["size"]
            text = download_text(title, done, total, d.get("speed"), kind_ar)
            asyncio.run_coroutine_threadsafe(safe_edit(msg, text, cancel_kb), loop)

        monitor = asyncio.create_task(monitor_download(msg, job, tmp_dir, cancel_kb))
        try:
            path = await asyncio.to_thread(
                download, job["url"], tmp_dir, hook, job["direct"], title, job.get("referer")
            )
        finally:
            monitor.cancel()

        if job["cancel"]:
            raise Cancelled()

        real_size = os.path.getsize(path)
        if real_size > MAX_FILE_SIZE:
            await safe_edit(msg, "❌ <b>الملف المنزّل أكبر من 2 جيجا، مش هينفع يترفع.</b>")
            return

        # ---------- ملف عادي (مش فيديو): بيتبعت كصورة أو كملف ----------
        if job.get("is_file"):
            fup = {"start": time.time(), "last": 0}

            async def file_progress(current, total):
                if job["cancel"]:
                    client.stop_transmission()
                now = time.time()
                if now - fup["last"] < UPDATE_EVERY and current < total:
                    return
                fup["last"] = now
                elapsed = now - fup["start"]
                speed = current / elapsed if elapsed > 0 else 0
                eta = (total - current) / speed if speed else None
                await safe_edit(msg, upload_text(title, current, total, speed, eta, kind_ar), cancel_kb)

            await safe_edit(msg, upload_text(title, 0, real_size, None, None, kind_ar), cancel_kb)
            caption = f"<b>{html.escape(title)}</b>"
            sent = None
            ext = os.path.splitext(title)[1].lower()
            if job.get("is_image") and ext != ".gif" and real_size <= 10 * 1024 * 1024:
                try:
                    sent = await client.send_photo(
                        chat_id=msg.chat.id, photo=path, caption=caption, progress=file_progress
                    )
                except Exception:
                    if job["cancel"]:
                        raise
                    sent = None  # الصورة مش مناسبة كصورة: هنبعتها كملف
            if sent is None and not job["cancel"]:
                sent = await client.send_document(
                    chat_id=msg.chat.id, document=path, caption=caption,
                    file_name=title, progress=file_progress,
                )
            if sent is None or job["cancel"]:
                await safe_edit(msg, "❌ <b>تم إلغاء الرفع.</b>")
            else:
                await delete_status(msg)
            return

        # ---------- بيانات الفيديو والصورة المصغرة ----------
        duration, width, height = await asyncio.to_thread(probe, path)
        thumb = await asyncio.to_thread(
            make_thumb, path, duration, os.path.join(tmp_dir, "thumb.jpg")
        )

        # ---------- الرفع ----------
        up = {"start": time.time(), "last": 0}

        async def upload_progress(current, total):
            if job["cancel"]:
                client.stop_transmission()
            now = time.time()
            if now - up["last"] < UPDATE_EVERY and current < total:
                return
            up["last"] = now
            elapsed = now - up["start"]
            speed = current / elapsed if elapsed > 0 else 0
            eta = (total - current) / speed if speed else None
            await safe_edit(msg, upload_text(title, current, total, speed, eta), cancel_kb)

        await safe_edit(msg, upload_text(title, 0, real_size, None, None), cancel_kb)

        sent = await client.send_video(
            chat_id=msg.chat.id,
            video=path,
            caption=f"<b>{html.escape(title)}</b>",
            duration=duration,
            width=width,
            height=height,
            thumb=thumb,
            file_name=title,
            supports_streaming=True,
            progress=upload_progress,
        )

        if sent is None or job["cancel"]:
            await safe_edit(msg, "❌ <b>تم إلغاء الرفع.</b>")
        else:
            await delete_status(msg)

    except Cancelled:
        await safe_edit(msg, "❌ <b>تم إلغاء التحميل.</b>")
    except Exception as e:
        if job["cancel"]:
            await safe_edit(msg, "❌ <b>تم الإلغاء.</b>")
        else:
            err = html.escape(str(e))[:3000]
            await safe_edit(msg, f"❌ <b>حدث خطأ أثناء المعالجة:</b>\n<code>{err}</code>")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        JOBS.pop(job_id, None)


if __name__ == "__main__":
    print("Bot is running...")
    app.run()
