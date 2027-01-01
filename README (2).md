# आवाज़ बनाओ - narration web app

Small Flask app: a phone-sized page in Hindi/Assamese, a Python backend, and the
Gemini API key kept in a server-side environment variable.

```
app.py            backend: chunking, API calls, retries, PCM -> MP3 (lameenc)
static/index.html the whole front end, 4.6 KB, no English
requirements.txt  flask, gunicorn, lameenc
render.yaml       Render blueprint (free plan, python runtime)
```

## Local run

```
python3 -m pip install -r requirements.txt
APP_TOKEN=test123 GEMINI_API_KEY=<key> python3 app.py      # real calls
TTS_STUB=1 APP_TOKEN=test123 python3 app.py               # no calls, silent tones
```

Open http://127.0.0.1:8000/?k=test123

## Deploy on Render (free plan, no card)

1. Push this folder to a repo (GitHub/GitLab).
2. Render -> New -> Blueprint -> pick the repo. It reads render.yaml.
   Or: New -> Web Service -> pick the repo -> Runtime Python -> Plan Free ->
   Build `pip install -r requirements.txt` ->
   Start `gunicorn -w 1 -k gthread --threads 4 -t 300 -b 0.0.0.0:$PORT app:app`
3. Environment: `APP_TOKEN` (any long random string), `GEMINI_API_KEY`, and
   leave `MODEL` at `gemini-3.8-flash-tts`.
4. Open `https://<name>.onrender.com/?k=<APP_TOKEN>`.

The `-t 300` on gunicorn matters: its default is 30 seconds and would kill a
multi-chunk generation.

## Behaviour

- Splits at paragraph and sentence boundaries, 5,000 characters per chunk
  (about 6.7 minutes of Hindi).
- One request per chunk, 21 seconds apart, to stay under the free tier's
  3 requests per minute.
- Retries on 429 and honours `retryDelay`.
- Refuses more than 8 chunks (about 50 minutes) so one tap cannot eat the day.
- Returns a mono 96 kbps MP3, about 0.72 MB per minute.

## Free tier

`gemini-3.8-flash-tts`: 3 requests/min, 10,000 tokens/min, 10 requests/day per
project per model. The Lite model has its own separate 10/day.

## Known trade-offs

- Render free spins down after 15 minutes idle; the next open waits about a
  minute. During a generation it stays awake.
- The page is reachable by anyone with the URL and token; the token is the lock.
- Nothing is stored server-side; the MP3 goes straight back as a download.
