#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
بوت تحميل تيك توك — فيديو بدون علامة مائية أو صوت MP3.

بيشتغل من غير سيرفر: GitHub Actions بينادي الملف ده كل شوية، بيقرا الرسايل
الجديدة من تيليجرام، بيرد على اللينكات، وبيمسح رسايل الناس بعد ما يخلص منها.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
API = "https://api.telegram.org/bot%s/" % TOKEN
STATE_FILE = Path("state.json")
WORK = Path("/tmp/tt")
TIKWM = "https://www.tikwm.com/api/?url=%s&hd=0"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
URL_RE = re.compile(r"https?://(?:www\.|m\.|vm\.|vt\.)?tiktok\.com/\S+", re.I)
ID_RE = re.compile(r"/(?:video|photo|v)/(\d{8,25})")
MAX_UPLOAD = 49 * 1024 * 1024  # حد تيليجرام للرفع من البوت
MAX_PER_RUN = 6                # أقصى عدد رسايل في التشغيل الواحد
WELCOME = (
    "أهلاً 👋\n"
    "ابعتلي لينك فيديو تيك توك، وهسألك تحبه فيديو (MP4) من غير علامة مائية "
    "ولا الصوت بس (MP3)."
)
HINT = "ابعتلي لينك تيك توك وأنا أبعتهولك فيديو من غير علامة مائية أو صوت MP3 🎬"
BAD_LINK = "مش عارف أقرا اللينك ده 🤔 ابعت لينك فيديو تيك توك تاني."


def log(*args):
    print(*args, flush=True)


# ===== تيليجرام =====


def api(method, **params):
    """نداء عادي (JSON). بيرجع result أو None لو فشل."""
    data = json.dumps(params, ensure_ascii=False).encode("utf-8")
    for attempt in (1, 2, 3):
        req = urllib.request.Request(
            API + method, data=data, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                return json.loads(r.read().decode("utf-8")).get("result")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code == 429:
                wait = 3
                try:
                    wait = int(json.loads(body).get("parameters", {}).get("retry_after", 3))
                except Exception:
                    pass
                time.sleep(min(wait, 30))
                continue
            log("telegram %s failed: %s %s" % (method, e.code, body[:200]))
            return None
        except Exception as e:  # noqa: BLE001
            log("telegram %s error (try %d): %s" % (method, attempt, e))
            time.sleep(2)
    return None


def api_upload(method, fields, file_field, filename, content, mime):
    """رفع ملف حقيقي (multipart) — الفيديوهات والصوت."""
    boundary = "----ttbot" + uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        if value is None:
            continue
        chunks.append(
            (
                '--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n'
                % (boundary, name, value)
            ).encode("utf-8")
        )
    chunks.append(
        (
            '--%s\r\nContent-Disposition: form-data; name="%s"; filename="%s"\r\n'
            "Content-Type: %s\r\n\r\n" % (boundary, file_field, filename, mime)
        ).encode("utf-8")
    )
    chunks.append(content)
    chunks.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    body = b"".join(chunks)
    req = urllib.request.Request(
        API + method,
        data=body,
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary},
    )
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8")).get("result")
    except urllib.error.HTTPError as e:
        log(
            "telegram %s upload failed: %s %s"
            % (method, e.code, e.read().decode("utf-8", "replace")[:300])
        )
        return None
    except Exception as e:  # noqa: BLE001
        log("telegram %s upload error: %s" % (method, e))
        return None


def delete_message(chat_id, message_id):
    """بيمسح رسالة. لو فشل (أقدم من ٤٨ ساعة أو مفيش صلاحية) بيكمّل عادي."""
    if not message_id:
        return
    ok = api("deleteMessage", chat_id=chat_id, message_id=message_id)
    log("delete %s/%s -> %s" % (chat_id, message_id, "ok" if ok else "skipped"))


def say(chat_id, text):
    api("sendMessage", chat_id=chat_id, text=text, disable_web_page_preview=True)


# ===== تيك توك =====


def http_get(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def resolve_video_id(url):
    """بيطلع رقم الفيديو من اللينك، ولو اللينك قصير (vm/vt) بيتابع التحويل."""
    match = ID_RE.search(url)
    if match:
        return match.group(1)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            final = r.geturl()
            body = r.read(400000).decode("utf-8", "replace")
        match = ID_RE.search(final)
        if match:
            return match.group(1)
        for pattern in (r'"id":"(\d{8,25})"', r"video_id=(\d{8,25})", r'"aweme_id":"(\d{8,25})"'):
            match = re.search(pattern, body)
            if match:
                return match.group(1)
    except Exception as e:  # noqa: BLE001
        log("resolve failed for %s: %s" % (url, e))
    return None


def tiktok_info(video_id):
    """بيجيب بيانات الفيديو من tikwm (لينك الفيديو نفسه بدون علامة مائية)."""
    target = "https://www.tiktok.com/@i/video/%s" % video_id
    data = json.loads(http_get(TIKWM % urllib.parse.quote(target, safe=""), timeout=90))
    if data.get("code") != 0 or not data.get("data"):
        raise RuntimeError("tikwm: %s" % (data.get("msg") or "no data"))
    return data["data"]


def download(url, path):
    last = None
    for attempt in (1, 2):
        try:
            content = http_get(url, timeout=300)
            if len(content) < 10000:
                raise RuntimeError("file too small (%d bytes)" % len(content))
            path.write_bytes(content)
            return path
        except Exception as e:  # noqa: BLE001
            last = e
            log("download attempt %d failed: %s" % (attempt, e))
            time.sleep(3)
    raise RuntimeError("download failed: %s" % last)


def ffprobe(path):
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-show_entries",
                "stream=codec_type,codec_name,width,height:format=duration,size",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=60,
        ).stdout
        return json.loads(out or "{}")
    except Exception as e:  # noqa: BLE001
        log("ffprobe failed: %s" % e)
        return {}


def probe_video(path):
    """(codec, width, height, duration)"""
    info = ffprobe(path)
    codec, width, height, duration = "", 0, 0, 0
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video" and not codec:
            codec = stream.get("codec_name", "")
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
    try:
        duration = int(float(info.get("format", {}).get("duration") or 0))
    except Exception:
        duration = 0
    return codec, width, height, duration


def to_h264(src, dst):
    """تحويل لأي صيغة mp4 بتشتغل على كل التليفونات (h264 + aac)."""
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=900)
    return dst


def to_mp3(src, dst):
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
        "-vn", "-c:a", "libmp3lame", "-b:a", "192k", str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=600)
    return dst


def caption_for(info):
    title = re.sub(r"\s+", " ", (info.get("title") or "")).strip()
    author = (info.get("author") or {}).get("unique_id") or ""
    if len(title) > 160:
        title = title[:157] + "…"
    parts = [title] if title else []
    if author:
        parts.append("🎬 @%s" % author)
    return "\n".join(parts) or None


# ===== المعالجة =====


def send_video(chat_id, video_id):
    WORK.mkdir(parents=True, exist_ok=True)
    info = tiktok_info(video_id)
    source = info.get("play") or info.get("hdplay")
    if not source:
        raise RuntimeError("no play url")
    raw = download(source, WORK / ("%s_src.mp4" % video_id))
    size = raw.stat().st_size
    log("downloaded %s: %d bytes (play)" % (video_id, size))
    if size > MAX_UPLOAD and info.get("hdplay"):
        raw.unlink(missing_ok=True)
        raw = download(info["hdplay"], WORK / ("%s_hd.mp4" % video_id))
        size = raw.stat().st_size
        log("fallback hd: %d bytes" % size)

    codec, width, height, duration = probe_video(raw)
    final = raw
    if codec not in ("h264", "avc1") or size > MAX_UPLOAD:
        final = to_h264(raw, WORK / ("%s_h264.mp4" % video_id))
        codec, width, height, duration = probe_video(final)
        log("transcoded to h264: %d bytes" % final.stat().st_size)

    size = final.stat().st_size
    if size > MAX_UPLOAD:
        raise RuntimeError("video too big (%d MB)" % (size // (1024 * 1024)))

    result = api_upload(
        "sendVideo",
        {
            "chat_id": chat_id,
            "caption": caption_for(info),
            "duration": duration or None,
            "supports_streaming": "true",
        },
        "video",
        "%s.mp4" % video_id,
        final.read_bytes(),
        "video/mp4",
    )
    shutil.rmtree(WORK, ignore_errors=True)
    if not result:
        raise RuntimeError("sendVideo failed")
    log(
        "video sent: message_id=%s size=%s duration=%ss %sx%s"
        % (result.get("message_id"), size, duration, width, height)
    )
    return result


def send_audio(chat_id, video_id):
    WORK.mkdir(parents=True, exist_ok=True)
    info = tiktok_info(video_id)
    source = info.get("play") or info.get("hdplay")
    if not source:
        raise RuntimeError("no play url")
    raw = download(source, WORK / ("%s_src.mp4" % video_id))
    mp3 = to_mp3(raw, WORK / ("%s.mp3" % video_id))
    _, _, _, duration = probe_video(raw)
    mp3_bytes = mp3.read_bytes()
    mp3_size = len(mp3_bytes)
    result = api_upload(
        "sendAudio",
        {
            "chat_id": chat_id,
            "title": (re.sub(r"\s+", " ", (info.get("title") or "")).strip()[:60] or "TikTok audio"),
            "performer": (info.get("author") or {}).get("unique_id") or "TikTok",
            "duration": duration or None,
        },
        "audio",
        "%s.mp3" % video_id,
        mp3_bytes,
        "audio/mpeg",
    )
    shutil.rmtree(WORK, ignore_errors=True)
    if not result:
        raise RuntimeError("sendAudio failed")
    log("audio sent: message_id=%s size=%d" % (result.get("message_id"), mp3_size))
    return result


def handle_message(message):
    chat_id = message["chat"]["id"]
    message_id = message["message_id"]
    text = (message.get("text") or message.get("caption") or "").strip()
    urls = URL_RE.findall(text)

    if urls:
        video_id = resolve_video_id(urls[0])
        if not video_id:
            say(chat_id, BAD_LINK)
        else:
            keyboard = {
                "inline_keyboard": [
                    [
                        {"text": "🎬 فيديو (MP4)", "callback_data": "v:%s" % video_id},
                        {"text": "🎵 صوت (MP3)", "callback_data": "a:%s" % video_id},
                    ]
                ]
            }
            api(
                "sendMessage",
                chat_id=chat_id,
                text="تحب أبعتهولك إيه؟ 👇",
                reply_markup=keyboard,
            )
            log("prompted for %s in %s" % (video_id, chat_id))
    elif text.startswith("/start"):
        say(chat_id, WELCOME)
    elif text.startswith("/help"):
        say(chat_id, WELCOME)
    else:
        say(chat_id, HINT)

    # الشات يفضل نضيف: رسالة اليوزر بتتمسح بعد ما نخلص منها
    delete_message(chat_id, message_id)


def handle_callback(callback):
    api("answerCallbackQuery", callback_query_id=callback["id"])
    data = callback.get("data") or ""
    message = callback.get("message") or {}
    chat_id = (message.get("chat") or {}).get("id")
    prompt_id = message.get("message_id")
    kind, _, video_id = data.partition(":")
    if not chat_id or not video_id.isdigit() or kind not in ("v", "a"):
        return

    api(
        "editMessageText",
        chat_id=chat_id,
        message_id=prompt_id,
        text="ثانية واحدة، بنزّل الملف… ⏳",
    )
    api("sendChatAction", chat_id=chat_id, action="upload_video" if kind == "v" else "upload_voice")
    try:
        if kind == "v":
            send_video(chat_id, video_id)
        else:
            send_audio(chat_id, video_id)
        delete_message(chat_id, prompt_id)
    except Exception as e:  # noqa: BLE001
        log("processing %s %s failed: %s" % (kind, video_id, e))
        api(
            "editMessageText",
            chat_id=chat_id,
            message_id=prompt_id,
            text="معلش، التحميل فشل. جرّب تبعت اللينك تاني 🙏",
        )


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            log("state.json broken, starting fresh")
    return {"offset": 0}


def main():
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing")
    me = api("getMe")
    if not me:
        raise SystemExit("getMe failed — token wrong?")
    log("bot: @%s" % me.get("username"))

    state = load_state()
    changed = False
    updates = api(
        "getUpdates",
        offset=state.get("offset", 0),
        timeout=0,
        allowed_updates=["message", "callback_query"],
    ) or []

    if not state.get("offset"):
        # أول تشغيل: منعالجش الرسايل القديمة المتراكمة في تيليجرام، بنبدأ من آخر واحدة
        if updates:
            state["offset"] = updates[-1]["update_id"] + 1
            changed = True
        updates = []

    for update in updates[:MAX_PER_RUN]:
        state["offset"] = update["update_id"] + 1
        changed = True
        try:
            if update.get("message"):
                handle_message(update["message"])
            elif update.get("callback_query"):
                handle_callback(update["callback_query"])
        except Exception as e:  # noqa: BLE001
            log("update %s failed: %s" % (update.get("update_id"), e))

    # أي تحديثات زيادة في نفس التشغيل: بنقدّم الـoffset برضه عشان ما تتكررش
    if len(updates) > MAX_PER_RUN:
        state["offset"] = updates[-1]["update_id"] + 1
        changed = True

    log("processed %d updates" % len(updates))
    if changed:
        STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
