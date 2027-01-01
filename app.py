"""
आवाज़ बनाओ - a small narration app on Partha's own Gemini API key.

Front end: one static page, no English, big buttons.
Back end: this file. The API key lives in the environment, never in the page.

Run locally:      GEMINI_API_KEY=... APP_TOKEN=test python app.py
Run on Render:    gunicorn -w 1 -k gthread --threads 4 -t 300 app:app
Stub (no quota):  TTS_STUB=1 python app.py
"""

import base64
import json
import math
import os
import re
import struct
import time
import urllib.error
import urllib.request

from flask import Flask, Response, jsonify, request, send_from_directory

import lameenc

APP_TOKEN = os.environ.get("APP_TOKEN", "")
API_HOST = "https://generativelanguage.googleapis.com"
API_VERSION = "v1beta"
DEFAULT_MODEL = os.environ.get("MODEL", "gemini-3.8-flash-tts")
STUB = os.environ.get("TTS_STUB", "") == "1"
MAX_CHUNKS = int(os.environ.get("MAX_CHUNKS", "8"))
CHUNK_CHARS = int(os.environ.get("CHUNK_CHARS", "5000"))
GAP_SECONDS = float(os.environ.get("GAP_SECONDS", "21"))

PRESETS = {
    "hindi": {"voice": "Puck", "label": "हिंदी डरावनी कहानी"},
    "assamese": {"voice": "Zephyr", "label": "অসমীয়া ভয়ৰ কাহিনী"},
    "astrology": {"voice": "Algenib", "label": "राशिफल"},
}

app = Flask(__name__)



# --------------------------------------------------------------- respelling
# Assamese is written with স and শ, but the TTS voice reads স as "s" instead of
# the "h" sound the words actually have. These are the corrections Partha
# approved by ear for his Assamese narration. Applied to Assamese text only,
# before the text is split and sent. Add new pairs here; order is handled for
# you (longest whole word first).
# শিয়ঁৰি -> হিয়ঁৰি. Only the first letter changes; the rest of the word is
# left exactly as typed, so it works whether the য is written plain or with a
# nukta. Must run before the general শ -> স rule below.
ASSAMESE_RESPELL_FIRST = [
    (re.compile("\u09b6(?=\u09bf[\u09af\u09df])"), "\u09b9"),
]

# every other শ becomes স
ASSAMESE_RESPELL_LETTER = ("\u09b6", "\u09b8")  # শ -> স

ASSAMESE_RESPELL_WORDS = [
    ("সৰু", "হৰু"),
    ("সকলো", "হকলো"),
    ("সঁচাকৈ", "হঁচাকৈ"),
    ("সঁচা", "হঁচা"),
    ("সিহঁত", "হিহঁত"),
    ("সাহস", "হাহস"),
    ("সতেজ", "হতেজ"),
    ("সলনি", "হলনি"),
    ("সিপাৰৰ", "হিপাৰৰ"),
    ("সিপাৰে", "হিপাৰে"),
    ("সজুলি", "হজুলি"),
    ("সৰি", "হৰি"),
    ("সোমাই", "হোমাই"),
    ("সেমেকা", "হেমেকা"),
    ("সিজনৰ", "হিজনৰ"),
    ("সাৰ", "হাৰ"),
    ("সি", "হি"),
]

# Words from the list above that also appear with case endings (সিহঁতে, সিহঁতৰ,
# সিহঁতক). Same correction, applied to the stem so the ending is not missed.
ASSAMESE_RESPELL_STEMS = [
    ("সিহঁত", "হিহঁত"),
]

_AS_LETTER = "\u0980-\u09ff"
_AS_WORD_RE = {}


def _as_word_pattern(word):
    if word not in _AS_WORD_RE:
        _AS_WORD_RE[word] = re.compile(
            "(?<![" + _AS_LETTER + "])" + re.escape(word) + "(?![" + _AS_LETTER + "])")
    return _AS_WORD_RE[word]


def respell_assamese(text):
    """Fix the স/শ letters the voice reads wrongly. Assamese mode only."""
    if not text:
        return text
    for pattern, new in ASSAMESE_RESPELL_FIRST:
        text = pattern.sub(new, text)
    text = text.replace(ASSAMESE_RESPELL_LETTER[0], ASSAMESE_RESPELL_LETTER[1])
    for old, new in ASSAMESE_RESPELL_STEMS:
        text = text.replace(old, new)
    for old, new in sorted(ASSAMESE_RESPELL_WORDS, key=lambda p: len(p[0]), reverse=True):
        text = _as_word_pattern(old).sub(new, text)
    return text


# ---------------------------------------------------------------- text splitting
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


# ------------------------------------------------------------------- the API call
def strip_wav(raw):
    """Return bare PCM: drop a RIFF header if the model sent a WAV."""
    if len(raw) > 12 and raw[0:4] == b"RIFF" and raw[8:12] == b"WAVE":
        i = raw.find(b"data", 12, 200)
        if i >= 0:
            return raw[i + 8:]
        return raw[44:]
    return raw


def stub_pcm(seconds=1.0):
    n = int(24000 * seconds)
    return b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / 24000))) for i in range(n))


def call_gemini(key, model, voice, text, tries=4):
    if STUB:
        return {"ok": True, "pcm": stub_pcm(1.0), "usage": {}}
    url = f"{API_HOST}/{API_VERSION}/models/{model}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": text}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
        },
    }
    payload = json.dumps(body).encode("utf-8")
    last = ""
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
                last = "आज की सीमा पूरी हो गई"
                wait = min(65, 20 * attempt)
                m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', raw)
                if m:
                    wait = max(wait, float(m.group(1)))
                if attempt < tries:
                    time.sleep(min(wait, 65))
                    continue
            else:
                last = f"गड़बड़ {e.code}"
            break
        except Exception as e:  # network hiccup
            last = f"जोड़ नहीं बना ({type(e).__name__})"
            if attempt < tries:
                time.sleep(5 * attempt)
                continue
            break

        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return {"ok": True, "pcm": strip_wav(base64.b64decode(inline["data"])),
                        "usage": data.get("usageMetadata") or {}}
        last = "आवाज़ नहीं आई"
        break
    return {"ok": False, "message": last or "नहीं बनी"}


def pcm_to_mp3(pcm):
    enc = lameenc.Encoder()
    enc.set_bit_rate(96)
    enc.set_in_sample_rate(24000)
    enc.set_channels(1)
    enc.set_quality(2)
    return bytes(enc.encode(pcm)) + bytes(enc.flush())


# ------------------------------------------------------------------------ routes
@app.route("/")
def index():
    token_ok = (not APP_TOKEN) or (request.args.get("k", "") == APP_TOKEN)
    if not token_ok:
        return Response("404", status=404, mimetype="text/plain")
    return send_from_directory(".", "index.html")


@app.route("/healthz")
def healthz():
    return "ok"


@app.route("/api/generate", methods=["POST"])
def generate():
    data = request.get_json(silent=True) or {}
    if APP_TOKEN and data.get("token", "") != APP_TOKEN:
        return jsonify(ok=False, message="अनुमति नहीं"), 403
    text = (data.get("text") or "").strip()
    preset_key = data.get("preset") or "hindi"
    preset = PRESETS.get(preset_key, PRESETS["hindi"])
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and not STUB:
        return jsonify(ok=False, message="कुंजी सेट नहीं है"), 500
    if not text:
        return jsonify(ok=False, message="पहले स्क्रिप्ट चिपकाओ"), 400

    if preset_key == "assamese":
        text = respell_assamese(text)

    chunks = split_text(text)
    if not chunks:
        return jsonify(ok=False, message="पहले स्क्रिप्ट चिपकाओ"), 400
    if len(chunks) > MAX_CHUNKS:
        return jsonify(ok=False,
                       message=f"बहुत लंबी है ({len(chunks)} हिस्से)। छोटी करके दो।"), 400

    model = os.environ.get("MODEL", DEFAULT_MODEL)
    started = time.time()
    pcm_all, usage = [], {"prompt": 0, "audio": 0}
    for i, chunk in enumerate(chunks):
        if i:
            time.sleep(GAP_SECONDS)
        res = call_gemini(key, model, preset["voice"], chunk)
        if not res["ok"]:
            return jsonify(ok=False, message=res["message"],
                           done=i, chunks=len(chunks)), 502
        pcm_all.append(res["pcm"])
        usage["prompt"] += int(res.get("usage", {}).get("promptTokenCount") or 0)
        usage["audio"] += int(res.get("usage", {}).get("candidatesTokenCount") or 0)

    pcm = b"".join(pcm_all)
    mp3 = pcm_to_mp3(pcm)
    seconds = round(len(pcm) / 48000, 1)
    resp = Response(mp3, mimetype="audio/mpeg")
    resp.headers["Content-Disposition"] = 'attachment; filename="narration.mp3"'
    resp.headers["X-Seconds"] = str(seconds)
    resp.headers["X-Chunks"] = str(len(chunks))
    resp.headers["X-Model"] = model
    resp.headers["X-Elapsed"] = str(round(time.time() - started, 1))
    resp.headers["X-Audio-Tokens"] = str(usage["audio"])
    resp.headers["Access-Control-Expose-Headers"] = (
        "X-Seconds,X-Chunks,X-Model,X-Elapsed,X-Audio-Tokens")
    return resp


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), threaded=True)
