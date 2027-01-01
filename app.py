"""
आवाज़ स्टूडियो - narration studio on Partha's own Gemini API key.

Front end: index.html (Devanagari only, phone sized).
Back end: this file. The key stays in the environment, never in the page.

Run locally:      GEMINI_API_KEY=... APP_TOKEN=test python app.py
Run on Render:    gunicorn -w 1 -k gthread --threads 4 -t 900 app:app
Stub (no quota):  TTS_STUB=1 python app.py
"""

import base64
import json
import math
import os
import re
import struct
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import threading
import uuid
from array import array
from datetime import date, datetime, timedelta, timezone

from flask import Flask, Response, jsonify, request, send_from_directory

import lameenc

try:
    import imageio_ffmpeg
except Exception:  # pragma: no cover
    imageio_ffmpeg = None

APP_TOKEN = os.environ.get("APP_TOKEN", "")
API_HOST = "https://generativelanguage.googleapis.com"
API_VERSION = "v1beta"
MODEL = os.environ.get("MODEL", "gemini-3.8-flash-tts")
SAMPLE_MODEL = os.environ.get("SAMPLE_MODEL", "gemini-3.8-flash-lite-tts")
STUB = os.environ.get("TTS_STUB", "") == "1"
CHUNK_CHARS = int(os.environ.get("CHUNK_CHARS", "5000"))
GAP_SECONDS = float(os.environ.get("GAP_SECONDS", "21"))
DAILY_LIMIT = int(os.environ.get("DAILY_LIMIT", "10"))

app = Flask(__name__)


# ------------------------------------------------------------------- voices
# The 30 studio voices AI Studio lists. Names are transliterated so nothing on
# the page is in English; the real id is what goes to the API.
STUDIO_VOICES = [
    ("Zephyr", "ज़ेफिर"),
    ("Puck", "पक"),
    ("Charon", "कैरन"),
    ("Kore", "कोरे"),
    ("Fenrir", "फेनरिर"),
    ("Leda", "लेडा"),
    ("Orus", "ओरस"),
    ("Aoede", "एओडी"),
    ("Callirrhoe", "कैलिरो"),
    ("Autonoe", "ऑटोनो"),
    ("Enceladus", "एन्सेलाडस"),
    ("Iapetus", "आइएपीटस"),
    ("Umbriel", "अम्ब्रियल"),
    ("Algieba", "अल्जीबा"),
    ("Despina", "डेस्पिना"),
    ("Erinome", "एरिनोम"),
    ("Algenib", "अल्जेनिब"),
    ("Rasalgethi", "रसलगेथी"),
    ("Laomedeia", "लेओमेडिया"),
    ("Achernar", "एकरनार"),
    ("Alnilam", "अल्नीलम"),
    ("Schedar", "शेडार"),
    ("Gacrux", "गैक्रक्स"),
    ("Pulcherrima", "पल्केरिमा"),
    ("Achird", "अचीर्द"),
    ("Zubenelgenubi", "ज़ुबेनेलजेनुबी"),
    ("Vindemiatrix", "विन्डेमियाट्रिक्स"),
    ("Sadachbia", "सदाचबिया"),
    ("Sadaltager", "सदालटेगर"),
    ("Sulafat", "सुलाफत"),
]
VOICE_LABEL = dict(STUDIO_VOICES)
# The three he has already approved by ear, shown first.
APPROVED = {"Zephyr": "অসমীয়া ভয়ৰ কাহিনী", "Puck": "हिंदी डरावनी कहानी",
            "Algenib": "राशिफल"}

GENDER_HI = {"male": "पुरुष", "female": "महिला", "neutral": "न्यूट्रल"}
PITCH_HI = {"low": "नीची आवाज़", "medium": "मध्यम", "high": "ऊँची आवाज़"}

# One-line character of each voice, from Google's own voice list. Shown under the
# name so the list reads as voice cards, not a spreadsheet. (Hindi, English)
VOICE_DESC = {
    "Zephyr": ("चमकदार", "Bright"),
    "Puck": ("जोशीली", "Upbeat"),
    "Charon": ("जानकारी भरी", "Informative"),
    "Kore": ("दमदार", "Firm"),
    "Fenrir": ("उत्तेजित", "Excitable"),
    "Leda": ("जवान", "Youthful"),
    "Orus": ("दमदार", "Firm"),
    "Aoede": ("हल्की", "Breezy"),
    "Callirrhoe": ("सहज", "Easy-going"),
    "Autonoe": ("चमकदार", "Bright"),
    "Enceladus": ("फुसफुसी", "Breathy"),
    "Iapetus": ("साफ़", "Clear"),
    "Umbriel": ("सहज", "Easy-going"),
    "Algieba": ("मुलायम", "Smooth"),
    "Despina": ("मुलायम", "Smooth"),
    "Erinome": ("साफ़", "Clear"),
    "Algenib": ("भारी, खुरदरी", "Gravelly"),
    "Rasalgethi": ("जानकारी भरी", "Informative"),
    "Laomedeia": ("जोशीली", "Upbeat"),
    "Achernar": ("नरम", "Soft"),
    "Alnilam": ("दमदार", "Firm"),
    "Schedar": ("एक जैसी", "Even"),
    "Gacrux": ("पकी उम्र की", "Mature"),
    "Pulcherrima": ("सीधी", "Forward"),
    "Achird": ("दोस्ताना", "Friendly"),
    "Zubenelgenubi": ("बिना बनावट", "Casual"),
    "Vindemiatrix": ("कोमल", "Gentle"),
    "Sadachbia": ("ज़िंदादिल", "Lively"),
    "Sadaltager": ("जानकार", "Knowledgeable"),
    "Sulafat": ("गर्मजोश", "Warm"),
}

_voices_cache = {"at": 0.0, "data": None}


def voice_rows():
    """Studio voices, enriched with gender/pitch from the API when it answers."""
    if _voices_cache["data"] and time.time() - _voices_cache["at"] < 3600:
        return _voices_cache["data"]
    meta = {}
    try:
        req = urllib.request.Request(f"{API_HOST}/{API_VERSION}/voices?page_size=1000")
        req.add_header("x-goog-api-key", os.environ.get("GEMINI_API_KEY", ""))
        with urllib.request.urlopen(req, timeout=10) as r:
            for v in json.loads(r.read().decode()).get("voices", []):
                meta[(v.get("display_name") or "").lower()] = v
    except Exception:
        pass
    rows = []
    for vid, label in STUDIO_VOICES:
        m = meta.get(vid.lower(), {})
        hi_desc, en_desc = VOICE_DESC.get(vid, ("", ""))
        gender = GENDER_HI.get(m.get("gender"), "")
        rows.append({
            "id": vid,
            "label": label,
            "hint": " · ".join([b for b in (hi_desc, gender) if b]),
            "hint_en": " · ".join([b for b in (en_desc, {"male": "male", "female": "female"}.get(m.get("gender"), "")) if b]),
            "approved": APPROVED.get(vid, ""),
        })
    _voices_cache["data"] = rows
    _voices_cache["at"] = time.time()
    return rows


# ------------------------------------------------------------------- tones
# Each tone is a real instruction to the voice, not only a label. The four
# emotion tones below were added on his request: fear, a smile, anger and
# storytelling. They apply to every voice, Hindi and Assamese alike.
TONES = [
    ("saral", "सामान्य", ""),
    ("daravna", "डरावना", "spooky, hushed, slow, frightened, close to the microphone"),
    ("dar", "डर", "fearful, trembling, hesitant, breath unsteady, almost whispering"),
    ("muskan", "मुस्कान", "smiling, warm, friendly, cheerful, a smile in the voice"),
    ("gussa", "गुस्सा", "angry, sharp, raised voice, tense and forceful"),
    ("kahani", "कहानी", "storytelling, dramatic, expressive, measured pace, drawing the listener in"),
    ("gambhir", "गंभीर", "serious, steady, authoritative news anchor"),
    ("utsahi", "उत्साही", "energetic, lively, upbeat"),
    ("shant", "शांत", "calm, gentle, warm"),
]
TONE_STYLE = {k: s for k, _, s in TONES}


# ------------------------------------------------------- Assamese dictionary
# স, শ and ষ are all "h" at the start of an Assamese word: সৰু is "horu", শুই
# is "hui". The voice engine reads them as "s", so the text is rewritten on its
# way to the API only. What he types, sees and copies is never touched.
#
# Two layers, in this order:
#   1. ASSAMESE_WORDS - whole words he has corrected by ear. An entry here wins
#      over the general rule, so a word that really does use its own স sound can
#      simply be listed as ("word", "word") and left alone.
#   2. The general rule - a word that starts with স, শ or ষ starts with হ.
#      Words in ASSAMESE_KEEP are skipped by the rule.
# After that, any শ left inside a word becomes স, which is how he approved it.
ASSAMESE_WORDS = [
    ("শিয়ঁৰি", "হিয়ঁৰি"),
    ("সঁচাকৈ", "হঁচাকৈ"),
    ("সঁচা", "হঁচা"),
    ("সকলো", "হকলো"),
    ("সিহঁত", "হিহঁত"),
    ("সাহস", "হাহস"),
    ("সতেজ", "হতেজ"),
    ("সলনি", "হলনি"),
    ("সিপাৰৰ", "হিপাৰৰ"),
    ("সিপাৰে", "হিপাৰে"),
    ("সজুলি", "হজুলি"),
    ("সৰু", "হৰু"),
    ("সৰি", "হৰি"),
    ("সোমাই", "হোমাই"),
    ("সেমেকা", "হেমেকা"),
    ("সিজনৰ", "হিজনৰ"),
    ("সাৰ", "হাৰ"),
    ("সি", "হি"),
    ("শুই", "হুই"),
    ("ভৌতিক", "ভুতৰ"),
]
# Words that keep their own স/শ sound. The general rule leaves these alone.
ASSAMESE_KEEP = {"ইতিহাসৰ"}
ASSAMESE_INITIALS = "\u09b8\u09b6\u09b7"      # স শ ষ
ASSAMESE_H = "\u09b9"                           # হ
ASSAMESE_TAIL_SH = "\u09b6"                     # শ inside a word
ASSAMESE_TAIL_S = "\u09b8"                      # স

_AS_LETTER = "\u0980-\u09ff"
_AS_WORD_RE = {}


def _as_word_pattern(word):
    if word not in _AS_WORD_RE:
        _AS_WORD_RE[word] = re.compile(
            "(?<![" + _AS_LETTER + "])" + re.escape(word) + "(?![" + _AS_LETTER + "])")
    return _AS_WORD_RE[word]


def _as_general_rule(word):
    if word in ASSAMESE_KEEP or not word:
        return word
    if word[0] in ASSAMESE_INITIALS:
        word = ASSAMESE_H + word[1:]
    return word.replace(ASSAMESE_TAIL_SH, ASSAMESE_TAIL_S)


def respell_assamese(text, report=False):
    """Rewrite Assamese text for the voice engine. Returns the text, or
    (text, changes) when report is true, where changes is a list of
    {"from", "to", "count"} in the order they were applied."""
    if not text:
        return (text, []) if report else text
    changes = {}

    def note(old, new):
        if old == new:
            return
        row = changes.setdefault((old, new), {"from": old, "to": new, "count": 0})
        row["count"] += 1

    # 1. whole words he corrected by ear, longest first
    for old, new in sorted(ASSAMESE_WORDS, key=lambda p: len(p[0]), reverse=True):
        def sub(m, old=old, new=new):
            note(old, new)
            return new
        text = _as_word_pattern(old).sub(sub, text)

    # 2. the general rule, word by word
    def whole(m):
        word = m.group(0)
        fixed = _as_general_rule(word)
        note(word, fixed)
        return fixed
    text = re.sub("[" + _AS_LETTER + "]+", whole, text)

    ordered = sorted(changes.values(), key=lambda r: -r["count"])
    return (text, ordered) if report else text


# ---------------------------------------------------------------- splitting
def split_text(text, max_chars=CHUNK_CHARS):
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    chunks, buf = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        cand = (buf + "\n\n" + para) if buf else para
        if len(cand) <= max_chars:
            buf = cand
            continue
        if buf:
            chunks.append(buf)
            buf = ""
        if len(para) <= max_chars:
            buf = para
            continue
        for sent in re.split(r"(?<=[।!?\.])\s+", para):
            if not sent.strip():
                continue
            cand = (buf + " " + sent) if buf else sent
            if len(cand) <= max_chars:
                buf = cand
                continue
            if buf:
                chunks.append(buf)
                buf = ""
            while len(sent) > max_chars:
                cut = sent.rfind(" ", 0, max_chars)
                if cut < max_chars // 2:
                    cut = max_chars
                chunks.append(sent[:cut].strip())
                sent = sent[cut:].strip()
            buf = sent
    if buf:
        chunks.append(buf)
    return [c for c in chunks if c.strip()]


# --------------------------------------------------------------- quota note
# The free tier gives 10 requests a day per model and resets at midnight
# Pacific, which is 1:30 PM in India. Count the app's own successful requests
# against that day, and remember when Google itself said the limit was reached.
IST = timezone(timedelta(hours=5, minutes=30))
RESET_HOUR, RESET_MINUTE = 13, 30

_usage = {"day": None, "n": 0, "blocked": False, "blocked_at": None}

# Requests already spent on the current Gemini day before this process started
# (a redeploy wipes the in-memory count). One small file, edited by hand.
SEED_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "quota_seed.json")


def seed_usage():
    try:
        with open(SEED_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return str(d.get("day", "")), int(d.get("used", 0))
    except Exception:
        return "", 0


def quota_day(now=None):
    now = now or datetime.now(IST)
    d = now.date()
    if (now.hour, now.minute) < (RESET_HOUR, RESET_MINUTE):
        d = d - timedelta(days=1)
    return d.isoformat()


def quota_resets_at(now=None):
    now = now or datetime.now(IST)
    d = now.date()
    if (now.hour, now.minute) >= (RESET_HOUR, RESET_MINUTE):
        d = d + timedelta(days=1)
    return datetime(d.year, d.month, d.day, RESET_HOUR, RESET_MINUTE, tzinfo=IST)


def usage_state():
    day = quota_day()
    if _usage["day"] != day:
        seed_day, seed_used = seed_usage()
        _usage.update(day=day, n=(seed_used if seed_day == day else 0),
                      blocked=False, blocked_at=None)
    used = _usage["n"]
    left = max(0, DAILY_LIMIT - used)
    resets = quota_resets_at()
    return {
        "used": used,
        "limit": DAILY_LIMIT,
        "remaining": left,
        "can_make": left,            # one short audio costs one request
        "blocked": bool(_usage["blocked"]) or left <= 0,
        "blocked_by_google": bool(_usage["blocked"]),
        "day": day,
        "model": MODEL,
        "resets_at": resets.isoformat(),
        "resets_in_minutes": max(0, int((resets - datetime.now(IST)).total_seconds() // 60)),
    }


def used_today():
    return usage_state()["used"]


def bump(n=1):
    usage_state()
    _usage["n"] += n


def mark_blocked():
    usage_state()
    _usage["blocked"] = True
    _usage["blocked_at"] = time.time()


# ------------------------------------------------------------------- the API
def strip_wav(raw):
    """Audio payload of a WAV response, and nothing else.

    Gemini returns a RIFF file with a C2PA provenance chunk AFTER the audio
    data chunk. Taking everything after the "data" header therefore appended
    those 7 KB of metadata to the audio, and the decoder played them as a
    rattle at the end of every file. Walk the chunks and take only "data".
    """
    if len(raw) < 12 or raw[0:4] != b"RIFF" or raw[8:12] != b"WAVE":
        return raw
    pos = 12
    while pos + 8 <= len(raw):
        cid = raw[pos:pos + 4]
        size = struct.unpack("<I", raw[pos + 4:pos + 8])[0]
        body = raw[pos + 8:pos + 8 + size]
        if cid == b"data":
            return body
        pos += 8 + size + (size & 1)
    i = raw.find(b"data", 12, 200)
    return raw[i + 8:] if i >= 0 else raw[44:]


SAMPLE_RATE = 24000
SILENCE_FLOOR = 0.004          # about -48 dBFS, below speech but above hiss
TAIL_KEEP_MS = 120             # keep a little room after the last loud sample
LEAD_KEEP_MS = 100             # and a little before the first one
FADE_OUT_MS = 45               # so the file ends on a slope, never a click
FADE_IN_MS = 15


def trim_and_fade(pcm, fade_out_ms=FADE_OUT_MS, fade_in_ms=FADE_IN_MS):
    """Cut leading and trailing silence (and any quiet artefact tail) and add
    short fades, so a file starts and ends cleanly instead of with a click or
    a tail of noise."""
    if not pcm or len(pcm) < 4:
        return pcm
    n = len(pcm) // 2
    samples = array("h")
    samples.frombytes(pcm[:n * 2])
    if len(samples) != n:          # pragma: no cover - defensive
        return pcm
    floor = int(SILENCE_FLOOR * 32767)

    first = 0
    for i in range(len(samples)):
        if abs(samples[i]) > floor:
            first = i
            break
    last = len(samples) - 1
    for i in range(len(samples) - 1, -1, -1):
        if abs(samples[i]) > floor:
            last = i
            break
    if last <= first:              # the whole chunk is silence
        return b""

    start = max(0, first - int(SAMPLE_RATE * LEAD_KEEP_MS / 1000))
    end = min(len(samples), last + 1 + int(SAMPLE_RATE * TAIL_KEEP_MS / 1000))
    out = samples[start:end]

    fade_out = min(len(out), int(SAMPLE_RATE * fade_out_ms / 1000))
    for i in range(fade_out):
        k = (fade_out - i) / fade_out
        out[len(out) - fade_out + i] = int(out[len(out) - fade_out + i] * k)
    fade_in = min(len(out), int(SAMPLE_RATE * fade_in_ms / 1000))
    for i in range(fade_in):
        out[i] = int(out[i] * (i / fade_in))

    return out.tobytes()


def stub_pcm(seconds=1.0):
    n = int(24000 * seconds)
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / 24000)))
                    for i in range(n))


def call_gemini(key, model, voice, text, style="", tries=4):
    """One API request. Returns {ok, pcm} or {ok:False, message, retry_after}."""
    if STUB:
        return {"ok": True, "pcm": stub_pcm(1.0)}
    url = f"{API_HOST}/{API_VERSION}/models/{model}:generateContent"
    part = {"text": text}
    if style:
        part["speech_metadata"] = {"style": style}
    body = {
        "contents": [{"role": "user", "parts": [part]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    payload = json.dumps(body).encode("utf-8")
    last = "नहीं बनी"
    for attempt in range(1, tries + 1):
        req = urllib.request.Request(url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("x-goog-api-key", key)
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            if e.code == 429:
                last = "आज की दस आवाज़ें पूरी हो गईं"
                wait = min(65, 20 * attempt)
                m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', raw)
                if m:
                    wait = max(wait, float(m.group(1)))
                if attempt < tries:
                    time.sleep(min(wait, 65))
                    continue
                mark_blocked()
                return {"ok": False, "message": last, "quota": True}
            if e.code in (500, 503) and attempt < tries:
                time.sleep(5 * attempt)
                continue
            return {"ok": False, "message": f"गड़बड़ {e.code}"}
        except Exception as e:
            last = f"जुड़ नहीं पाया ({type(e).__name__})"
            if attempt < tries:
                time.sleep(5 * attempt)
                continue
            return {"ok": False, "message": last}

        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                pcm = strip_wav(base64.b64decode(inline["data"]))
                return {"ok": True, "pcm": trim_and_fade(pcm)}
        return {"ok": False, "message": "आवाज़ नहीं आई"}
    return {"ok": False, "message": last}


# ------------------------------------------------------------- audio output
def pcm_to_mp3(pcm):
    if len(pcm) % 2:
        pcm = pcm[:len(pcm) - 1]
    enc = lameenc.Encoder()
    enc.set_bit_rate(96)
    enc.set_in_sample_rate(24000)
    enc.set_channels(1)
    enc.set_quality(2)
    return bytes(enc.encode(pcm)) + bytes(enc.flush())


def silence(seconds=0.35):
    return b"\x00\x00" * int(24000 * seconds)


def change_speed(mp3_bytes, speed):
    """speed > 1 is faster. Uses ffmpeg when it is available."""
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        return mp3_bytes
    if abs(speed - 1.0) < 0.02 or not imageio_ffmpeg:
        return mp3_bytes
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    with tempfile.TemporaryDirectory() as d:
        src, dst = os.path.join(d, "in.mp3"), os.path.join(d, "out.mp3")
        open(src, "wb").write(mp3_bytes)
        atempo = max(0.5, min(2.0, speed))
        subprocess.run([exe, "-y", "-loglevel", "error", "-i", src,
                        "-filter:a", f"atempo={atempo:.3f}", "-b:a", "96k", dst],
                       check=False, timeout=120)
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            return open(dst, "rb").read()
    return mp3_bytes


def mp3_response(data, seconds=None, chunks=None, partial=False, message="", model=""):
    resp = Response(data, mimetype="audio/mpeg")
    resp.headers["Content-Disposition"] = 'attachment; filename="aawaaz.mp3"'
    if seconds is not None:
        resp.headers["X-Seconds"] = str(round(seconds, 1))
    if chunks is not None:
        resp.headers["X-Chunks"] = str(chunks)
    resp.headers["X-Partial"] = "1" if partial else "0"
    resp.headers["X-Model"] = model or MODEL
    if message:
        resp.headers["X-Message"] = message.encode("utf-8").hex()
    resp.headers["Access-Control-Expose-Headers"] = (
        "X-Seconds,X-Chunks,X-Partial,X-Model,X-Message")
    return resp


# ------------------------------------------------------------------- routes
@app.route("/")
def index():
    if APP_TOKEN and request.args.get("k", "") != APP_TOKEN:
        return Response("404", status=404, mimetype="text/plain")
    return send_from_directory(".", "index.html")


@app.route("/api/preview", methods=["POST"])
def preview():
    """What the Assamese dictionary would change in this script. No API call."""
    data = request.get_json(silent=True) or {}
    if APP_TOKEN and data.get("token", "") != APP_TOKEN:
        return jsonify(ok=False, message="अनुमति नहीं", message_en="Not allowed"), 403
    text = (data.get("text") or "").strip()
    lang = "as" if data.get("lang") == "as" else "hi"
    if lang != "as":
        return jsonify(ok=True, changes=[], note="hi")
    _, changes = respell_assamese(text, report=True)
    return jsonify(ok=True, changes=changes, note="as",
                   total=sum(c["count"] for c in changes))


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/api/voices")
def voices():
    state = usage_state()
    return jsonify(
        voices=voice_rows(),
        tones=[{"id": k, "label": lab} for k, lab, _ in TONES],
        used=state["used"],
        limit=state["limit"],
        usage=state,
    )




_jobs = {}
_jobs_lock = threading.Lock()


def run_job(job_id, key, text, voice, style, speed, chunks):
    """Runs in the background: one API request per chunk, then one MP3."""
    job = _jobs[job_id]
    pcms = []
    try:
        for i, chunk in enumerate(chunks):
            if i:
                time.sleep(GAP_SECONDS)
            res = call_gemini(key, MODEL, voice, chunk, style)
            if not res["ok"]:
                job["error"] = res["message"]
                job["quota"] = bool(res.get("quota"))
                break
            bump(1)
            pcms.append(res["pcm"])
            job["done"] = len(pcms)
        if pcms:
            pcm = silence().join([c for c in pcms if c])
            if pcm:
                pcm = trim_and_fade(pcm)
            job["mp3"] = change_speed(pcm_to_mp3(pcm), speed)
            job["seconds"] = len(pcm) / 48000
    except Exception as e:  # never leave the page waiting forever
        job["error"] = f"गड़बड़ ({type(e).__name__})"
    finally:
        job["running"] = False


@app.route("/api/generate", methods=["POST"])
def generate():
    data = request.get_json(silent=True) or {}
    if APP_TOKEN and data.get("token", "") != APP_TOKEN:
        return jsonify(ok=False, message="अनुमति नहीं", message_en="Not allowed"), 403

    text = (data.get("text") or "").strip()
    voice = data.get("voice") or "Puck"
    tone = data.get("tone") or "saral"
    lang = "as" if data.get("lang") == "as" else "hi"
    speed = data.get("speed") or 1.0
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and not STUB:
        return jsonify(ok=False, message="कुंजी सेट नहीं है", message_en="The key is not set"), 500
    if not text:
        return jsonify(ok=False, message="पहले स्क्रिप्ट चिपकाओ", message_en="Paste the script first"), 400

    if lang == "as":
        text = respell_assamese(text)

    chunks = split_text(text)
    if not chunks:
        return jsonify(ok=False, message="पहले स्क्रिप्ट चिपकाओ", message_en="Paste the script first"), 400

    left = DAILY_LIMIT - used_today()
    if not STUB and len(chunks) > left:
        return jsonify(
            ok=False, quota=True,
            message=(f"इस स्क्रिप्ट में {len(chunks)} हिस्से हैं, लेकिन आज "
                     f"{max(0, left)} ही बचे हैं। थोड़ी छोटी करके दो, या कल "
                     f"1:30 बजे के बाद डालो।"),
            message_en=(f"This script needs {len(chunks)} parts but only "
                        f"{max(0, left)} are left today. Make it shorter, or come "
                        f"back after 1:30 PM."),
        ), 429

    job_id = uuid.uuid4().hex[:12]
    with _jobs_lock:
        _jobs[job_id] = {"running": True, "done": 0, "chunks": len(chunks),
                         "error": None, "mp3": None, "seconds": 0.0,
                         "started": time.time()}
    threading.Thread(target=run_job, daemon=True,
                     args=(job_id, key, text, voice, TONE_STYLE.get(tone, ""),
                           speed, chunks)).start()
    return jsonify(ok=True, job=job_id, chunks=len(chunks))


@app.route("/api/job/<job_id>")
def job_state(job_id):
    job = _jobs.get(job_id)
    if not job:
        return jsonify(ok=False, message="काम नहीं मिला"), 404
    return jsonify(ok=True, running=job["running"], done=job["done"],
                   chunks=job["chunks"], error=job["error"],
                   quota=job.get("quota", False),
                   ready=job["mp3"] is not None,
                   seconds=round(job["seconds"], 1),
                   elapsed=round(time.time() - job["started"], 1))


@app.route("/api/job/<job_id>/audio")
def job_audio(job_id):
    job = _jobs.get(job_id)
    if not job or not job.get("mp3"):
        return jsonify(ok=False, message="आवाज़ तैयार नहीं"), 404
    partial = job["done"] < job["chunks"]
    msg = ""
    if partial:
        msg = (f"सिर्फ़ {job['done']} में से {job['chunks']} हिस्से बने"
               + (": " + job["error"] if job.get("error") else ""))
    return mp3_response(job["mp3"], seconds=job["seconds"], chunks=job["done"],
                        partial=partial, message=msg)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), threaded=True)
