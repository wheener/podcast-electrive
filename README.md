# electrive kompakt / compact (DE & EN)

Automatisierter Solo-KI-Podcast auf Deutsch (`electrive.net`) und Englisch (`electrive.com`), werktäglich morgens mit 2-Satz-Intro (inkl. Themen-Überblick) und 8 - 10 einheitlichen Meldungen nach Artikel-Substanz (`2 - 4` Sätze mit flüssigen sprachlichen Überleitungen).

## Architektur & Kosten (0 EUR/Monat)

- **Quellen:** `https://www.electrive.net/feed/` (DE) und `https://www.electrive.com/feed/` (EN), jeweils inkl. Google-News-Fallback bei Ausfällen
- **Getrennte Datenbanken:** `docs/memory.json` (DE) und `docs/en/memory.json` (EN) mit je 30-Tage-Sperrfrist
- **Skript & Faktencheck:** Google `gemini-3.6-flash` (Free Tier mit Fallback, optional Claude via `LLM_PROVIDER=claude`)
- **Sparsames Audio-Chunking (2 Calls/Folge):** Rein sprachliche Überleitungen ohne Chimes innerhalb der Folge (nur Intro-/Outro-Jingle `jingle.mp3`) plus `MAX_CHUNK_BYTES=3500`
- **Primäre TTS (`Chirp 3 HD`):** Google Cloud Text-to-Speech (`de-DE-Chirp3-HD-Charon` für DE, `en-US-Chirp3-HD-Charon` für EN; 1.000.000 Gratis-Zeichen/Monat mit Monatslimit `MAX_CHIRP_CHARS_PER_MONTH=950000`) inklusive `pronunciations_de.json` (`customPronunciations`) sowie automatischem Fallback auf `gemini` (`3.8`) und `edge`
- **Mastering & Feeds:** `ffmpeg` (`atempo=1.08` + `loudnorm`) -> `docs/feed.xml` (DE) und `docs/en/feed.xml` (EN)

## Lokal testen

1. Abhängigkeiten installieren:
   ```powershell
   python -m pip install -r requirements.txt
   ```
2. `.env.example` nach `.env` kopieren und eintragen:
   - `GEMINI_API_KEY`
   - `GOOGLE_APPLICATION_CREDENTIALS` (Pfad zur Service-Account-JSON) oder `GOOGLE_CLOUD_TTS_JSON`
3. Testbefehle:
   ```powershell
   python podcast_generator.py --fetch-only --lang de
   python podcast_generator.py --fetch-only --lang en
   python podcast_generator.py --test --lang all
   python podcast_generator.py --audio-from test-output/skript_YYYY-MM-DD.txt --lang de --tts-provider chirp3
   python -m unittest discover -s tests -v
   ```

## GitHub-Automatisierung (Public Repo + GitHub Pages)

1. Neues **Public** Repository auf GitHub unter `wheener/podcast-electrive` anlegen
2. Lokales Repo committen, verknüpfen und pushen:
   ```powershell
   git add .
   git commit -m "Initial commit: electrive kompakt/compact"
   git remote add origin https://github.com/wheener/podcast-electrive.git
   git push -u origin main
   ```
3. Unter **Settings -> Secrets and variables -> Actions -> New repository secret** hinterlegen:
   - `GEMINI_API_KEY` (dein Google AI Studio Key)
   - `GOOGLE_CLOUD_TTS_JSON` (Inhalt deines neu rotierten Google-Cloud-Service-Account-Keys als JSON)
   - Optional: `PODCAST_EMAIL` (für Apple Podcasts Feed-Validierung)
4. Unter **Settings -> Pages** als Source **Deploy from a branch** -> Branch `main` -> Ordner `/docs` wählen
5. Unter **Actions** einmal manuell den Workflow **Werktaeglicher Podcast - electrive kompakt** starten (generiert mit `--lang all` beide Ausgaben)
6. Feeds in der Podcast-App abonnieren:
   - **Deutsch:** `https://wheener.github.io/podcast-electrive/feed.xml`
   - **English:** `https://wheener.github.io/podcast-electrive/en/feed.xml`
