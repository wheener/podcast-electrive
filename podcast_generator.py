"""
electrive kompakt / compact - Zweisprachiger KI-Podcast (DE & EN)
-----------------------------------------------------------------
Ablauf:
  1. Datenbank laden (docs/memory.json bzw. docs/en/memory.json) - 30-Tage-Sperrfrist
  2. Aktuelle News aus electrive.net/feed/ und electrive.com/feed/ abrufen und deduplizieren
  3. Moderations-Richtlinien (prompt.txt / prompt_en.txt) & Faktenbasis laden
  4. KI (gemini-4-hydrogen mit Fallback-Kette, optional Claude) wählt 8 - 10 Meldungen
     inkl. 5-Tage-DE/EN-Sperrliste und dynamischer Länge nach Artikel-Substanz
  5. Chirurgische Faktencheck-Schleife gegen Originalartikel und Faktenbasis
  6. Audio-Synthese über Google Cloud Chirp 3 HD (inkl. pronunciations_de.json)
     mit Fallback auf Gemini TTS und Edge-TTS
  7. Mastering mit Jingle + loudnorm + docs(/en)/feed.xml (natives speakingRate bei Chirp 3 HD, atempo nur bei Gemini-Fallback)
"""

import asyncio
import base64
import datetime
import hashlib
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import wave
import xml.etree.ElementTree as ET
from calendar import timegm
from email.utils import formatdate
from pathlib import Path

import feedparser
import requests

# ---------------------------------------------------------------------------
# Konfiguration & Umgebungsvariablen
# ---------------------------------------------------------------------------


def load_dotenv_file(env_path: Path = Path(".env")) -> None:
    """Lädt einfache KEY=VALUE Paare aus .env ohne externe Abhängigkeit."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


load_dotenv_file()

PODCAST_TITLE = "electrive kompakt"
PODCAST_DESC = (
    "Werktägliches E-Mobilitäts-Briefing auf Basis aktueller Meldungen von electrive - "
    "kompakt und nach Informationsgehalt gewichtet. Alle Originalartikel sind in den Shownotes verlinkt."
)
PODCAST_LANG = "de"
PODCAST_AUTHOR = "electrive kompakt (KI-Briefing)"
PODCAST_CATEGORY = "Technology"
PODCAST_EXPLICIT = "false"

ELECTRIVE_FEED_URL = "https://www.electrive.net/feed/"
ELECTRIVE_GNEWS_FALLBACK_URL = "https://news.google.com/rss/search?q=site:electrive.net+when:3d&hl=de&gl=DE&ceid=DE:de"
PROMPT_FILE = "prompt.txt"
FACTS_FILE = "facts.txt"
MEMORY_FILE = "docs/memory.json"

REUSE_AFTER_DAYS = 30
SIMILARITY_THRESHOLD = 3
TOP_STORIES = 9
QUICK_STORIES = 0
MAX_CHUNK_BYTES = 3500
DEFAULT_MAX_CHIRP_CHARS_PER_MONTH = 950000

LANG_CONFIGS = {
    "de": {
        "lang": "de",
        "podcast_title": "electrive kompakt",
        "podcast_desc": (
            "Werktägliches E-Mobilitäts-Briefing auf Basis aktueller Meldungen von electrive - "
            "kompakt und nach Informationsgehalt gewichtet. Alle Originalartikel sind in den Shownotes verlinkt."
        ),
        "podcast_author": "electrive kompakt (KI-Briefing)",
        "feed_url": "https://www.electrive.net/feed/",
        "gnews_fallback_url": "https://news.google.com/rss/search?q=site:electrive.net+when:3d&hl=de&gl=DE&ceid=DE:de",
        "source_domain": "electrive.net",
        "default_topic": "Elektromobilität",
        "prompt_file": "prompt.txt",
        "facts_file": "facts.txt",
        "pronunciations_file": "pronunciations_de.json",
        "docs_dir": "docs",
        "url_subpath": "",
        "memory_file": "docs/memory.json",
        "default_tts_model": "gemini-3.8-flash-tts",
        "fallback_tts_models": ("gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-2.5-flash-preview-tts"),
        "default_gemini_voice": "Orus",
        "default_chirp_voice": "de-DE-Chirp3-HD-Orus",
        "default_edge_voice": "de-DE-FlorianMultilingualNeural",
    },
    "en": {
        "lang": "en",
        "podcast_title": "electrive compact",
        "podcast_desc": (
            "Weekday e-mobility news briefing based on current reporting from electrive - "
            "concise and paced by story substance. All original articles are linked in the show notes."
        ),
        "podcast_author": "electrive compact (AI Briefing)",
        "feed_url": "https://www.electrive.com/feed/",
        "gnews_fallback_url": "https://news.google.com/rss/search?q=site:electrive.com+when:3d&hl=en-US&gl=US&ceid=US:en",
        "source_domain": "electrive.com",
        "default_topic": "E-Mobility",
        "prompt_file": "prompt_en.txt",
        "facts_file": "facts_en.txt",
        "pronunciations_file": "pronunciations_en.json",
        "docs_dir": "docs/en",
        "url_subpath": "/en",
        "memory_file": "docs/en/memory.json",
        "default_tts_model": "gemini-3.8-flash-lite-tts",
        "fallback_tts_models": ("gemini-3.8-flash-lite-tts", "gemini-3.8-flash-tts", "gemini-2.5-flash-preview-tts"),
        "default_gemini_voice": "Orus",
        "default_chirp_voice": "en-US-Chirp3-HD-Orus",
        "default_edge_voice": "en-US-AndrewMultilingualNeural",
    },
}


def get_lang_config(lang: str = "de") -> dict:
    """Gibt die Sprachkonfiguration für 'de' oder 'en' zurück."""
    key = (lang or "de").strip().lower()
    if key not in LANG_CONFIGS:
        raise ValueError(f"Unbekannte Sprache '{lang}' (erlaubt: de, en).")
    return LANG_CONFIGS[key]


STOPWORDS = {
    "eine", "einem", "einer", "eines", "wird", "wurde", "werden", "haben",
    "dass", "sind", "ueber", "über", "auch", "beim", "nach", "mehr", "neue",
    "neuen", "neuer", "neues", "durch", "ihre", "ihrem", "ihren", "ihrer",
    "ihres", "diesem", "dieser", "dieses", "diesen", "gibt", "soll", "kann",
    "noch", "aber", "oder", "sowie", "sein", "seine", "seinem", "seinen",
    "seiner", "nicht", "sich", "diese", "sehr", "dann", "also", "weil",
    "wenn", "electro", "elektro", "elektroauto", "autos", "nun", "jetzt",
    "fuer", "für", "schon", "bereits", "unter", "gegen", "zwischen", "weitere",
    "with", "from", "that", "this", "will", "have", "more", "into",
    "over", "after", "their", "about", "electric", "vehicle", "vehicles",
    "plans", "launches", "starts", "first", "year", "years", "million", "billion",
}


def get_env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def get_speech_speed() -> float:
    raw = get_env("SPEECH_SPEED", "1.05")
    try:
        val = float(raw)
    except ValueError:
        val = 1.05
    return max(0.5, min(2.0, val))


def get_tts_delay_sec() -> int:
    raw = get_env("GEMINI_TTS_DELAY_SEC", "12")
    try:
        return max(0, int(raw))
    except ValueError:
        return 12


def get_max_chunk_bytes() -> int:
    raw = get_env("MAX_CHUNK_BYTES", str(MAX_CHUNK_BYTES))
    try:
        val = int(raw)
    except ValueError:
        val = MAX_CHUNK_BYTES
    return max(1000, min(8000, val))


def get_use_section_chime() -> bool:
    return get_env("USE_SECTION_CHIME", "false").lower() in ("1", "true", "yes")


def get_chime_between_news() -> bool:
    return get_env("CHIME_BETWEEN_NEWS", "false").lower() in ("1", "true", "yes")


OP3_PREFIX = "https://op3.dev/e/"


def get_enable_op3_tracking() -> bool:
    return get_env("ENABLE_OP3_TRACKING", "true").lower() in ("1", "true", "yes")


def apply_op3_prefix(audio_url: str, enabled: bool | None = None) -> str:
    """Stellt optional das OP3-Tracking-Prefix vor eine MP3-URL (ohne doppeltes Prefix)."""
    use_op3 = get_enable_op3_tracking() if enabled is None else enabled
    if not use_op3 or not audio_url or audio_url.startswith("https://op3.dev/"):
        return audio_url
    if audio_url.startswith("https://"):
        return f"{OP3_PREFIX}{audio_url[len('https://'):]}"
    return f"{OP3_PREFIX}{audio_url}"


def base_url(lang: str = "de") -> str:
    cfg = get_lang_config(lang)
    username = get_env("GITHUB_USERNAME", "wheener")
    repo_name = get_env("GITHUB_REPO_NAME", "podcast-electrive")
    return f"https://{username}.github.io/{repo_name}{cfg['url_subpath']}"


# ---------------------------------------------------------------------------
# Hilfsfunktionen für Text, Datei-Hashes und ffmpeg
# ---------------------------------------------------------------------------


def get_file_hash(path: Path) -> str:
    if not path.exists():
        return "default"
    hasher = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            hasher.update(chunk)
    return hasher.hexdigest()[:8]


def strip_html(raw_html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw_html or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def find_ffmpeg() -> str | None:
    """Sucht ein ausführbares ffmpeg-Binary und prüft dessen Startbarkeit."""
    candidates: list[str] = []
    if shutil.which("ffmpeg"):
        candidates.append("ffmpeg")
    try:
        import imageio_ffmpeg

        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass

    for bin_path in candidates:
        try:
            res = subprocess.run([bin_path, "-version"], capture_output=True, text=True)
            if res.returncode == 0:
                return bin_path
        except (OSError, PermissionError):
            continue
    return None


def get_mp3_duration_str(mp3_path: Path) -> str:
    """Ermittelt die exakte MP3-Spieldauer via mutagen mit Dateigrößen-Fallback."""
    duration_sec = 0
    try:
        from mutagen.mp3 import MP3

        audio = MP3(str(mp3_path))
        duration_sec = int(round(audio.info.length))
    except Exception:
        duration_sec = int(mp3_path.stat().st_size / 16000)

    h, rem = divmod(max(0, duration_sec), 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# Datenbank- und Sperrfrist-Logik (docs/memory.json)
# ---------------------------------------------------------------------------


def load_memory(memory_file: str = MEMORY_FILE) -> dict:
    path = Path(memory_file)
    if not path.exists():
        print("Keine Datenbank gefunden - starte mit leerem Archiv.")
        return {"archive": [], "hot_topics": {}}

    memory = json.loads(path.read_text(encoding="utf-8"))
    memory.setdefault("archive", [])
    memory.setdefault("hot_topics", {})

    cutoff = (datetime.date.today() - datetime.timedelta(days=REUSE_AFTER_DAYS)).isoformat()
    recent = sum(1 for e in memory["archive"] if e.get("date", "") >= cutoff)
    print(f"Datenbank geladen - {len(memory['archive'])} Artikel im Archiv, {recent} in Sperrfrist.")
    return memory


def save_memory(memory: dict, memory_file: str = MEMORY_FILE) -> None:
    path = Path(memory_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            existing_chirp = existing.get("chirp_chars", {})
            if isinstance(existing_chirp, dict):
                merged_chirp = dict(existing_chirp)
                for k, v in (memory.get("chirp_chars") or {}).items():
                    merged_chirp[k] = max(int(merged_chirp.get(k, 0)), int(v))
                if merged_chirp:
                    memory["chirp_chars"] = merged_chirp
        except Exception:
            pass
    path.write_text(json.dumps(memory, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Datenbank gespeichert - {len(memory['archive'])} Artikel im Archiv.")


def extract_keywords(title: str) -> set[str]:
    words = re.findall(r"\b[a-zA-ZäöüÄÖÜß0-9]{4,}\b", (title or "").lower())
    return {w for w in words if w not in STOPWORDS}


def is_too_similar(
    title: str,
    memory: dict,
    reuse_after_days: int = REUSE_AFTER_DAYS,
    similarity_threshold: int = SIMILARITY_THRESHOLD,
) -> tuple[bool, str]:
    cutoff = (datetime.date.today() - datetime.timedelta(days=reuse_after_days)).isoformat()
    title_clean = title.strip().lower()
    keywords_new = extract_keywords(title)

    for entry in memory.get("archive", []):
        if entry.get("date", "") < cutoff:
            continue
        existing_clean = entry.get("title", "").strip().lower()
        if existing_clean[:80] == title_clean[:80]:
            return True, f"Exakter Match mit '{entry['title']}' vom {entry['date']}"

        keywords_existing = extract_keywords(entry.get("title", ""))
        overlap = keywords_new & keywords_existing
        if len(overlap) >= similarity_threshold:
            return True, (
                f"Ähnliches Thema: '{entry['title']}' vom {entry['date']} "
                f"(gemeinsame Keywords: {', '.join(sorted(overlap))})"
            )
    return False, ""


def add_to_archive(
    articles: list[dict],
    memory: dict,
    episode_title: str,
    default_source: str = "electrive.net",
) -> dict:
    today = datetime.date.today().isoformat()
    for article in articles:
        memory["archive"].append(
            {
                "title": article["title"].strip(),
                "source": article.get("source", default_source),
                "topic": article.get("topic", ""),
                "url": article.get("link", ""),
                "date": today,
                "episode": episode_title,
            }
        )

    cutoff_7d = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
    hot_topics_map: dict[str, int] = {}
    for entry in memory["archive"]:
        if entry.get("date", "") >= cutoff_7d:
            for kw in extract_keywords(entry.get("title", "")):
                if len(kw) >= 5:
                    hot_topics_map[kw] = hot_topics_map.get(kw, 0) + 1
    memory["hot_topics"] = hot_topics_map
    return memory


def get_hot_topics(memory: dict, top_n: int = 5) -> list[str]:
    hot = memory.get("hot_topics", {})
    sorted_topics = sorted(hot.items(), key=lambda x: x[1], reverse=True)
    return [kw for kw, count in sorted_topics[:top_n] if count >= 2]


def get_recent_archive_titles(memory: dict, days: int = 5, limit: int = 35) -> list[str]:
    """Liefert die zuletzt behandelten Artikel-Titel als sprachübergreifende Duplikat-Sperrliste."""
    cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
    recent: list[str] = []
    seen: set[str] = set()
    for entry in reversed(memory.get("archive", [])):
        if entry.get("date", "") < cutoff:
            continue
        title = (entry.get("title") or "").strip()
        key = title.lower()
        if title and key not in seen:
            seen.add(key)
            recent.append(f"[{entry.get('date', '')}] {title}")
            if len(recent) >= limit:
                break
    return recent


# ---------------------------------------------------------------------------
# Feed-Abruf (electrive.net/feed/)
# ---------------------------------------------------------------------------


def default_max_article_age_hours(today: datetime.date | None = None) -> int:
    """Montags 84h (deckt Freitag bis Sonntag ab), Di - Fr 36h."""
    d = today or datetime.date.today()
    return 84 if d.weekday() == 0 else 36


def clean_feed_title(title: str) -> str:
    """Entfernt angehängte Quellen-Suffixe wie ' - electrive.net' oder ' - electrive.com'."""
    return re.sub(
        r"\s*[-–—|]\s*electrive\.(?:net|com)$",
        "",
        (title or "").strip(),
        flags=re.IGNORECASE,
    ).strip()


def _fetch_single_electrive_feed(
    cfg: dict,
    memory: dict,
    age_hours_limit: int,
) -> tuple[list[dict], list[dict]]:
    """Ruft einen einzelnen electrive RSS-Feed inkl. Retry & Google-News-Fallback ab."""
    feed_url = cfg["feed_url"]
    fallback_url = cfg["gnews_fallback_url"]
    source_domain = cfg["source_domain"]
    default_topic = cfg["default_topic"]
    lang_code = cfg["lang"]
    print(f"Lade News ({lang_code.upper()}) aus {feed_url} (Zeitfenster: {age_hours_limit}h) ...")

    browser_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }

    feed_content: bytes | None = None
    used_fallback = False
    last_err = "Unbekannter Fehler"

    for attempt in range(1, 4):
        try:
            resp = requests.get(
                feed_url,
                timeout=25,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; ElectriveKompaktBot/1.0)",
                    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
                },
            )
            if resp.status_code == 200 and resp.content:
                feed_content = resp.content
                break
            last_err = f"HTTP {resp.status_code}"
            if attempt < 3 and (resp.status_code >= 500 or resp.status_code == 429):
                print(f"   {source_domain}/feed/ {last_err} - warte 5s (Versuch {attempt}/3) ...")
                time.sleep(5)
                continue
            break
        except requests.RequestException as e:
            last_err = str(e)
            if attempt < 3:
                print(f"   {source_domain}/feed/ Verbindungsfehler - warte 5s (Versuch {attempt}/3) ...")
                time.sleep(5)
                continue

    feed = feedparser.parse(feed_content) if feed_content else None
    if not feed or not feed.entries:
        reason = last_err if feed_content is None else "keine Einträge im Feed"
        print(
            f"   Hinweis: {source_domain}/feed/ nicht erreichbar ({reason}) - "
            f"wechsle auf Google News Fallback (site:{source_domain}) ..."
        )
        fb_resp = requests.get(fallback_url, timeout=25, headers=browser_headers)
        fb_resp.raise_for_status()
        feed = feedparser.parse(fb_resp.content)
        used_fallback = True

    sorted_entries = sorted(
        feed.entries,
        key=lambda e: e.get("published_parsed") or (0,),
        reverse=True,
    )

    cutoff_ts = time.time() - age_hours_limit * 3600
    fresh_candidates = []
    fallback_candidates = []

    for entry in sorted_entries:
        title = clean_feed_title(entry.get("title") or "")
        if not title:
            continue
        blocked, _ = is_too_similar(title, memory)
        if blocked:
            continue

        pub_struct = entry.get("published_parsed")
        pub_ts = timegm(pub_struct) if pub_struct else None
        pub_date_str = time.strftime("%d.%m.%Y", pub_struct) if pub_struct else "Unbekannt"
        categories = [t.get("term", "").strip() for t in entry.get("tags", []) if t.get("term")]
        topic = categories[0] if categories else default_topic
        summary = "" if used_fallback else strip_html(entry.get("summary") or entry.get("description") or "")

        item = {
            "topic": topic,
            "categories": ", ".join(categories[:5]),
            "author": (entry.get("author") or "").strip(),
            "title": title,
            "summary": summary[:700],
            "source": source_domain,
            "date": pub_date_str,
            "link": (entry.get("link") or "").strip(),
        }
        fallback_candidates.append(item)
        if pub_ts is None or pub_ts >= cutoff_ts:
            fresh_candidates.append(item)

    src_label = f"Google News Fallback (site:{source_domain})" if used_fallback else f"{source_domain}/feed/"
    print(f"   Gefunden ({src_label}): {len(fresh_candidates)} frische Artikel.")
    return fresh_candidates, fallback_candidates


def merge_and_dedupe_articles(primary: list[dict], secondary: list[dict]) -> list[dict]:
    """Führt DE- und EN-Kandidaten zusammen und filtert offensichtliche Doppelmeldungen heraus."""
    merged: list[dict] = list(primary)
    seen_kw_sets = [extract_keywords(a.get("title", "")) for a in primary]
    seen_titles = {a.get("title", "").strip().lower()[:80] for a in primary}

    dropped = 0
    for item in secondary:
        title = item.get("title", "")
        title_key = title.strip().lower()[:80]
        if not title_key or title_key in seen_titles:
            dropped += 1
            continue
        kw = extract_keywords(title)
        if any(len(kw & prev_kw) >= 2 for prev_kw in seen_kw_sets):
            dropped += 1
            continue
        seen_titles.add(title_key)
        seen_kw_sets.append(kw)
        merged.append(item)

    if dropped:
        print(f"   Feed-Merge: {dropped} sprachübergreifende Doppelmeldungen gefiltert.")
    return merged


def fetch_electrive_news(
    memory: dict,
    max_age_hours: int | None = None,
    lang: str = "de",
) -> list[dict]:
    """Ruft electrive.net UND electrive.com ab, führt beide Pools zusammen und dedupliziert."""
    primary_cfg = get_lang_config(lang)
    secondary_lang = "en" if primary_cfg["lang"] == "de" else "de"
    secondary_cfg = get_lang_config(secondary_lang)
    age_hours_limit = max_age_hours if max_age_hours is not None else default_max_article_age_hours()

    p_fresh, p_fallback = _fetch_single_electrive_feed(primary_cfg, memory, age_hours_limit)
    try:
        s_fresh, s_fallback = _fetch_single_electrive_feed(secondary_cfg, memory, age_hours_limit)
    except Exception as e:
        print(f"   Hinweis: Zusatz-Feed ({secondary_cfg['source_domain']}) übersprungen ({e}).")
        s_fresh, s_fallback = [], []

    primary_pool = p_fresh if len(p_fresh) >= 8 else p_fallback[:20]
    secondary_pool = s_fresh if len(s_fresh) >= 8 else s_fallback[:15]
    articles = merge_and_dedupe_articles(primary_pool, secondary_pool)
    print(f"   Kombinierter Kandidaten-Pool ({primary_cfg['lang'].upper()} + {secondary_cfg['lang'].upper()}): {len(articles)} Artikel.")
    if not articles:
        raise RuntimeError(f"Keine neuen Artikel in {primary_cfg['source_domain']} / {secondary_cfg['source_domain']} verfügbar.")
    return articles


# ---------------------------------------------------------------------------
# LLM-Aufrufe (Gemini Free Tier Default + optional Claude)
# ---------------------------------------------------------------------------


def call_llm(prompt: str, max_tokens: int = 16384) -> str:
    provider = get_env("LLM_PROVIDER", "gemini").lower()
    if provider == "claude":
        return _call_claude(prompt, max_tokens=max_tokens)
    return _call_gemini_text(prompt, max_tokens=max_tokens)


def _call_gemini_text(prompt: str, max_tokens: int = 16384) -> str:
    api_key = get_env("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY ist nicht gesetzt.")
    primary = get_env("GEMINI_LLM_MODEL", "gemini-4-hydrogen")
    fallback_models = (
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash",
        "gemini-2.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-2.5-flash-lite",
        "gemini-4-carbon",
    )
    candidates = [primary] + [m for m in fallback_models if m != primary]
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "maxOutputTokens": max(max_tokens, 16384),
            "thinkingConfig": {"thinkingLevel": "LOW"},
        },
    }

    last_err = "Unbekannter Fehler"
    for model in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        for attempt in range(1, 3):
            try:
                r = requests.post(url, json=payload, timeout=120)
                if r.status_code == 400 and "thinkingConfig" in r.text:
                    fallback_payload = {
                        "contents": payload["contents"],
                        "generationConfig": {
                            "temperature": 0.35,
                            "maxOutputTokens": max(max_tokens, 16384),
                        },
                    }
                    r = requests.post(url, json=fallback_payload, timeout=120)
                if r.status_code in (429, 500, 503):
                    last_err = f"{model} HTTP {r.status_code}: {r.text[:250]}"
                    if attempt == 1:
                        print(f"   {model} HTTP {r.status_code} - kurzer Retry (10s) ...")
                        time.sleep(10)
                        continue
                    print(f"   Wechsle von {model} auf nächstes Fallback-Modell ...")
                    break
                if r.status_code == 404:
                    last_err = f"{model} HTTP 404"
                    print(f"   Modell {model} nicht verfügbar - probiere Fallback ...")
                    break
                if r.status_code != 200:
                    raise RuntimeError(f"Gemini Text API Fehler {r.status_code}: {r.text[:500]}")
                data = r.json()
                cand = data["candidates"][0]
                if cand.get("finishReason") == "MAX_TOKENS":
                    print(f"   Warnung: {model} erreichte MAX_TOKENS.")
                parts = cand["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if text:
                    return text
                last_err = f"{model} lieferte leeren Text"
                break
            except requests.RequestException as e:
                last_err = f"{model} Verbindungsfehler: {e}"
                if attempt == 1:
                    time.sleep(5)
                    continue
                break
    raise RuntimeError(f"Gemini Text API fehlgeschlagen ({last_err}).")


def _call_claude(prompt: str, max_tokens: int = 4096) -> str:
    api_key = get_env("CLAUDE_API_KEY")
    if not api_key:
        raise RuntimeError("CLAUDE_API_KEY ist für LLM_PROVIDER=claude nicht gesetzt.")
    model = get_env("CLAUDE_MODEL", "claude-sonnet-4-6")
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": min(max_tokens, 8192),
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=120,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Claude API Fehler {r.status_code}: {r.text[:500]}")
    return r.json()["content"][0]["text"].strip()


# ---------------------------------------------------------------------------
# Skript-Erstellung, Bereinigung & Faktencheck (Solo-Format)
# ---------------------------------------------------------------------------


def load_text_file(path_str: str, required: bool = True) -> str:
    path = Path(path_str)
    if not path.exists():
        if required:
            raise FileNotFoundError(f"Datei '{path_str}' nicht gefunden.")
        return ""
    return path.read_text(encoding="utf-8").strip()


def clean_solo_script(raw_text: str) -> str:
    """Bereinigt das Solo-Sprechskript und bewahrt Struktur-Marker."""
    cleaned_lines: list[str] = []
    accidental_speaker_re = re.compile(
        r"^\s*(?:\*{0,2}(?:Lena|Jan|Moderator|Sprecher|Host|Anchor|Narrator)\*{0,2})\s*:\s*",
        re.IGNORECASE,
    )
    marker_map = {
        "[KAPITEL]": "[KAPITEL]",
        "--- [KAPITEL] ---": "[KAPITEL]",
        "### [KAPITEL]": "[KAPITEL]",
        "[NEWS_TRENNER]": "[NEWS_TRENNER]",
        "--- [NEWS_TRENNER] ---": "[NEWS_TRENNER]",
        "[KURZNEWS_START]": "[KURZNEWS_START]",
        "--- [KURZNEWS_START] ---": "[KURZNEWS_START]",
        "[KURZ_TRENNER]": "[KURZ_TRENNER]",
        "--- [KURZ_TRENNER] ---": "[KURZ_TRENNER]",
    }
    all_markers = {"[KAPITEL]", "[NEWS_TRENNER]", "[KURZNEWS_START]", "[KURZ_TRENNER]"}

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        marker = marker_map.get(line.upper())
        if marker:
            if not cleaned_lines and marker in ("[KAPITEL]", "[NEWS_TRENNER]", "[KURZ_TRENNER]"):
                continue
            if cleaned_lines and cleaned_lines[-1] == marker:
                continue
            cleaned_lines.append(marker)
            continue

        line = re.sub(r"^#+\s*", "", line)
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
        line = re.sub(r"\*(.+?)\*", r"\1", line)
        line = re.sub(r"^\s*[-*•·]\s+", "", line)
        line = accidental_speaker_re.sub("", line)
        if re.fullmatch(r"[-*_•·\s]+", line):
            continue
        if re.match(r"^(?:hier ist das .*skript|here is the .*script)\b.*:?$", line, re.IGNORECASE):
            continue
        line = line.replace("–", "-").replace("—", "-").replace("•", "-").replace("·", "-")
        line = re.sub(r"\bID\.\s*", "ID ", line)
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            cleaned_lines.append(line)

    while cleaned_lines and cleaned_lines[0] in all_markers:
        cleaned_lines.pop(0)
    while cleaned_lines and cleaned_lines[-1] in all_markers:
        cleaned_lines.pop()

    intro_anchor_re = re.compile(
        r'^["„]?\s*(?:willkommen bei electrive|welcome to electrive)\b',
        re.IGNORECASE,
    )
    for idx, line in enumerate(cleaned_lines):
        if idx > 0 and intro_anchor_re.match(line):
            if idx <= max(10, len(cleaned_lines) // 2):
                cleaned_lines = cleaned_lines[idx:]
            break

    return "\n".join(cleaned_lines)


def parse_script_metadata(
    raw_output: str, article_count: int
) -> tuple[list[int], list[int], str, str]:
    selected_indices: list[int] = []
    quick_indices: list[int] = []
    title_tag = ""
    body_lines: list[str] = []

    for line in raw_output.splitlines():
        stripped = line.strip()
        upper = stripped.upper()
        if upper.startswith(("AUSWAHL:", "SELECTION:")):
            nums = re.findall(r"\d+", stripped.split(":", 1)[1])
            selected_indices = [int(n) - 1 for n in nums if 1 <= int(n) <= article_count]
        elif upper.startswith(("KURZNEWS:", "BRIEF:")):
            nums = re.findall(r"\d+", stripped.split(":", 1)[1])
            quick_indices = [int(n) - 1 for n in nums if 1 <= int(n) <= article_count]
        elif upper.startswith(("TITEL:", "TITLE:")):
            title_tag = stripped.split(":", 1)[1].strip().strip('"').strip("'")
        elif upper.startswith(("KURZTITEL:", "SHORT_TITLES:")):
            continue
        else:
            body_lines.append(line)

    selected_set = set(selected_indices)
    quick_indices = [i for i in quick_indices if i not in selected_set]

    return selected_indices, quick_indices, title_tag, "\n".join(body_lines).strip()


def parse_short_titles_from_raw(raw_output: str, article_count: int) -> dict[int, str]:
    """Liest optionale KURZTITEL:/SHORT_TITLES:-Zuordnungen (1=Kurzthema | 3=...) aus."""
    mapping: dict[int, str] = {}
    for line in raw_output.splitlines():
        stripped = line.strip()
        if not stripped.upper().startswith(("KURZTITEL:", "SHORT_TITLES:")):
            continue
        payload = stripped.split(":", 1)[1].strip()
        for part in re.split(r"[|;]", payload):
            m = re.match(r"^\s*(\d+)\s*[:=]\s*(.+?)\s*$", part)
            if not m:
                continue
            idx = int(m.group(1)) - 1
            label = m.group(2).strip().strip('"').strip("'")
            if 0 <= idx < article_count and label:
                mapping[idx] = label
    return mapping


def num_to_de_under_100(n: int) -> str:
    ones = [
        "null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun",
        "zehn", "elf", "zwölf", "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn",
        "achtzehn", "neunzehn",
    ]
    tens = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig", "neunzig"]
    if n < 20:
        return ones[n]
    t, o = divmod(n, 10)
    if o == 0:
        return tens[t]
    unit = "ein" if o == 1 else ones[o]
    return f"{unit}und{tens[t]}"


def format_german_ordinal_date(d: datetime.date) -> str:
    ordinals = {
        1: "ersten", 2: "zweiten", 3: "dritten", 4: "vierten", 5: "fünften",
        6: "sechsten", 7: "siebten", 8: "achten", 9: "neunten", 10: "zehnten",
        11: "elften", 12: "zwölften", 13: "dreizehnten", 14: "vierzehnten", 15: "fünfzehnten",
        16: "sechzehnten", 17: "siebzehnten", 18: "achtzehnten", 19: "neunzehnten", 20: "zwanzigsten",
        21: "einundzwanzigsten", 22: "zweiundzwanzigsten", 23: "dreiundzwanzigsten", 24: "vierundzwanzigsten",
        25: "fünfundzwanzigsten", 26: "sechsundzwanzigsten", 27: "siebenundzwanzigsten", 28: "achtundzwanzigsten",
        29: "neunundzwanzigsten", 30: "dreißigsten", 31: "einunddreißigsten",
    }
    months = {
        1: "Januar", 2: "Februar", 3: "März", 4: "April", 5: "Mai", 6: "Juni",
        7: "Juli", 8: "August", 9: "September", 10: "Oktober", 11: "November", 12: "Dezember",
    }
    year_words = f"zweitausend{num_to_de_under_100(d.year - 2000)}" if 2000 <= d.year < 2100 else str(d.year)
    return f"{ordinals[d.day]} {months[d.month]} {year_words}"


def format_english_ordinal_date(d: datetime.date) -> str:
    ordinals = {
        1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth",
        6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth", 10: "tenth",
        11: "eleventh", 12: "twelfth", 13: "thirteenth", 14: "fourteenth", 15: "fifteenth",
        16: "sixteenth", 17: "seventeenth", 18: "eighteenth", 19: "nineteenth", 20: "twentieth",
        21: "twenty-first", 22: "twenty-second", 23: "twenty-third", 24: "twenty-fourth",
        25: "twenty-fifth", 26: "twenty-sixth", 27: "twenty-seventh", 28: "twenty-eighth",
        29: "twenty-ninth", 30: "thirtieth", 31: "thirty-first",
    }
    months = {
        1: "January", 2: "February", 3: "March", 4: "April", 5: "May", 6: "June",
        7: "July", 8: "August", 9: "September", 10: "October", 11: "November", 12: "December",
    }
    ones = [
        "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
        "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
        "eighteen", "nineteen",
    ]
    tens = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]

    def _under_100(n: int) -> str:
        if n < 20:
            return ones[n]
        t, o = divmod(n, 10)
        return tens[t] if o == 0 else f"{tens[t]}-{ones[o]}"

    if 2000 <= d.year < 2100:
        rem = d.year - 2000
        year_words = "two thousand" if rem == 0 else f"twenty {'oh ' + ones[rem] if rem < 10 else _under_100(rem)}"
    else:
        year_words = str(d.year)
    return f"{months[d.month]} {ordinals[d.day]}, {year_words}"


def generate_script(
    articles: list[dict],
    prompt_config: str,
    facts: str,
    hot_topics: list[str] | None = None,
    lang: str = "de",
    recent_titles: list[str] | None = None,
) -> tuple[str, list[int], list[int], str]:
    cfg = get_lang_config(lang)
    is_en = cfg["lang"] == "en"
    print(f"Erstelle einheitliches Solo-Skript [{cfg['lang'].upper()}] (Ziel: 650 - 800 Wörter) ...")
    today = datetime.date.today()

    if is_en:
        news_text = "\n".join(
            f"{i+1}. [Source: {a['source']}] [Date: {a['date']}] [Length: {len(a['summary'].split())} words] "
            f"[Categories: {a.get('categories') or a['topic']}] {a['title']} - {a['summary']}"
            for i, a in enumerate(articles[:30])
        )
        datum = today.strftime("%Y-%m-%d")
        datum_words = format_english_ordinal_date(today)
        hot_hint = f"\nRECURRING WEEKLY TOPICS (for context): {', '.join(hot_topics)}\n" if hot_topics else ""
        recent_block = (
            "\n=== RECENTLY COVERED STORIES (STRICT BLOCKLIST - DO NOT REPEAT IN ENGLISH OR AS TRANSLATION) ===\n"
            + "\n".join(f"- {t}" for t in recent_titles)
            + "\n=== END BLOCKLIST ===\n"
            if recent_titles
            else ""
        )
        facts_block = f"\n=== VERIFIED FACT BASELINE ===\n{facts}\n=== END FACT BASELINE ===\n" if facts else ""
        prompt = f"""You are writing the complete solo spoken script for the English podcast "{cfg['podcast_title']}".
Today's date is {datum} (say exactly in the intro: "for {datum_words}").{hot_hint}{recent_block}{facts_block}
=== MODERATION GUIDELINES ===
{prompt_config}
=== END GUIDELINES ===

YOUR TASK:
1. Select 8 to at most 10 thematically diverse, NON-DUPLICATE stories (SELECTION) in one unified news briefing. The pool combines electrive.com (EN) and electrive.net (DE): if two items cover the same event in both languages, pick ONLY ONE and never report the same topic twice. ALSO NEVER select any story whose event was already covered in RECENTLY COVERED STORIES above (even if it now appears in the other language). Translate any selected German-only stories cleanly into English.
2. Total target length: 650 - 800 words (approx. 5:00 minutes at 1.0x). Dynamically size each story by its [Length: X words] and factual density:
   - Short teaser (< 50 words or single fact): 2 to 3 crisp sentences (~40 - 55 words).
   - Richer teaser (>= 50 words or multiple facts/numbers): 4 to 6 sentences (~70 - 110 words) - concrete facts first, plus 1 to 2 sober sentences explaining what this means in practice for the market, tech, or fleets (no opinion, no invented figures).
3. Open with a strictly 2-sentence Intro: sentence 1 is the greeting ("Welcome to electrive compact, your e-mobility briefing for {datum_words}, based on reporting from electrive."), and sentence 2 is one crisp topic-overview sentence naming the 3 to 4 key topics of today's episode directly before story 1.
4. Start your response with exactly these three metadata lines:
   SELECTION: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
   TITLE: Crisp episode title with normal digits (e.g. "AMG C 53", 50 - 80 chars - NEVER spell out numbers in TITLE)
   SHORT_TITLES: 1=Short core topic (2-5 words, normal digits) | 2=Short core topic | ... (one entry per selected number, skipping clickbait prefixes)
5. Do NOT use any bracketed markers ([NEWS_TRENNER], [KURZNEWS_START], [KURZ_TRENNER]) or chimes. Instead, open story 2 onward with a natural spoken topic transition (e.g. "Turning to Siemens: ...", "Next up in Hungary: ...").
6. Mention "electrive" (without .com or .net) only once in the brief intro and once in the short AI-disclosure outro ("This podcast was created entirely with artificial intelligence based on public reporting. All links to the full articles on electrive are in the show notes. Until next time.").
7. Spell out numbers, dates, currencies, and units cleanly in English words where helpful for natural TTS delivery.

AVAILABLE ITEMS:
{news_text}
"""
    else:
        news_text = "\n".join(
            f"{i+1}. [Quelle: {a['source']}] [Datum: {a['date']}] [Umfang: {len(a['summary'].split())} Wörter] "
            f"[Kategorien: {a.get('categories') or a['topic']}] {a['title']} - {a['summary']}"
            for i, a in enumerate(articles[:30])
        )
        datum = today.strftime("%d.%m.%Y")
        datum_worte = format_german_ordinal_date(today)
        hot_hint = f"\nAKTUELLE DAUERTHEMEN DER WOCHE (für Kontext): {', '.join(hot_topics)}\n" if hot_topics else ""
        recent_block = (
            "\n=== BEREITS BEHANDELTE MELDUNGEN DER LETZTEN TAGE (STRIKTE SPERRLISTE - WEDER AUF DEUTSCH NOCH ALS ENGLISCHE ÜBERSETZUNG WIEDERHOLEN) ===\n"
            + "\n".join(f"- {t}" for t in recent_titles)
            + "\n=== ENDE SPERRLISTE ===\n"
            if recent_titles
            else ""
        )
        facts_block = f"\n=== GESICHERTE FAKTENBASIS ===\n{facts}\n=== ENDE FAKTENBASIS ===\n" if facts else ""
        prompt = f"""Du schreibst das vollständige Solo-Sprechskript für den deutschen Podcast "{cfg['podcast_title']}".
Heute ist der {datum} (im Intro exakt verwenden: "für heute, den {datum_worte}").{hot_hint}{recent_block}{facts_block}
=== MODERATIONS-RICHTLINIEN ===
{prompt_config}
=== ENDE RICHTLINIEN ===

DEINE AUFGABE:
1. Wähle 8 bis maximal 10 thematisch vielfältige, NICHT-DOPPELTE Meldungen (AUSWAHL) für ein durchgängiges Nachrichten-Briefing. Der Pool vereint electrive.net (DE) und electrive.com (EN): falls zwei Meldungen dasselbe Ereignis behandeln, wähle NUR EINE davon (bevorzugt die deutsche Quelle) und berichte niemals doppelt über dasselbe Thema. Wähle AUSSERDEM KEINE Meldung aus, deren Ereignis bereits in der SPERRLISTE oben vorkam (auch dann nicht, wenn sie nun in der anderen Sprache erscheint). Übersetze ausgewählte englische Exklusiv-Meldungen flüssig ins Deutsche.
2. Gesamtumfang: ca. 650 - 800 Wörter (entspricht ca. 5:00 Minuten bei 1,0x Tempo). Steuere die Länge jedes Beitrags nach [Umfang: X Wörter] und Informationsgehalt:
   - Kurzer Teaser (< 50 Wörter oder einzelner Fakt): 2 bis 3 prägnante Sätze (~40 - 55 Wörter).
   - Ausführlicherer Teaser (>= 50 Wörter oder mehrere Fakten/Zahlen): 4 bis 6 Sätze (~70 - 110 Wörter) - erst die konkreten Fakten, danach 1 bis 2 sachliche Sätze zu "Was bedeutet das konkret?" (Einordnung für Markt, Technik oder Flotten, ohne Wertung und ohne erfundene Zahlen).
3. Beginne mit genau einem 2-Satz-Intro: Satz 1 ist die Begrüßung ("Willkommen bei electrive kompakt, dem E-Mobilitäts-Briefing für heute, den {datum_worte}, auf Basis der Meldungen von electrive."), und Satz 2 ist ein knapper Themen-Überblickssatz mit den 3 bis 4 wichtigsten Schlagworten der heutigen Ausgabe direkt vor Meldung 1.
4. Beginne exakt mit diesen drei Metadaten-Zeilen:
   AUSWAHL: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
   TITEL: Präziser Episodentitel mit normalen Ziffern (z. B. "AMG C 53", 50 - 80 Zeichen - Zahlen im TITEL NICHT ausschreiben)
   KURZTITEL: 1=Kern-Thema in 2-5 Wörtern (normale Ziffern) | 2=Kern-Thema | ... (für jede gewählte Nummer den echten Kern statt Aufhänger wie "Nach Verlusten:")
5. Setze KEINE eckigen Struktur-Marker ([NEWS_TRENNER], [KURZNEWS_START], [KURZ_TRENNER]) und keine Chimes. Beginne ab Meldung 2 jede Meldung mit einer klaren sprachlichen Themen-Überleitung am Satzanfang (z. B. "Weiter zu Siemens: ...", "Nächstes Thema: ...").
6. Nenne "electrive" (ohne .net oder .com) nur einmal im kurzen Intro und einmal im kurzen Outro inklusive KI-Hinweis ("Dieser Podcast wurde vollständig mit künstlicher Intelligenz auf Basis öffentlicher Meldungen erstellt. Alle Links zu den Artikeln auf electrive stehen in den Shownotes. Bis zur nächsten Ausgabe.").
7. Verwende echte deutsche Umlaute (ä, ö, ü, ß) und schreibe alle Zahlen, Modellziffern ("BMW iX Vier", "Xpeng L null drei"), Einheiten, Beträge und Daten als Wörter aus.

VERFÜGBARE MELDUNGEN:
{news_text}
"""
    raw = call_llm(prompt, max_tokens=16384)
    selected_indices, quick_indices, title_tag, body = parse_script_metadata(raw, len(articles))
    short_titles = parse_short_titles_from_raw(raw, len(articles))
    for idx, label in short_titles.items():
        articles[idx]["short_title"] = label
    script = clean_solo_script(body)
    print(
        f"   Auswahl: {[i + 1 for i in selected_indices]}"
        + (f" | Kurznews: {[i + 1 for i in quick_indices]}" if quick_indices else "")
        + f" | Titel: {title_tag or '(Standard)'}"
    )
    print(f"   Rohentwurf ({cfg['lang'].upper()}): {len(script.split())} Wörter.")
    return script, selected_indices, quick_indices, title_tag


def fact_check_script(
    script: str,
    articles: list[dict],
    prompt_config: str,
    facts: str,
    lang: str = "de",
) -> str:
    cfg = get_lang_config(lang)
    is_en = cfg["lang"] == "en"
    print(f"Starte chirurgischen Faktencheck [{cfg['lang'].upper()}] ...")
    today = datetime.date.today()
    news_text = "\n\n".join(
        f"[Date: {a['date']}]\nTitle: {a['title']}\nContent: {a['summary']}"
        for a in articles
    )

    if is_en:
        datum_words = format_english_ordinal_date(today)
        prompt = f"""You are the fact checker for the English solo podcast "{cfg['podcast_title']}".
Today's publication date for the intro: "{datum_words}".
Perform a SURGICAL FACT CHECK - do NOT shorten or add filler paragraphs to change the script's natural length.

=== VERIFIED FACT BASELINE ===
{facts}

=== SOURCE ITEMS ===
{news_text}

=== DRAFT SCRIPT ===
{script}

=== CHECK RULES ===
1. Fix demonstrably wrong numbers, units, company names, locations, or dates/years against the source items.
2. Remove or correct claims supported by neither the source items nor the fact baseline, while keeping brief, sober industry-context explanations ("what this means in practice") intact as long as they state no unverified numbers or specific deals.
3. Ensure numbers, units, percentages, and dates remain cleanly readable for English TTS.
4. Keep pure spoken text without speaker prefixes, without Markdown, without bracketed chime markers, and without repeated "According to electrive.com" phrasing.
5. Keep the 1-sentence topic overview in the Intro intact and verify that its topics match the stories actually covered in the script.
6. Keep the short AI-generation disclosure sentence in the Outro intact.
7. Output ONLY the corrected spoken script itself, starting directly with "Welcome to electrive compact". Do NOT include any preamble, summary of checks, list of edits, or meta-commentary before or after the script.
"""
    else:
        datum = today.strftime("%d.%m.%Y")
        datum_worte = format_german_ordinal_date(today)
        prompt = f"""Du bist der Faktenprüfer für den deutschen Solo-Podcast "{cfg['podcast_title']}".
Heutiges Ausgabedatum für das Intro: {datum} ("für heute, den {datum_worte}").
Führe eine CHIRURGISCHE FAKTENPRÜFUNG durch - kürze den Text NICHT pauschal ein und füge keine Füllsätze hinzu.

=== GESICHERTE FAKTENBASIS ===
{facts}

=== ORIGINAL-MELDUNGEN ===
{news_text}

=== ZU PRÜFENDES SKRIPT ===
{script}

=== PRÜFREGELN ===
1. Korrigiere nachweislich falsche Zahlen, Einheiten, Firmennamen, Orte oder Datums- bzw. Jahreszahlen (z. B. Zahlendreher wie zweitausendsechsundvierzig statt zweitausendsechsundzwanzig) gegen die Original-Meldungen.
2. Entferne oder korrigiere erfundene Behauptungen/Zahlen, behalte aber kurze, sachliche Branchen-Einordnungen ("Was bedeutet das konkret?") bei, solange darin keine unbelegten Zahlen oder Verträge behauptet werden.
3. Stelle sicher, dass alle Zahlen, Einheiten, Prozentwerte und Daten als deutsche Wörter mit echten Umlauten (ä, ö, ü, ß) ausgeschrieben sind.
4. Behalte reinen Sprechtext ohne Sprechernamen, ohne Markdown, ohne Chime-Marker und ohne wiederholte "Wie electrive.net berichtet"-Phrasen.
5. Behalte den knappen 1-Satz-Themenüberblick im Intro bei und stelle sicher, dass die genannten Themen exakt zu den tatsächlich behandelten Meldungen im Skript passen.
6. Behalte den Hinweis im Outro bei, dass der Podcast mit künstlicher Intelligenz erstellt wurde.
7. Gib AUSSCHLIESSLICH das korrigierte, reine Sprechskript zurück - beginnend direkt mit "Willkommen bei electrive kompakt". Keinerlei Vorwort, keine Zusammenfassung der Prüfungen, keine Änderungsliste und keine Meta-Kommentare vor oder nach dem Skript.
"""
    raw_checked = call_llm(prompt, max_tokens=16384)
    checked = clean_solo_script(raw_checked)
    if len(checked.split()) < max(150, int(len(script.split()) * 0.70)):
        print("   Warnung: Faktencheck kürzte das Skript unerwartet stark - behalte Erstentwurf.")
        return script
    print(f"   Faktencheck ({cfg['lang'].upper()}) abgeschlossen ({len(checked.split())} Wörter).")
    return checked


# ---------------------------------------------------------------------------
# Chunking & Audio-Synthese (Gemini 3.8 Flash TTS + Edge-TTS Fallback)
# ---------------------------------------------------------------------------


def _split_long_paragraph(text: str, max_bytes: int) -> list[str]:
    if len(text.encode("utf-8")) <= max_bytes:
        return [text]

    sentences = re.split(r"(?<=[.!?])\s+", text)
    chunks: list[str] = []
    current = ""
    for sent in sentences:
        candidate = f"{current} {sent}".strip() if current else sent
        if len(candidate.encode("utf-8")) <= max_bytes:
            current = candidate
        else:
            if current:
                chunks.append(current)
            if len(sent.encode("utf-8")) <= max_bytes:
                current = sent
            else:
                buf = ""
                for w in sent.split():
                    cand_w = f"{buf} {w}".strip() if buf else w
                    if len(cand_w.encode("utf-8")) <= max_bytes:
                        buf = cand_w
                    else:
                        if buf:
                            chunks.append(buf)
                        buf = w
                current = buf
    if current:
        chunks.append(current)
    return chunks


def _pack_lines_into_chunks(lines: list[str], max_bytes: int) -> list[str]:
    paragraphs: list[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped:
            paragraphs.extend(_split_long_paragraph(stripped, max_bytes))

    chunks: list[str] = []
    current_parts: list[str] = []
    for para in paragraphs:
        candidate = "\n".join(current_parts + [para])
        if len(candidate.encode("utf-8")) <= max_bytes:
            current_parts.append(para)
        else:
            if current_parts:
                chunks.append("\n".join(current_parts))
            current_parts = [para]
    if current_parts:
        chunks.append("\n".join(current_parts))
    return chunks


def chunk_script_sections(
    script: str,
    max_bytes: int | None = None,
    chime_between_news: bool | None = None,
    chime_between_kurznews: bool | None = None,
    use_section_chime: bool | None = None,
) -> list[tuple[str, str]]:
    """
    Teilt das Skript in typisierte Audio-Schritte:
      ("text", chunk_str), optional ("news_chime", "") und ("section_chime", "") bei [KURZNEWS_START].
    Standardmäßig gibt es keine Chimes zwischen Top-News (sprachliche Überleitungen), und
    MAX_CHUNK_BYTES=3500 bündelt das Skript auf minimal wenige TTS-Calls (typisch 2 Calls).
    """
    chunk_limit = max_bytes if max_bytes is not None else get_max_chunk_bytes()
    emit_section_chime = (
        use_section_chime if use_section_chime is not None else get_use_section_chime()
    )
    if chime_between_news is not None:
        emit_news_chime = chime_between_news
    elif chime_between_kurznews is not None:
        emit_news_chime = chime_between_kurznews
    else:
        emit_news_chime = get_chime_between_news()

    items: list[tuple[str, str]] = []
    if "[KURZNEWS_START]" in script and emit_section_chime:
        main_part, kurz_part = script.split("[KURZNEWS_START]", 1)
    else:
        main_part = script.replace("[KURZNEWS_START]", "\n")
        kurz_part = ""

    if emit_news_chime:
        story_blocks = [b.strip() for b in main_part.split("[NEWS_TRENNER]") if b.strip()]
        for b_idx, block in enumerate(story_blocks):
            if b_idx > 0:
                items.append(("news_chime", ""))
            clean_lines = [l for l in block.splitlines() if l.strip() not in ("[KAPITEL]", "[KURZ_TRENNER]")]
            for chunk in _pack_lines_into_chunks(clean_lines, chunk_limit):
                items.append(("text", chunk))
    else:
        clean_lines = [
            l for l in main_part.splitlines()
            if l.strip() not in ("[NEWS_TRENNER]", "[KAPITEL]", "[KURZ_TRENNER]")
        ]
        for chunk in _pack_lines_into_chunks(clean_lines, chunk_limit):
            items.append(("text", chunk))

    if kurz_part.strip():
        items.append(("section_chime", ""))
        if emit_news_chime:
            kurz_blocks = [k.strip() for k in kurz_part.split("[KURZ_TRENNER]") if k.strip()]
            for k_idx, kb in enumerate(kurz_blocks):
                if k_idx > 0:
                    items.append(("news_chime", ""))
                clean_lines = [l for l in kb.splitlines() if l.strip() not in ("[KAPITEL]", "[NEWS_TRENNER]")]
                for chunk in _pack_lines_into_chunks(clean_lines, chunk_limit):
                    items.append(("text", chunk))
        else:
            clean_kurz = [
                l for l in kurz_part.splitlines()
                if l.strip() not in ("[KURZ_TRENNER]", "[KAPITEL]", "[NEWS_TRENNER]")
            ]
            for chunk in _pack_lines_into_chunks(clean_kurz, chunk_limit):
                items.append(("text", chunk))

    return items


def chunk_script(script: str, max_bytes: int | None = None) -> list[str]:
    """Kompatibilitäts-Helper: gibt nur die Text-Chunks zurück."""
    return [val for kind, val in chunk_script_sections(script, max_bytes=max_bytes) if kind == "text"]


def find_asset_path(stem: str) -> Path | None:
    for ext in (".mp3", ".wav"):
        candidate = Path(f"{stem}{ext}")
        if candidate.exists():
            return candidate
    return None


def _decode_audio_to_pcm24k(audio_path: Path) -> bytes:
    """Konvertiert ein Audio-Asset in 24kHz 16-bit Mono PCM für nahtloses Splicing."""
    ffmpeg_bin = find_ffmpeg()
    if ffmpeg_bin:
        res = subprocess.run(
            [
                ffmpeg_bin, "-y", "-i", str(audio_path.resolve()),
                "-f", "s16le", "-acodec", "pcm_s16le", "-ar", "24000", "-ac", "1", "-",
            ],
            capture_output=True,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout
    return b""


def extract_pcm24k_from_inline_data(raw_bytes: bytes, mime_type: str = "") -> bytes:
    """Extrahiert reine 24kHz PCM-Frames aus audio/wav (mit RIFF-Header) oder rohem audio/L16."""
    if not raw_bytes:
        return b""
    if "wav" in (mime_type or "").lower() or raw_bytes[:4] == b"RIFF":
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != 24000:
                raise RuntimeError(
                    f"Unerwartetes WAV-Format von TTS: "
                    f"{wf.getnchannels()}ch, {wf.getsampwidth()}B, {wf.getframerate()}Hz"
                )
            return wf.readframes(wf.getnframes())
    return raw_bytes


def resolve_gemini_tts_settings(lang: str = "de") -> tuple[list[str], str]:
    """Ermittelt sprachspezifisches Gemini-TTS-Modell samt Fallback-Kette und Stimme."""
    cfg = get_lang_config(lang)
    if cfg["lang"] == "en":
        primary = get_env("GEMINI_TTS_MODEL_EN") or cfg["default_tts_model"]
        voice_name = get_env("GEMINI_VOICE_NAME_EN") or get_env("GEMINI_VOICE_NAME") or cfg["default_gemini_voice"]
    else:
        primary = get_env("GEMINI_TTS_MODEL_DE") or get_env("GEMINI_TTS_MODEL") or cfg["default_tts_model"]
        voice_name = get_env("GEMINI_VOICE_NAME_DE") or get_env("GEMINI_VOICE_NAME") or cfg["default_gemini_voice"]

    candidates = [primary] + [m for m in cfg["fallback_tts_models"] if m != primary]
    return candidates, voice_name


def resolve_edge_voice(lang: str = "de") -> str:
    """Ermittelt die sprachspezifische Edge-TTS-Stimme ohne Vermischung zwischen DE und EN."""
    cfg = get_lang_config(lang)
    if cfg["lang"] == "en":
        return get_env("EDGE_VOICE_NAME_EN") or cfg["default_edge_voice"]
    return get_env("EDGE_VOICE_NAME_DE") or get_env("EDGE_VOICE_NAME") or cfg["default_edge_voice"]


def synthesize_gemini_tts(
    sections: list[tuple[str, str]] | list[str],
    output_wav_path: Path,
    lang: str = "de",
) -> None:
    """Synthetisiert Solo-Chunks über Gemini 3.8 TTS (mit einheitlichem Modell-Fallback) in WAV."""
    api_key = get_env("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY fehlt für Gemini TTS.")

    candidate_models, voice_name = resolve_gemini_tts_settings(lang)
    delay_sec = get_tts_delay_sec()
    is_en = get_lang_config(lang)["lang"] == "en"

    norm_sections: list[tuple[str, str]] = [
        ("text", s) if isinstance(s, str) else s for s in sections
    ]
    text_total = sum(1 for k, _ in norm_sections if k == "text")

    chapter_silence = b"\x00" * int(24000 * 2 * 0.45)
    news_pad = b"\x00" * int(24000 * 2 * 0.28)
    section_pad = b"\x00" * int(24000 * 2 * 0.32)

    section_chime_path = find_asset_path("section_chime")
    section_chime_pcm = _decode_audio_to_pcm24k(section_chime_path) if section_chime_path else b""

    news_chime_path = find_asset_path("news_chime") or find_asset_path("kurz_chime")
    news_chime_pcm = _decode_audio_to_pcm24k(news_chime_path) if news_chime_path else b""

    # Modellwahl anhand Chunk 1 festlegen und für die gesamte Episode beibehalten (kein Stimm-Mix!)
    last_err = "Unbekannter Fehler"
    for model in candidate_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        all_pcm = bytearray()
        text_idx = 0
        model_failed_early = False

        for kind, content in norm_sections:
            if kind == "news_chime":
                if news_chime_pcm:
                    all_pcm.extend(news_pad)
                    all_pcm.extend(news_chime_pcm)
                    all_pcm.extend(news_pad)
                else:
                    all_pcm.extend(chapter_silence)
                continue

            if kind == "section_chime":
                if section_chime_pcm:
                    all_pcm.extend(section_pad)
                    all_pcm.extend(section_chime_pcm)
                    all_pcm.extend(section_pad)
                else:
                    all_pcm.extend(chapter_silence)
                continue

            text_idx += 1
            print(
                f"   Gemini TTS ({model}) Chunk {text_idx}/{text_total} "
                f"({len(content.encode('utf-8'))} Bytes, Stimme: {voice_name}) ..."
            )
            if "2.5" in model:
                direction = (
                    "Read briskly as a calm English news anchor without dramatic over-emphasis:"
                    if is_en
                    else "Lies als ruhiger deutscher Nachrichtensprecher zügig und ohne Überbetonung:"
                )
                prompt_text = f"{direction}\n\n{content}"
            else:
                # Gemini 3.8 Flash TTS erhält reinen Sprechtext ohne Regie-Anweisungen
                prompt_text = content

            payload = {
                "contents": [{"parts": [{"text": prompt_text}]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {
                            "prebuiltVoiceConfig": {
                                "voiceName": voice_name,
                            }
                        }
                    },
                },
            }

            pcm_bytes = None
            for attempt in range(1, 4):
                try:
                    r = requests.post(url, json=payload, timeout=180)
                    if r.status_code in (400, 404):
                        last_err = f"{model} HTTP {r.status_code}: {r.text[:250]}"
                        if text_idx == 1:
                            print(f"   Modell {model} nicht nutzbar ({r.status_code}) - probiere nächstes Modell ...")
                            model_failed_early = True
                            break
                        raise RuntimeError(last_err)
                    if r.status_code in (429, 500, 503):
                        last_err = f"{model} HTTP {r.status_code}: {r.text[:250]}"
                        if attempt < 3:
                            wait = 25 * attempt
                            print(f"   {model} HTTP {r.status_code} - warte {wait}s ...")
                            time.sleep(wait)
                            continue
                        print(f"   {model} HTTP {r.status_code} nach Retries in Chunk {text_idx} - wechsle Modell von vorne ...")
                        model_failed_early = True
                        break
                    if r.status_code != 200:
                        raise RuntimeError(f"{model} Fehler {r.status_code}: {r.text[:300]}")

                    data = r.json()
                    inline = data["candidates"][0]["content"]["parts"][0]["inlineData"]
                    raw_audio = base64.b64decode(inline["data"])
                    pcm_bytes = extract_pcm24k_from_inline_data(raw_audio, inline.get("mimeType", ""))
                    break
                except (KeyError, IndexError, requests.RequestException) as e:
                    last_err = f"{model} Antwortfehler: {e}"
                    if attempt < 3:
                        time.sleep(10 * attempt)
                        continue
                    if text_idx == 1:
                        model_failed_early = True
                        break
                    raise RuntimeError(last_err) from e

            if model_failed_early:
                break
            if not pcm_bytes:
                raise RuntimeError(f"Leere Audio-Antwort in Chunk {text_idx} ({model}).")

            if text_idx > 1 and not (all_pcm.endswith(news_pad) or all_pcm.endswith(section_pad)):
                all_pcm.extend(chapter_silence)
            all_pcm.extend(pcm_bytes)

            if text_idx < text_total and delay_sec > 0:
                print(f"   Warte {delay_sec}s für Free-Tier Limit ...")
                time.sleep(delay_sec)

        if not model_failed_early and all_pcm:
            output_wav_path.parent.mkdir(parents=True, exist_ok=True)
            with wave.open(str(output_wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(bytes(all_pcm))

            dur_sec = round(len(all_pcm) / (24000 * 2), 1)
            print(f"   Gemini TTS ({model}) Audio gespeichert: {output_wav_path} ({dur_sec}s roh)")
            return

    raise RuntimeError(f"Alle Gemini TTS-Modelle fehlgeschlagen ({last_err}).")


def _load_gcp_service_account() -> dict:
    """Lädt Google-Cloud-Service-Account-Daten aus Env-JSON oder lokaler Datei."""
    inline_json = get_env("GOOGLE_CLOUD_TTS_JSON")
    if inline_json:
        return json.loads(inline_json)
    for var_name in ("GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CLOUD_TTS_KEY_FILE"):
        cred_path = get_env(var_name)
        if cred_path and Path(cred_path).exists():
            return json.loads(Path(cred_path).read_text(encoding="utf-8"))
    raise RuntimeError(
        "Google Cloud TTS Credentials fehlen (GOOGLE_CLOUD_TTS_JSON oder GOOGLE_APPLICATION_CREDENTIALS)."
    )


def _get_gcp_access_token(sa: dict) -> str:
    """Erzeugt ein kurzlebiges OAuth2 Access-Token für Google Cloud Text-to-Speech."""
    import jwt

    now = int(time.time())
    signed_jwt = jwt.encode(
        {
            "iss": sa["client_email"],
            "scope": "https://www.googleapis.com/auth/cloud-platform",
            "aud": sa["token_uri"],
            "iat": now,
            "exp": now + 3600,
        },
        sa["private_key"],
        algorithm="RS256",
    )
    resp = requests.post(
        sa["token_uri"],
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": signed_jwt},
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


def resolve_chirp_voice(lang: str = "de") -> tuple[str, str]:
    """Ermittelt Chirp-3-HD-Stimmname und Sprachcode für DE oder EN."""
    cfg = get_lang_config(lang)
    if cfg["lang"] == "en":
        voice_name = get_env("CHIRP_VOICE_NAME_EN") or cfg["default_chirp_voice"]
    else:
        voice_name = get_env("CHIRP_VOICE_NAME_DE") or get_env("CHIRP_VOICE_NAME") or cfg["default_chirp_voice"]
    parts = voice_name.split("-")
    lang_code = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else ("en-US" if cfg["lang"] == "en" else "de-DE")
    return lang_code, voice_name


def get_max_chirp_chars_per_month() -> int:
    raw = get_env("MAX_CHIRP_CHARS_PER_MONTH", str(DEFAULT_MAX_CHIRP_CHARS_PER_MONTH))
    try:
        return max(10000, int(raw))
    except ValueError:
        return DEFAULT_MAX_CHIRP_CHARS_PER_MONTH


def load_custom_pronunciations(lang: str = "de") -> list[dict]:
    """Lädt optionale Chirp-3-Aussprache-Regeln (ohne Kommentarfelder) aus JSON."""
    cfg = get_lang_config(lang)
    file_name = cfg.get("pronunciations_file", "")
    if not file_name:
        return []
    path = Path(file_name)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"   Warnung: Konnte {path} nicht laden ({e}) - fahre ohne Aussprache-Liste fort.")
        return []
    if not isinstance(raw, list):
        return []
    cleaned: list[dict] = []
    seen_lower: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        phrase = str(item.get("phrase", "")).strip()
        pronunciation = str(item.get("pronunciation", "")).strip()
        encoding = str(item.get("phoneticEncoding", "PHONETIC_ENCODING_IPA")).strip() or "PHONETIC_ENCODING_IPA"
        if phrase and pronunciation and phrase.lower() not in seen_lower:
            seen_lower.add(phrase.lower())
            cleaned.append(
                {
                    "phrase": phrase,
                    "phoneticEncoding": encoding,
                    "pronunciation": pronunciation,
                }
            )
    return cleaned


def select_matching_pronunciations(text: str, entries: list[dict]) -> list[dict]:
    """Filtert nur die Aussprache-Regeln heraus, deren Phrase im aktuellen Chunk vorkommt."""
    if not text or not entries:
        return []
    matched: list[dict] = []
    seen_lower: set[str] = set()
    for entry in entries:
        phrase = entry.get("phrase", "")
        if not phrase or phrase.lower() in seen_lower:
            continue
        pattern = rf"(?<![A-Za-zÄÖÜäöüß0-9]){re.escape(phrase)}(?![A-Za-zÄÖÜäöüß0-9])"
        flags = re.IGNORECASE if len(phrase) >= 4 else 0
        if re.search(pattern, text, flags=flags):
            seen_lower.add(phrase.lower())
            matched.append(entry)
    return matched


def synthesize_chirp3_tts(
    sections: list[tuple[str, str]] | list[str],
    output_wav_path: Path,
    lang: str = "de",
) -> None:
    """Synthetisiert Solo-Chunks über Google Cloud Chirp 3 HD in 24kHz WAV."""
    norm_sections: list[tuple[str, str]] = [
        ("text", s) if isinstance(s, str) else s for s in sections
    ]
    text_chunks = [content for kind, content in norm_sections if kind == "text" and content.strip()]
    if not text_chunks:
        raise RuntimeError("Keine Text-Chunks für Chirp 3 HD vorhanden.")

    episode_chars = sum(len(c) for c in text_chunks)
    max_monthly = get_max_chirp_chars_per_month()
    cfg = get_lang_config(lang)
    mem_path = Path(cfg["memory_file"])
    used_month = 0
    month_key = datetime.date.today().strftime("%Y-%m")
    if mem_path.exists():
        try:
            mem_data = json.loads(mem_path.read_text(encoding="utf-8"))
            used_month = int(mem_data.get("chirp_chars", {}).get(month_key, 0))
        except Exception:
            used_month = 0
    if used_month + episode_chars > max_monthly:
        raise RuntimeError(
            f"Chirp-3-HD-Monatslimit erreicht ({used_month + episode_chars} > {max_monthly} Zeichen)."
        )

    sa = _load_gcp_service_account()
    token = _get_gcp_access_token(sa)
    lang_code, voice_name = resolve_chirp_voice(lang)
    speed = get_speech_speed()
    all_pronunciations = load_custom_pronunciations(lang)

    pause_silence = b"\x00" * int(24000 * 2 * 0.35)
    all_pcm = bytearray()
    url = "https://texttospeech.googleapis.com/v1/text:synthesize"
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    for idx, content in enumerate(text_chunks, start=1):
        tts_text = re.sub(r"\bID\.\s*", "ID ", content)
        matched_pronunciations = select_matching_pronunciations(tts_text, all_pronunciations)
        pron_hint = f", +{len(matched_pronunciations)} Aussprache-Regeln" if matched_pronunciations else ""
        print(
            f"   Chirp 3 HD ({voice_name}, rate={speed:.2f}) Chunk {idx}/{len(text_chunks)} "
            f"({len(tts_text.encode('utf-8'))} Bytes, {len(tts_text)} Zeichen{pron_hint}) ..."
        )
        input_payload: dict = {"text": tts_text}
        if matched_pronunciations:
            input_payload["customPronunciations"] = {"pronunciations": matched_pronunciations}

        payload = {
            "input": input_payload,
            "voice": {"languageCode": lang_code, "name": voice_name},
            "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000, "speakingRate": speed},
        }
        r = requests.post(url, headers=headers, json=payload, timeout=60)
        if r.status_code == 400 and matched_pronunciations:
            print(f"   Warnung: customPronunciations abgelehnt ({r.text[:200]}) - wiederhole ohne Aussprache-Regeln ...")
            fallback_payload = {
                "input": {"text": tts_text},
                "voice": {"languageCode": lang_code, "name": voice_name},
                "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000, "speakingRate": speed},
            }
            r = requests.post(url, headers=headers, json=fallback_payload, timeout=60)
        if r.status_code != 200:
            raise RuntimeError(f"Cloud TTS Fehler {r.status_code}: {r.text[:300]}")
        wav_bytes = base64.b64decode(r.json()["audioContent"])
        pcm_bytes = extract_pcm24k_from_inline_data(wav_bytes, "audio/wav")
        if idx > 1:
            all_pcm.extend(pause_silence)
        all_pcm.extend(pcm_bytes)

    output_wav_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(output_wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(24000)
        wf.writeframes(bytes(all_pcm))

    dur_sec = round(len(all_pcm) / (24000 * 2), 1)
    try:
        mem_data = json.loads(mem_path.read_text(encoding="utf-8")) if mem_path.exists() else {"archive": [], "hot_topics": {}}
        chirp_map = mem_data.setdefault("chirp_chars", {})
        chirp_map[month_key] = int(chirp_map.get(month_key, 0)) + episode_chars
        mem_path.parent.mkdir(parents=True, exist_ok=True)
        mem_path.write_text(json.dumps(mem_data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    print(f"   Chirp 3 HD ({voice_name}) Audio gespeichert: {output_wav_path} ({dur_sec}s roh, {episode_chars} Zeichen)")


def parse_edge_events(
    script: str,
    use_section_chime: bool | None = None,
) -> list[tuple[str, str]]:
    """Zerlegt das Skript in Sprach-Blöcke, Pausen und optionalen Sektions-Chime für Edge-TTS."""
    emit_section_chime = (
        use_section_chime if use_section_chime is not None else get_use_section_chime()
    )
    events: list[tuple[str, str]] = []
    buf: list[str] = []

    def flush_buf() -> None:
        if buf:
            text = re.sub(r"\s+", " ", " ".join(buf)).strip()
            if text:
                events.append(("text", text))
            buf.clear()

    for raw_line in script.splitlines():
        s = raw_line.strip()
        if not s:
            continue
        if s in ("[KAPITEL]", "[NEWS_TRENNER]", "[KURZ_TRENNER]"):
            flush_buf()
            events.append(("pause", ""))
        elif s == "[KURZNEWS_START]":
            flush_buf()
            events.append(("section_chime" if emit_section_chime else "pause", ""))
        else:
            buf.append(s)
    flush_buf()
    return events


async def _edge_render_texts(texts: list[str], temp_dir: Path, voice: str, rate_str: str) -> list[Path]:
    import edge_tts

    segment_paths: list[Path] = []
    for idx, text in enumerate(texts):
        seg_path = temp_dir / f"seg_{idx:03d}.mp3"
        comm = edge_tts.Communicate(text, voice, rate=rate_str)
        await comm.save(str(seg_path))
        segment_paths.append(seg_path)
    return segment_paths


def synthesize_edge_tts_solo(script: str, output_mp3_path: Path, lang: str = "de") -> None:
    """Rendert Solo-Sektionen über edge-tts mit kurzen Sprachpausen und optionalem Sektions-Chime."""
    events = parse_edge_events(script)
    text_items = [val for kind, val in events if kind == "text"]
    if not text_items:
        raise RuntimeError("Kein Text für Edge-TTS gefunden.")

    voice = resolve_edge_voice(lang)
    speed = get_speech_speed()
    pct = int(round((speed - 1.0) * 100))
    rate_str = f"{pct:+d}%"
    print(f"   Edge-TTS Solo [{lang.upper()}] rendert {len(text_items)} Segmente (Stimme: {voice}, Rate: {rate_str}) ...")
    output_mp3_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        text_mp3s = asyncio.run(_edge_render_texts(text_items, tmp_dir, voice, rate_str))
        ffmpeg_bin = find_ffmpeg()

        if ffmpeg_bin:
            pause_02 = tmp_dir / "pause_02.mp3"
            sec_mp3 = tmp_dir / "sec_chime.mp3"

            subprocess.run(
                [ffmpeg_bin, "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "0.28", "-codec:a", "libmp3lame", "-b:a", "48k", str(pause_02)],
                capture_output=True, check=False,
            )

            sec_src = find_asset_path("section_chime")
            if sec_src:
                subprocess.run(
                    [ffmpeg_bin, "-y", "-i", str(sec_src), "-ar", "24000", "-ac", "1", "-ab", "48k", "-codec:a", "libmp3lame", str(sec_mp3)],
                    capture_output=True, check=False,
                )

            concat_lines: list[str] = []
            text_iter = iter(text_mp3s)
            for kind, _ in events:
                if kind == "text":
                    p = next(text_iter)
                    concat_lines.append(f"file '{p.as_posix()}'")
                elif kind == "pause" and pause_02.exists():
                    concat_lines.append(f"file '{pause_02.as_posix()}'")
                elif kind == "section_chime" and sec_mp3.exists():
                    if pause_02.exists():
                        concat_lines.append(f"file '{pause_02.as_posix()}'")
                    concat_lines.append(f"file '{sec_mp3.as_posix()}'")
                    if pause_02.exists():
                        concat_lines.append(f"file '{pause_02.as_posix()}'")

            list_file = tmp_dir / "concat.txt"
            list_file.write_text("\n".join(concat_lines), encoding="utf-8")
            res = subprocess.run(
                [
                    ffmpeg_bin, "-y", "-f", "concat", "-safe", "0",
                    "-i", str(list_file), "-c", "copy", str(output_mp3_path),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and output_mp3_path.exists():
                print(f"   Edge-TTS Solo zusammengefügt: {output_mp3_path}")
                return

        with open(output_mp3_path, "wb") as out_f:
            for p in text_mp3s:
                out_f.write(p.read_bytes())
        print(f"   Edge-TTS Solo gespeichert: {output_mp3_path}")


def find_jingle_path() -> Path | None:
    return find_asset_path("jingle")


def master_audio(speech_path: Path, final_output_path: Path, apply_tempo: bool = True) -> Path:
    """Kombiniert Sprache (mit optionalem atempo) + Jingle + EBU R128 loudnorm via ffmpeg."""
    final_output_path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = find_ffmpeg()
    jingle_path = find_jingle_path()
    speed = get_speech_speed()

    if not ffmpeg_bin:
        target = final_output_path.with_suffix(speech_path.suffix)
        shutil.copy(speech_path, target)
        print(f"   Warnung: ffmpeg nicht verfügbar - Roh-Audio gespeichert: {target}")
        return target

    tempo_filter = f"atempo={speed:.2f}," if (apply_tempo and abs(speed - 1.0) >= 0.02) else ""
    tempo_label = f"atempo={speed:.2f} + " if tempo_filter else ""

    if jingle_path and jingle_path.exists():
        print(f"Mastere Audio ({tempo_label}Jingle {jingle_path.name} + loudnorm) ...")
        cmd = [
            ffmpeg_bin, "-y",
            "-i", str(jingle_path.resolve()),
            "-i", str(speech_path.resolve()),
            "-i", str(jingle_path.resolve()),
            "-filter_complex",
            "[0:a]aformat=sample_rates=44100:channel_layouts=mono,volume=0.55[j1];"
            f"[1:a]{tempo_filter}aformat=sample_rates=44100:channel_layouts=mono,volume=1.0[sp];"
            "[2:a]aformat=sample_rates=44100:channel_layouts=mono,volume=0.55[j2];"
            "[j1][sp][j2]concat=n=3:v=0:a=1[mixed];"
            "[mixed]loudnorm=I=-16:TP=-1.5:LRA=11[out]",
            "-map", "[out]",
            "-ar", "44100",
            "-ab", "128k",
            "-codec:a", "libmp3lame",
            str(final_output_path),
        ]
    else:
        print(f"Mastere Audio ({tempo_label}loudnorm ohne Jingle) ...")
        cmd = [
            ffmpeg_bin, "-y",
            "-i", str(speech_path.resolve()),
            "-af", f"{tempo_filter}loudnorm=I=-16:TP=-1.5:LRA=11",
            "-ar", "44100",
            "-ab", "128k",
            "-codec:a", "libmp3lame",
            str(final_output_path),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg Mastering fehlgeschlagen:\n{res.stderr[-500:]}")

    size_kb = final_output_path.stat().st_size // 1024
    print(f"   Fertige Episode gespeichert: {final_output_path} ({size_kb} KB)")
    return final_output_path


def generate_audio_pipeline(
    script: str,
    final_output_path: Path,
    tts_provider_override: str | None = None,
    lang: str = "de",
) -> Path:
    provider = (tts_provider_override or get_env("TTS_PROVIDER", "chirp3")).lower()
    fallback = get_env("TTS_FALLBACK", "edge").lower()

    speech_tmp_wav = final_output_path.with_name(final_output_path.stem + "_speech.wav")
    speech_tmp_mp3 = final_output_path.with_name(final_output_path.stem + "_speech.mp3")

    try:
        if provider == "chirp3":
            sections = chunk_script_sections(script, max_bytes=get_max_chunk_bytes())
            if not any(k == "text" for k, _ in sections):
                raise RuntimeError("Keine Text-Chunks für Chirp 3 HD erzeugt.")
            try:
                synthesize_chirp3_tts(sections, speech_tmp_wav, lang=lang)
                return master_audio(speech_tmp_wav, final_output_path, apply_tempo=False)
            except Exception as chirp_err:
                if get_env("GEMINI_API_KEY"):
                    print(f"   Chirp 3 HD nicht verfügbar ({chirp_err}) - wechsle auf Gemini TTS Fallback ...")
                    synthesize_gemini_tts(sections, speech_tmp_wav, lang=lang)
                    return master_audio(speech_tmp_wav, final_output_path, apply_tempo=True)
                raise
        elif provider == "gemini":
            sections = chunk_script_sections(script, max_bytes=get_max_chunk_bytes())
            if not any(k == "text" for k, _ in sections):
                raise RuntimeError("Keine Text-Chunks für Gemini TTS erzeugt.")
            synthesize_gemini_tts(sections, speech_tmp_wav, lang=lang)
            return master_audio(speech_tmp_wav, final_output_path, apply_tempo=True)
        elif provider == "edge":
            synthesize_edge_tts_solo(script, speech_tmp_mp3, lang=lang)
            return master_audio(speech_tmp_mp3, final_output_path, apply_tempo=False)
        else:
            raise ValueError(f"Unbekannter TTS_PROVIDER: {provider}")
    except Exception as e:
        if provider in ("chirp3", "gemini") and fallback == "edge":
            print(f"   Cloud/Gemini TTS fehlgeschlagen ({e}) - wechsle auf Edge-TTS Fallback ...")
            synthesize_edge_tts_solo(script, speech_tmp_mp3, lang=lang)
            return master_audio(speech_tmp_mp3, final_output_path, apply_tempo=False)
        raise
    finally:
        speech_tmp_wav.unlink(missing_ok=True)
        speech_tmp_mp3.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# RSS-Feed Generierung (docs/feed.xml)
# ---------------------------------------------------------------------------


def prepare_cover_in_docs(docs_dir: Path = Path("docs")) -> str:
    cover_src = Path("cover.jpg")
    docs_dir.mkdir(parents=True, exist_ok=True)
    if cover_src.exists():
        img_hash = get_file_hash(cover_src)
        cover_dst = docs_dir / f"cover_{img_hash}.jpg"
        if not cover_dst.exists():
            for old_cover in docs_dir.glob("cover_*.jpg"):
                old_cover.unlink(missing_ok=True)
            shutil.copy(cover_src, cover_dst)
            print(f"Cover-Bild aktualisiert: {cover_dst.name}")
        return cover_dst.name

    existing = sorted(docs_dir.glob("cover_*.jpg"))
    return existing[0].name if existing else "cover.jpg"


def _shorten_label(text: str, max_chars: int = 40) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_chars:
        return clean
    cut = clean[: max_chars - 3].rsplit(" ", 1)[0].strip()
    return (cut or clean[: max_chars - 3]).rstrip(" ,;:-") + "..."


def _extract_core_headline(title_part: str) -> str:
    """Entfernt typische Aufhänger vor einem Doppelpunkt zugunsten der eigentlichen Kernmeldung."""
    text = re.sub(r"\s+", " ", (title_part or "").strip())
    if ":" not in text:
        return text
    left, right = [p.strip() for p in text.split(":", 1)]
    if not left or not right:
        return text
    hook_prefixes = (
        "nach ", "bei ", "für ", "mit ", "wegen ", "trotz ", "warum ", "wie ",
        "erste ausfahrt", "bericht", "exklusiv", "after ", "why ", "how ", "report",
    )
    if left.lower().startswith(hook_prefixes) or (len(left) < 28 and len(right) >= len(left)):
        return right
    return text


def _format_compact_source_line(raw_line: str, max_title_chars: int = 42) -> str:
    line = raw_line.strip()
    m = re.match(r"^-\s*(.+?)\s*\((https?://[^)]+)\)\s*(.*)$", line)
    if not m:
        return line
    title_part, url_part, suffix = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
    short_title = _shorten_label(_extract_core_headline(title_part), max_chars=max_title_chars)
    tail = f" {suffix}" if suffix else ""
    return f"- {short_title}: {url_part}{tail}"


def _extract_short_topics_from_sources(sources: list[str], max_items: int = 10) -> str:
    topics: list[str] = []
    for raw in sources[:max_items]:
        m = re.match(r"^-\s*(.+?)\s*\((https?://[^)]+)\)", raw.strip())
        title_part = m.group(1).strip() if m else raw.lstrip("- ").strip()
        if not title_part:
            continue
        topics.append(_shorten_label(_extract_core_headline(title_part), max_chars=34))
    return ", ".join(t for t in topics if t)


def parse_episode_txt(txt_path: Path, lang: str = "de") -> tuple[str, str]:
    """Liest Titel und kompakte Shownotes (kommagetrennte Themen + gekürzte Links) aus .txt."""
    if not txt_path.exists():
        return "", ""
    cfg = get_lang_config(lang)
    is_en = cfg["lang"] == "en"
    source_domain = cfg["source_domain"]

    content = txt_path.read_text(encoding="utf-8").strip()
    title = ""
    topics_line = ""
    sources: list[str] = []

    if "===" in content:
        meta, _ = content.split("===", 1)
        for line in meta.splitlines():
            if line.startswith("TITEL:"):
                title = line.replace("TITEL:", "", 1).strip()
            elif line.startswith("TITLE:"):
                title = line.replace("TITLE:", "", 1).strip()
            elif line.startswith(("THEMEN:", "TOPICS:")):
                topics_line = line.split(":", 1)[1].strip()
            elif line.startswith("- ") or line.startswith("http"):
                sources.append(line.strip())

    if not topics_line and sources:
        topics_line = _extract_short_topics_from_sources(sources)

    desc_parts: list[str] = []
    if topics_line:
        label = "Topics:" if is_en else "Themen:"
        desc_parts.append(f"{label} {topics_line}")
    if sources:
        src_heading = "Sources (electrive):" if is_en else "Quellen (electrive):"
        compact_sources = [_format_compact_source_line(s) for s in sources]
        desc_parts.append(src_heading + "\n" + "\n".join(compact_sources))
    notice = (
        "Note: AI-generated briefing based on public RSS reports from electrive."
        if is_en
        else "Hinweis: Automatisch generierte Zusammenfassung auf Basis öffentlicher RSS-Meldungen von electrive."
    )
    desc_parts.append(notice)
    return title, "\n\n".join(p for p in desc_parts if p)


def rebuild_rss_feed(docs_dir: Path | None = None, lang: str = "de") -> None:
    cfg = get_lang_config(lang)
    target_docs = docs_dir if docs_dir is not None else Path(cfg["docs_dir"])
    podcast_title = cfg["podcast_title"]
    podcast_desc = cfg["podcast_desc"]
    podcast_author = cfg["podcast_author"]
    source_domain = cfg["source_domain"]
    feed_base_url = base_url(cfg["lang"])

    print(f"Baue RSS-Feed [{cfg['lang'].upper()}] in {target_docs} neu auf ...")
    episodes_dir = target_docs / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)
    feed_path = target_docs / "feed.xml"

    mp3_files = sorted(episodes_dir.glob("*.mp3"))
    if not mp3_files:
        print(f"   Keine MP3-Dateien in {episodes_dir} vorhanden - Feed wird übersprungen.")
        return

    cover_file = prepare_cover_in_docs(target_docs)
    cover_url = f"{feed_base_url}/{cover_file}"
    itunes_ns = "http://www.itunes.com/dtds/podcast-1.0.dtd"
    podcast_ns = "https://podcastindex.org/namespace/1.0"
    ET.register_namespace("itunes", itunes_ns)
    ET.register_namespace("podcast", podcast_ns)

    def itag(parent: ET.Element, name: str, text: str | None = None, **attrs: str) -> ET.Element:
        el = ET.SubElement(parent, f"{{{itunes_ns}}}{name}")
        if text:
            el.text = text
        for k, v in attrs.items():
            el.set(k, v)
        return el

    def compute_podcast_guid(feed_url: str) -> str:
        """Berechnet die deterministische Podcasting-2.0-GUID (UUIDv5) aus der Feed-URL."""
        normalized = re.sub(r"^https?://", "", feed_url.strip(), flags=re.IGNORECASE).rstrip("/")
        ns = uuid.UUID("ead4c236-bf58-58c6-a2c6-a6b28d128cb6")
        return str(uuid.uuid5(ns, normalized))

    root = ET.Element("rss", version="2.0")
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = podcast_title
    ET.SubElement(channel, "link").text = feed_base_url
    ET.SubElement(channel, f"{{{podcast_ns}}}guid").text = compute_podcast_guid(f"{feed_base_url}/feed.xml")
    ET.SubElement(channel, "description").text = podcast_desc
    ET.SubElement(channel, "language").text = cfg["lang"]
    ET.SubElement(channel, "lastBuildDate").text = formatdate(usegmt=True)

    itag(channel, "author", podcast_author)
    itag(channel, "explicit", PODCAST_EXPLICIT)
    itag(channel, "type", "episodic")
    itag(channel, "category", text=PODCAST_CATEGORY)
    itag(channel, "image", href=cover_url)

    podcast_email = get_env("PODCAST_EMAIL")
    if podcast_email:
        owner = itag(channel, "owner")
        itag(owner, "name", podcast_author)
        itag(owner, "email", podcast_email)

    img_el = ET.SubElement(channel, "image")
    ET.SubElement(img_el, "url").text = cover_url
    ET.SubElement(img_el, "title").text = podcast_title
    ET.SubElement(img_el, "link").text = feed_base_url

    items: list[ET.Element] = []
    for ep_num, mp3_path in enumerate(mp3_files, start=1):
        date_str = mp3_path.stem
        try:
            ep_date = datetime.datetime.strptime(date_str, "%Y-%m-%d")
        except ValueError:
            continue

        txt_title, ep_desc = parse_episode_txt(episodes_dir / f"{date_str}.txt", lang=cfg["lang"])
        date_label = ep_date.strftime("%Y-%m-%d") if cfg["lang"] == "en" else ep_date.strftime("%d.%m.%Y")
        ep_title = (
            f"{podcast_title} - {date_label}: {txt_title}"
            if txt_title
            else f"{podcast_title} - {date_label}"
        )
        if not ep_desc:
            ep_desc = (
                f"Latest e-mobility news from {source_domain} for {date_label}."
                if cfg["lang"] == "en"
                else f"Aktuelle E-Mobilitäts-News von {source_domain} vom {date_label}."
            )

        audio_url = f"{feed_base_url}/episodes/{mp3_path.name}"
        enclosure_url = apply_op3_prefix(audio_url)
        audio_size = mp3_path.stat().st_size
        pub_date = formatdate(timeval=timegm(ep_date.replace(hour=5, minute=30).timetuple()), localtime=False, usegmt=True)

        item = ET.Element("item")
        ET.SubElement(item, "title").text = ep_title
        ET.SubElement(item, "description").text = ep_desc
        ET.SubElement(item, "pubDate").text = pub_date
        guid = ET.SubElement(item, "guid", isPermaLink="true")
        guid.text = audio_url
        ET.SubElement(item, "link").text = audio_url
        ET.SubElement(item, "enclosure", url=enclosure_url, type="audio/mpeg", length=str(audio_size))

        itag(item, "title", ep_title)
        itag(item, "author", podcast_author)
        itag(item, "explicit", PODCAST_EXPLICIT)
        itag(item, "episodeType", "full")
        itag(item, "episode", str(ep_num))
        itag(item, "image", href=cover_url)
        itag(item, "duration", get_mp3_duration_str(mp3_path))
        items.append(item)

    for item in reversed(items):
        channel.append(item)

    ET.indent(root, space="  ")
    ET.ElementTree(root).write(feed_path, encoding="unicode", xml_declaration=True)
    print(f"   {feed_path} gespeichert ({len(items)} Episoden).")


# ---------------------------------------------------------------------------
# CLI-Modi & Hauptablauf
# ---------------------------------------------------------------------------


def collect_covered_articles(
    articles: list[dict],
    selected_indices: list[int],
    quick_indices: list[int],
) -> tuple[list[dict], list[dict], list[dict]]:
    if not selected_indices:
        selected_indices = list(range(min(TOP_STORIES, len(articles))))
    seen = set(selected_indices)
    clean_quick = [i for i in quick_indices if i not in seen]
    top_articles = [articles[i] for i in selected_indices]
    quick_articles = [articles[i] for i in clean_quick]
    all_covered = top_articles + quick_articles
    return top_articles, quick_articles, all_covered


def format_episode_txt(
    title_tag: str,
    top_articles: list[dict],
    quick_articles: list[dict],
    script: str,
    lang: str = "de",
) -> str:
    is_en = get_lang_config(lang)["lang"] == "en"
    header: list[str] = []
    if title_tag:
        header.append(f"{'TITLE' if is_en else 'TITEL'}: {title_tag}")
    if top_articles:
        header.append("TOP STORIES:" if is_en else "TOP-THEMEN:")
        header.extend(
            f"- {a.get('short_title') or a['title']} ({a['link']})"
            for a in top_articles
            if a.get("link")
        )
    if quick_articles:
        header.append("BRIEF NEWS:" if is_en else "KURZ-NEWS:")
        header.extend(
            f"- {a.get('short_title') or a['title']} ({a['link']})"
            for a in quick_articles
            if a.get("link")
        )
    if header:
        return "\n".join(header) + "\n===\n" + script
    return script


def run_fetch_only(lang: str = "de") -> None:
    cfg = get_lang_config(lang)
    memory = load_memory(cfg["memory_file"])
    articles = fetch_electrive_news(memory, lang=cfg["lang"])
    print(f"\n--- Abgerufene {cfg['source_domain']} Artikel ({cfg['lang'].upper()}) ---")
    for i, a in enumerate(articles, start=1):
        print(f"{i:2d}. [{a['date']}] [{a['topic']}] {a['title']}")
        print(f"    {a['link']}")


def run_test_script(lang: str = "de") -> None:
    cfg = get_lang_config(lang)
    today = datetime.date.today()
    date_str = today.strftime("%Y-%m-%d")
    out_dir = Path("test-output")
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = "" if cfg["lang"] == "de" else f"_{cfg['lang']}"
    out_path = out_dir / f"skript_{date_str}{suffix}.txt"

    print(
        f"TEST-MODUS [{cfg['lang'].upper()}] - generiere Solo-Skript nach {out_path} "
        "(kein Audio, kein Archiv-Update)"
    )
    memory = load_memory(cfg["memory_file"])
    prompt_config = load_text_file(cfg["prompt_file"])
    facts = load_text_file(cfg["facts_file"], required=False)
    articles = fetch_electrive_news(memory, lang=cfg["lang"])
    hot_topics = get_hot_topics(memory)
    recent_titles = get_recent_archive_titles(memory)

    script, selected_indices, quick_indices, title_tag = generate_script(
        articles, prompt_config, facts, hot_topics, lang=cfg["lang"], recent_titles=recent_titles
    )
    top_articles, quick_articles, all_covered = collect_covered_articles(
        articles, selected_indices, quick_indices
    )
    checked_script = fact_check_script(script, all_covered, prompt_config, facts, lang=cfg["lang"])

    out_path.write_text(
        format_episode_txt(title_tag, top_articles, quick_articles, checked_script, lang=cfg["lang"]),
        encoding="utf-8",
    )
    print(f"Test-Skript ({cfg['lang'].upper()}) gespeichert: {out_path} ({len(checked_script.split())} Wörter)")


def run_audio_from(
    script_path_str: str,
    tts_override: str | None = None,
    lang: str = "de",
) -> None:
    src = Path(script_path_str)
    if not src.exists():
        raise FileNotFoundError(f"Skript-Datei nicht gefunden: {src}")
    cfg = get_lang_config(lang)
    content = src.read_text(encoding="utf-8")
    script = content.split("===", 1)[1].strip() if "===" in content else content.strip()
    out_dir = Path("test-output")
    out_dir.mkdir(parents=True, exist_ok=True)
    provider = (tts_override or get_env("TTS_PROVIDER", "gemini")).lower()
    target = out_dir / f"{src.stem}_{provider}.mp3"
    final = generate_audio_pipeline(script, target, tts_provider_override=tts_override, lang=cfg["lang"])
    print(f"Test-Audio ({cfg['lang'].upper()}) fertig: {final}")


def run_demo_audio(tts_override: str | None = None, lang: str = "de") -> None:
    cfg = get_lang_config(lang)
    if cfg["lang"] == "en":
        demo_script = "\n".join(
            [
                "Welcome to electrive compact based on reporting from electrive.com. Let us look at today's highlights.",
                "Alpitronic is investing thirty-four million US dollars in a new fast-charger manufacturing plant in South Carolina.",
                "Turning to battery manufacturing: Envision AESC has delivered more than ten million cylindrical cells for new electric vehicles.",
                "Over at BMW: The automaker has started series production of the iX Four in Debrecen.",
                "This podcast was created entirely with artificial intelligence based on public reporting. All links to the full articles on electrive.com are in the show notes. Until next time.",
            ]
        )
    else:
        demo_script = "\n".join(
            [
                "Willkommen bei electrive kompakt auf Basis der Meldungen von electrive.net. Starten wir direkt mit den Zahlen des Tages.",
                "Alpitronic investiert vierunddreißig Millionen US-Dollar in ein Werk für Schnellladesäulen in South Carolina.",
                "Weiter zu Batteriezellen: Envision AESC liefert mehr als zehn Millionen Rundzellen für neue Elektrofahrzeuge aus.",
                "Und bei BMW: Im Werk Debrecen rollt nun auch der neue iX Vier vom Band.",
                "Dieser Podcast wurde vollständig mit künstlicher Intelligenz auf Basis öffentlicher Meldungen erstellt. Alle Links zu den Artikeln auf electrive.net stehen in den Shownotes. Bis zur nächsten Ausgabe.",
            ]
        )
    out_dir = Path("test-output")
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = tts_override or get_env("TTS_PROVIDER", "gemini")
    lang_tag = "" if cfg["lang"] == "de" else f"_{cfg['lang']}"
    target = out_dir / f"demo{lang_tag}_{suffix}.mp3"
    final = generate_audio_pipeline(demo_script, target, tts_provider_override=tts_override, lang=cfg["lang"])
    print(f"Demo-Audio ({cfg['lang'].upper()}) fertig: {final}")


def run_daily(lang: str = "de") -> None:
    cfg = get_lang_config(lang)
    today = datetime.date.today()
    date_str = today.strftime("%Y-%m-%d")
    date_label = date_str if cfg["lang"] == "en" else today.strftime("%d.%m.%Y")
    episode_title = f"{cfg['podcast_title']} - {date_label}"

    docs_dir = Path(cfg["docs_dir"])
    episodes_dir = docs_dir / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)
    prepare_cover_in_docs(docs_dir)

    audio_path = episodes_dir / f"{date_str}.mp3"
    script_path = episodes_dir / f"{date_str}.txt"

    if audio_path.exists():
        print(f"Episode [{cfg['lang'].upper()}] für heute ({date_str}) existiert bereits - aktualisiere nur feed.xml.")
        rebuild_rss_feed(docs_dir, lang=cfg["lang"])
        return

    memory = load_memory(cfg["memory_file"])
    prompt_config = load_text_file(cfg["prompt_file"])
    facts = load_text_file(cfg["facts_file"], required=False)
    articles = fetch_electrive_news(memory, lang=cfg["lang"])
    hot_topics = get_hot_topics(memory)
    recent_titles = get_recent_archive_titles(memory)

    script, selected_indices, quick_indices, title_tag = generate_script(
        articles, prompt_config, facts, hot_topics, lang=cfg["lang"], recent_titles=recent_titles
    )
    top_articles, quick_articles, all_covered = collect_covered_articles(
        articles, selected_indices, quick_indices
    )
    checked_script = fact_check_script(script, all_covered, prompt_config, facts, lang=cfg["lang"])

    script_path.write_text(
        format_episode_txt(title_tag, top_articles, quick_articles, checked_script, lang=cfg["lang"]),
        encoding="utf-8",
    )
    final_audio = generate_audio_pipeline(checked_script, audio_path, lang=cfg["lang"])

    if final_audio.suffix == ".mp3":
        memory = add_to_archive(all_covered, memory, episode_title, default_source=cfg["source_domain"])
        save_memory(memory, cfg["memory_file"])
        rebuild_rss_feed(docs_dir, lang=cfg["lang"])
    else:
        print(f"Hinweis: Audio als {final_audio.name} gespeichert (kein lokales ffmpeg) - RSS-Feed nicht geändert.")

    print(f"Fertig [{cfg['lang'].upper()}]! Episode: {final_audio}")


def main() -> None:
    args = sys.argv[1:]
    tts_override = None
    if "--tts-provider" in args:
        idx = args.index("--tts-provider")
        if idx + 1 < len(args):
            tts_override = args[idx + 1]

    lang_arg = "de"
    lang_explicit = False
    if "--lang" in args:
        idx = args.index("--lang")
        if idx + 1 >= len(args):
            raise SystemExit("Bitte Sprache nach --lang angeben (de, en oder all).")
        lang_arg = args[idx + 1].strip().lower()
        lang_explicit = True

    langs = ["de", "en"] if lang_arg == "all" else [lang_arg]
    for code in langs:
        get_lang_config(code)

    if "--audio-from" in args:
        idx = args.index("--audio-from")
        if idx + 1 >= len(args):
            raise SystemExit("Bitte Pfad nach --audio-from angeben.")
        script_path = args[idx + 1]
        inferred_lang = "en" if (not lang_explicit and "_en." in Path(script_path).name) else langs[0]
        run_audio_from(script_path, tts_override=tts_override, lang=inferred_lang)
        return

    errors: list[str] = []
    for code in langs:
        try:
            if "--fetch-only" in args:
                run_fetch_only(lang=code)
            elif "--test" in args:
                run_test_script(lang=code)
            elif "--demo-audio" in args:
                run_demo_audio(tts_override=tts_override, lang=code)
            else:
                run_daily(lang=code)
        except Exception as e:
            if len(langs) == 1:
                raise
            print(f"FEHLER bei Sprache '{code}': {e}")
            errors.append(f"{code}: {e}")

    if errors:
        raise RuntimeError("Mindestens eine Sprache ist fehlgeschlagen: " + " | ".join(errors))


if __name__ == "__main__":
    main()
