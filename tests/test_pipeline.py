import datetime
import io
import os
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import podcast_generator as pg


class ElectrivePipelineTests(unittest.TestCase):
    def test_memory_similarity_and_cooldown(self):
        today = datetime.date.today().isoformat()
        old_date = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
        memory = {
            "archive": [
                {
                    "title": "Alpitronic errichtet Schnellladesaeulen-Werk in South Carolina",
                    "date": today,
                },
                {
                    "title": "Tesla senkt Preise fuer Model Y in Europa deutlich",
                    "date": old_date,
                },
            ],
            "hot_topics": {},
        }

        blocked_exact, _ = pg.is_too_similar(
            "Alpitronic errichtet Schnellladesaeulen-Werk in South Carolina", memory
        )
        self.assertTrue(blocked_exact)

        blocked_kw, _ = pg.is_too_similar(
            "Neues Werk von Alpitronic fuer Schnellladesaeulen in Carolina geplant", memory
        )
        self.assertTrue(blocked_kw)

        blocked_old, _ = pg.is_too_similar(
            "Tesla senkt Preise fuer Model Y in Europa deutlich", memory
        )
        self.assertFalse(blocked_old)

    def test_strip_html(self):
        raw = '<div><img src="x.jpg"/></div>Alpitronic baut <b>neues</b> Werk &amp; investiert.'
        self.assertEqual(pg.strip_html(raw), "Alpitronic baut neues Werk & investiert.")

    def test_clean_feed_title(self):
        self.assertEqual(
            pg.clean_feed_title("BMW iX5 in die Serienproduktion gestartet - electrive.net"),
            "BMW iX5 in die Serienproduktion gestartet",
        )
        self.assertEqual(
            pg.clean_feed_title("Tesla launches Megacharger in Texas - electrive.com"),
            "Tesla launches Megacharger in Texas",
        )
        self.assertEqual(
            pg.clean_feed_title("Hongqi EHS4: E-SUV mit Leapmotor-Technik"),
            "Hongqi EHS4: E-SUV mit Leapmotor-Technik",
        )

    def test_format_english_ordinal_date(self):
        self.assertEqual(
            pg.format_english_ordinal_date(datetime.date(2026, 11, 20)),
            "November twentieth, twenty twenty-six",
        )

    def test_parse_metadata_with_kurznews_deduplicates(self):
        raw = (
            "AUSWAHL: 1, 3, 5, 7, 9\n"
            "KURZNEWS: 2, 3, 4, 6\n"
            "TITEL: Alpitronic in den USA, Zellen und Stromsteuer\n\n"
            "Willkommen bei electrive kompakt.\n"
            "Zweite Meldung.\n"
            "[KURZNEWS_START]\n"
            "Kurz gemeldet.\n"
        )
        sel, quick, title, body = pg.parse_script_metadata(raw, 10)
        self.assertEqual(sel, [0, 2, 4, 6, 8])
        self.assertEqual(quick, [1, 3, 5])
        self.assertEqual(title, "Alpitronic in den USA, Zellen und Stromsteuer")
        self.assertIn("[KURZNEWS_START]", body)

        raw_en = (
            "SELECTION: 1, 2, 4, 7, 10\n"
            "BRIEF: 3, 4, 5, 8\n"
            "TITLE: Tesla Megacharger and TotalEnergies London expansion\n\n"
            "Welcome to electrive compact.\n"
            "[KURZNEWS_START]\n"
            "In brief.\n"
        )
        sel_en, quick_en, title_en, body_en = pg.parse_script_metadata(raw_en, 12)
        self.assertEqual(sel_en, [0, 1, 3, 6, 9])
        self.assertEqual(quick_en, [2, 4, 7])
        self.assertEqual(title_en, "Tesla Megacharger and TotalEnergies London expansion")
        self.assertIn("[KURZNEWS_START]", body_en)

    def test_clean_solo_script_preserves_markers_and_strips_markdown(self):
        raw = (
            "**Lena:** Hallo — das ist **wichtig**.\n"
            "[NEWS_TRENNER]\n"
            "Zweite Meldung.\n"
            "[KURZNEWS_START]\n"
            "Kurz gemeldet.\n"
            "Meldung eins.\n"
            "[KURZ_TRENNER]\n"
            "* Zu Meldung zwei: Alles klar."
        )
        cleaned = pg.clean_solo_script(raw)
        self.assertNotIn("**", cleaned)
        self.assertNotIn("Lena:", cleaned)
        self.assertNotIn("—", cleaned)
        self.assertIn("[NEWS_TRENNER]", cleaned)
        self.assertIn("[KURZNEWS_START]", cleaned)
        self.assertIn("[KURZ_TRENNER]", cleaned)

        self.assertEqual(
            pg.clean_solo_script("Der VW ID. Cross und die ID. Kaufprämie."),
            "Der VW ID Cross und die ID Kaufprämie.",
        )

    def test_chunk_script_sections_two_chunks_without_news_chimes(self):
        top_story = (
            "Dies ist eine kompakte Meldung über neue E-Autos, Ladeinfrastruktur "
            "und den Ausbau elektrischer Nutzfahrzeuge entlang europäischer Korridore. "
            "Branchenkenner erwarten steigende Stückzahlen sowie sinkende Zellkosten im nächsten Jahr. "
            "Für Flottenbetreiber steigen dadurch Planungssicherheit, Reichweite und "
            "tägliche Verfügbarkeit im regionalen wie überregionalen Einsatz deutlich an. "
            "Offen bleibt lediglich, wie rasch Netzbetreiber die passenden Anschlüsse umsetzen."
        )
        kurz_item = (
            "Weiter zum nächsten Thema: Der Zulieferer baut zusätzliche Kapazitäten für Batteriezellen "
            "auf und beliefert mehrere große Fahrzeughersteller in Europa sowie Nordamerika. "
            "Neue Produktionslinien in Ungarn und Deutschland sollen noch vor Jahresende anlaufen."
        )
        script = "\n".join(
            ["Willkommen bei electrive kompakt für heute, den zwanzigsten November zweitausendsechsundzwanzig."]
            + [top_story] * 5
            + ["[KURZNEWS_START]", "Kurz gemeldet."]
            + [f"{kurz_item}\n[KURZ_TRENNER]" for _ in range(5)]
            + [kurz_item, "Dieser Podcast wurde vollständig mit künstlicher Intelligenz erstellt."]
        )
        self.assertGreaterEqual(len(script.split()), 480)

        sections = pg.chunk_script_sections(script)
        kinds = [k for k, _ in sections]
        self.assertEqual(kinds.count("news_chime"), 0)
        self.assertEqual(kinds.count("section_chime"), 0)
        text_chunks = [v for k, v in sections if k == "text"]
        self.assertEqual(len(text_chunks), 2)
        for chunk in text_chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 3500)
            self.assertNotIn("[NEWS_TRENNER]", chunk)
            self.assertNotIn("[KURZNEWS_START]", chunk)
            self.assertNotIn("[KURZ_TRENNER]", chunk)

        edge_events = pg.parse_edge_events(script)
        edge_kinds = [k for k, _ in edge_events]
        self.assertEqual(edge_kinds.count("news_chime"), 0)
        self.assertEqual(edge_kinds.count("section_chime"), 0)
        self.assertGreaterEqual(edge_kinds.count("pause"), 5)

        opt_sections = pg.chunk_script_sections(script, use_section_chime=True)
        self.assertEqual([k for k, _ in opt_sections].count("section_chime"), 1)

    def test_extract_pcm24k_handles_wav_and_raw_pcm(self):
        pcm = b"\x01\x02" * 240
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(24000)
            wf.writeframes(pcm)
        wav_bytes = buf.getvalue()

        self.assertEqual(pg.extract_pcm24k_from_inline_data(wav_bytes, "audio/wav"), pcm)
        self.assertEqual(pg.extract_pcm24k_from_inline_data(pcm, "audio/L16;rate=24000"), pcm)

    def test_custom_pronunciations_load_and_word_boundary_matching(self):
        orig_cwd = Path.cwd()
        repo_root = Path(__file__).resolve().parent.parent
        try:
            import os

            os.chdir(repo_root)
            entries = pg.load_custom_pronunciations("de")
        finally:
            os.chdir(orig_cwd)

        self.assertGreaterEqual(len(entries), 20)
        for item in entries:
            self.assertEqual(set(item.keys()), {"phrase", "phoneticEncoding", "pronunciation"})
            self.assertEqual(item["phoneticEncoding"], "PHONETIC_ENCODING_IPA")

        sample = "Willkommen bei electrive kompakt: BYD-Pläne, Milence-Ladeparks und der VW ID. Cross mit NACS, aber keine Idee, kein Event und keine GmbH."
        matched_phrases = {m["phrase"] for m in pg.select_matching_pronunciations(sample, entries)}
        self.assertIn("electrive", matched_phrases)
        self.assertIn("BYD", matched_phrases)
        self.assertIn("Milence", matched_phrases)
        self.assertIn("ID", matched_phrases)
        self.assertIn("NACS", matched_phrases)
        self.assertNotIn("EV", matched_phrases)
        self.assertNotIn("GM", matched_phrases)

    def test_recent_archive_titles_blocklist(self):
        today = datetime.date.today().isoformat()
        old_date = (datetime.date.today() - datetime.timedelta(days=12)).isoformat()
        memory = {
            "archive": [
                {"title": "Alter Artikel", "date": old_date},
                {"title": "Bund will autonomes Fahren erleichtern", "date": today},
                {"title": "BYD bringt Flash Charging nach Norwegen", "date": today},
            ]
        }
        recent = pg.get_recent_archive_titles(memory, days=5)
        self.assertEqual(len(recent), 2)
        self.assertTrue(any("autonomes Fahren" in r for r in recent))
        self.assertFalse(any("Alter Artikel" in r for r in recent))

    def test_merge_and_dedupe_cross_language_articles(self):
        primary = [
            {"title": "BYD will ehemaliges Smart-Werk in Hambach kaufen", "source": "electrive.net"},
            {"title": "KEBA: Flottenladen muss zum Selbstläufer werden", "source": "electrive.net"},
        ]
        secondary = [
            {"title": "BYD in talks to buy former Smart plant in Hambach", "source": "electrive.com"},
            {"title": "General Motors switches to native NACS port in South Korea", "source": "electrive.com"},
        ]
        merged = pg.merge_and_dedupe_articles(primary, secondary)
        titles = [a["title"] for a in merged]
        self.assertEqual(len(merged), 3)
        self.assertIn("BYD will ehemaliges Smart-Werk in Hambach kaufen", titles)
        self.assertNotIn("BYD in talks to buy former Smart plant in Hambach", titles)
        self.assertIn("General Motors switches to native NACS port in South Korea", titles)

    def test_short_titles_and_colon_hook_extraction(self):
        raw = (
            "AUSWAHL: 1, 2\n"
            "TITEL: Neuer Honda-Chef und BYD in Frankreich\n"
            "KURZTITEL: 1=Neuer junger Honda-Chef | 2=BYD prüft Werkskauf in Hambach\n\n"
            "Willkommen bei electrive kompakt."
        )
        mapping = pg.parse_short_titles_from_raw(raw, 5)
        self.assertEqual(mapping, {0: "Neuer junger Honda-Chef", 1: "BYD prüft Werkskauf in Hambach"})

        hook = "Nach Milliardenverlusten: Jüngster Honda-Chef seit über 50 Jahren ernannt"
        compact = pg._format_compact_source_line(f"- {hook} (https://www.electrive.net/test)")
        self.assertTrue(compact.startswith("- Jüngster Honda-Chef"))
        self.assertNotIn("Milliardenverlusten:", compact)

    def test_rebuild_rss_feed_xml_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = Path(tmp) / "docs"
            ep_dir = docs_dir / "episodes"
            ep_dir.mkdir(parents=True)
            (docs_dir / "cover_abc12345.jpg").write_bytes(b"fakejpg")
            (ep_dir / "2026-11-19.mp3").write_bytes(b"\x00" * 32000)
            (ep_dir / "2026-11-19.txt").write_text(
                "TITEL: Alpitronic baut in den USA und Sila beliefert Panasonic\n"
                "TOP-THEMEN:\n"
                "- Alpitronic USA (https://www.electrive.net/test)\n"
                "KURZ-NEWS:\n"
                "- Kurznews (https://www.electrive.net/kurz)\n"
                "===\n"
                "Willkommen bei electrive kompakt. Heute mit Alpitronic.",
                encoding="utf-8",
            )
            pg.rebuild_rss_feed(docs_dir)
            feed_path = docs_dir / "feed.xml"
            self.assertTrue(feed_path.exists())
            root = ET.parse(feed_path).getroot()
            self.assertEqual(root.tag, "rss")
            items = root.findall("./channel/item")
            self.assertEqual(len(items), 1)
            self.assertIn("Alpitronic baut in den USA", items[0].findtext("title"))
            desc_de = items[0].findtext("description")
            self.assertNotIn("Willkommen bei electrive kompakt", desc_de)
            self.assertIn("Themen:", desc_de)
            self.assertIn("https://www.electrive.net/test", desc_de)
            self.assertIn("https://www.electrive.net/kurz", desc_de)
            enc_de = items[0].find("enclosure").get("url")
            self.assertTrue(enc_de.startswith("https://op3.dev/e/wheener.github.io/podcast-electrive/"))
            self.assertFalse(items[0].findtext("guid").startswith("https://op3.dev/"))

            docs_en = Path(tmp) / "docs_en"
            ep_en = docs_en / "episodes"
            ep_en.mkdir(parents=True)
            (docs_en / "cover_abc12345.jpg").write_bytes(b"fakejpg")
            (ep_en / "2026-11-20.mp3").write_bytes(b"\x00" * 32000)
            (ep_en / "2026-11-20.txt").write_text(
                "TITLE: Tesla opens new Megacharger corridor in Texas\n"
                "TOP STORIES:\n"
                "- Tesla Megacharger (https://www.electrive.com/test)\n"
                "BRIEF NEWS:\n"
                "- Brief item (https://www.electrive.com/brief)\n"
                "===\n"
                "Welcome to electrive compact. Today featuring Tesla.",
                encoding="utf-8",
            )
            pg.rebuild_rss_feed(docs_en, lang="en")
            feed_en = docs_en / "feed.xml"
            self.assertTrue(feed_en.exists())
            root_en = ET.parse(feed_en).getroot()
            self.assertEqual(root_en.findtext("./channel/language"), "en")
            items_en = root_en.findall("./channel/item")
            self.assertEqual(len(items_en), 1)
            self.assertIn("/en/episodes/2026-11-20.mp3", items_en[0].findtext("link"))
            self.assertIn("Tesla opens new Megacharger", items_en[0].findtext("title"))
            enc_en = items_en[0].find("enclosure").get("url")
            self.assertTrue(enc_en.startswith("https://op3.dev/e/wheener.github.io/podcast-electrive/en/"))
            self.assertFalse(items_en[0].findtext("guid").startswith("https://op3.dev/"))

    def test_op3_prefix_applied_to_enclosure_not_guid(self):
        raw_url = "https://wheener.github.io/podcast-electrive/episodes/2026-12-15.mp3"
        prefixed = pg.apply_op3_prefix(raw_url, enabled=True)
        self.assertEqual(prefixed, "https://op3.dev/e/wheener.github.io/podcast-electrive/episodes/2026-12-15.mp3")
        self.assertEqual(pg.apply_op3_prefix(raw_url, enabled=False), raw_url)
        self.assertEqual(pg.apply_op3_prefix(prefixed, enabled=True), prefixed)

    def test_default_chirp_voice_and_speech_speed(self):
        cleaned_env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("CHIRP_VOICE_NAME_DE", "CHIRP_VOICE_NAME_EN", "CHIRP_VOICE_NAME", "SPEECH_SPEED")
        }
        with mock.patch.dict(os.environ, cleaned_env, clear=True):
            self.assertEqual(pg.resolve_chirp_voice("de"), ("de-DE", "de-DE-Chirp3-HD-Orus"))
            self.assertEqual(pg.resolve_chirp_voice("en"), ("en-US", "en-US-Chirp3-HD-Orus"))
            self.assertEqual(pg.get_speech_speed(), 1.05)


if __name__ == "__main__":
    unittest.main()
