# electrive kompakt / compact (DE & EN)

Automatisierter Solo-KI-Podcast auf Deutsch und Englisch auf Basis von `electrive` (`electrive.net` und `electrive.com`), werktäglich morgens um 04:23 Uhr MEZ (05:23 Uhr MESZ) über GitHub Actions.

- **Web-Player:** https://wheener.github.io/podcast-electrive/
- **RSS Deutsch:** https://wheener.github.io/podcast-electrive/feed.xml
- **RSS English:** https://wheener.github.io/podcast-electrive/en/feed.xml

## Format & Architektur (0 EUR/Monat)

- **Kombinierter News-Pool:** vereint `electrive.net` und `electrive.com` inkl. Google-News-Fallback
- **Aufbau:** 2-Satz-Intro mit Themen-Überblick, 8 - 10 Meldungen (2 - 6 Sätze nach Substanz), kurzes Outro
- **Duplikat-Schutz:** 30-Tage-Archiv in `docs(/en)/memory.json` plus 5-Tage-DE/EN-Sperrliste im Prompt
- **Skript & Faktencheck:** `gemini-4-hydrogen` mit Fallback-Kette (optional Claude via `LLM_PROVIDER=claude`)
- **Primäre TTS:** Google Cloud Chirp 3 HD (`Charon`, 1 Mio. Gratis-Zeichen/Monat, Limit `950000`)
- **Aussprache & Fallbacks:** `pronunciations_de.json` (29 IPA-Regeln) sowie Fallback auf Gemini TTS und Edge-TTS
- **Mastering:** `ffmpeg` (`SPEECH_SPEED=1.0` + `jingle.mp3` + `loudnorm`) nach `docs(/en)/feed.xml`
- **Web-Player (`docs/index.html`):** Sprachwechsel, kompakter RSS-Block, Jahr-/Monatsfilter, Suche, Impressum und Datenschutz

## Lokal testen

1. Abhängigkeiten installieren:
   ```powershell
   python -m pip install -r requirements.txt
   ```
2. `.env.example` nach `.env` kopieren und hinterlegen:
   - `GEMINI_API_KEY`
   - `GOOGLE_CLOUD_TTS_JSON` (Service-Account-JSON einzeilig) oder `GOOGLE_APPLICATION_CREDENTIALS`
3. Testbefehle:
   ```powershell
   python podcast_generator.py --fetch-only --lang de
   python podcast_generator.py --fetch-only --lang en
   python podcast_generator.py --test --lang all
   python podcast_generator.py --audio-from test-output/skript_YYYY-MM-DD.txt --lang de --tts-provider chirp3
   python -m unittest discover -s tests -v
   ```

## GitHub-Automatisierung

- **Zeitplan:** `.github/workflows/daily_podcast.yml` startet Mo - Fr um `03:23 UTC` (`--lang all`)
- **Secrets:** `GEMINI_API_KEY`, `GOOGLE_CLOUD_TTS_JSON`, optional `PODCAST_EMAIL` (für `<itunes:owner>`)
- **GitHub Pages:** Branch `main`, Ordner `/docs`
