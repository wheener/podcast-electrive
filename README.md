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
- **Primäre TTS:** Google Cloud Chirp 3 HD (`Orus`, `speakingRate=1.05`, 1 Mio. Gratis-Zeichen/Monat, Limit `950000`)
- **Aussprache & Fallbacks:** `pronunciations_de.json` (30 IPA-Regeln) sowie Fallback auf Gemini TTS und Edge-TTS
- **Mastering:** `ffmpeg` (`jingle.mp3` + `loudnorm`, natives `speakingRate=1.05` bei Chirp 3 HD ohne `atempo`) nach `docs(/en)/feed.xml`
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

## API-Keys erstellen

- **`GEMINI_API_KEY`:** in Google AI Studio (https://aistudio.google.com/apikey) neuen API-Key erzeugen
- **`GOOGLE_CLOUD_TTS_JSON`:** in Google Cloud Console (https://console.cloud.google.com) im Projekt `speech2text-324420` unter **APIs & Dienste** die **Cloud Text-to-Speech API** aktivieren, dann unter **IAM & Verwaltung -> Dienstkonten** einen JSON-Schlüssel erstellen und den gesamten JSON-Inhalt als Secret (oder einzeilig in `.env`) hinterlegen
- **`CLAUDE_API_KEY` (optional):** nur bei `LLM_PROVIDER=claude` über https://console.anthropic.com
- **`PODCAST_EMAIL` (optional):** Kontakt-E-Mail für `<itunes:owner>` im RSS-Feed

## GitHub-Automatisierung

- **Zeitplan:** `.github/workflows/daily_podcast.yml` startet Mo - Fr um `03:23 UTC` (`--lang all`)
- **Secrets:** `GEMINI_API_KEY`, `GOOGLE_CLOUD_TTS_JSON`, optional `PODCAST_EMAIL`
- **GitHub Pages:** Branch `main`, Ordner `/docs`
- **Chirp-3-Verbrauch:** Google Cloud Console -> Abrechnung -> Billing Account -> Berichte (Filter: Cloud Text-to-Speech API, Free-Tier-Abzüge ausblenden) sowie `chirp_chars` in `docs(/en)/memory.json`
