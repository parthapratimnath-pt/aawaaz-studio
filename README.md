# आवाज़ स्टूडियो (Aawaaz Studio)

Voice studio for narration: pick a voice, a tone and a speed, paste a script of any
length, preview it, then download the MP3. Python backend, plain HTML/CSS/JS front end,
Gemini API key kept server-side. Runs on Render's free plan.

```
app.py             Flask backend: voices, tones, speed, samples, chunked generation,
                   job queue, Assamese respelling, PCM -> MP3 (lameenc + ffmpeg atempo)
static/index.html  the whole front end: Hindi/English switch, dim/light theme
static/samples/    30 bundled five-second voice samples, one MP3 per voice
requirements.txt   flask, gunicorn, lameenc, imageio-ffmpeg
render.yaml        Render blueprint (free plan, python runtime)
```

## How it uses the API

- One API request per chunk. A chunk is about 3 minutes of speech; longer scripts are
  split, with a 21 second gap between requests to stay inside the free tier's 3 requests
  per minute.
- Samples ship with the app as files in `static/samples/`, taken from Google's own
  Chirp 3: HD voice demo clips (the same voice set Gemini TTS uses), trimmed to five
  seconds. The Listen button plays that file: no API call, no quota spent.
- Generation uses `gemini-3.8-flash-tts`. The free tier allows 10 requests per model per
  day; when they are gone the app says so politely instead of failing.
- Assamese scripts go through a respelling map (স/শ -> হ) in `app.py`, one place only.

## Local run

```
python3 -m pip install -r requirements.txt
APP_TOKEN=test123 GEMINI_API_KEY=<key> python3 app.py      # real calls
TTS_STUB=1 APP_TOKEN=test123 python3 app.py               # no calls, silent tones
```

Open `http://127.0.0.1:8080/?k=test123`.

## Environment (set on Render, never in the repo)

`APP_TOKEN`, `GEMINI_API_KEY`, `MODEL`, `SAMPLE_MODEL`, `DAILY_LIMIT`, `PYTHON_VERSION`.
