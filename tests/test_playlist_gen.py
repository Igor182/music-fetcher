import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import genre_lookup as gl
import playlist_gen as pg


class TestPlaylistGenCore(unittest.TestCase):
    def test_parse_rclone_lsd_filters_ignored_and_sorts_case_insensitive(self):
        sample_lsd = "\n".join(
            [
                "          -1 2024-03-10 14:22:10        -1 Playlists",
                "          -1 2024-03-10 14:22:10        -1 Geral",
                "          -1 2024-03-10 14:22:10        -1 Samsung",
                "          -1 2024-03-10 14:22:10        -1 PES 2009",
                "          -1 2024-03-10 14:22:10        -1 GH3",
                "          -1 2024-03-10 14:22:10        -1 SK8",
                "          -1 2024-03-10 14:22:10        -1 K-Rose",
                "          -1 2024-03-10 14:22:10        -1 Kdst",
                "          -1 2024-03-10 14:22:10        -1 Radio X",
                "          -1 2024-03-10 14:22:10        -1 Nirvana",
                "          -1 2024-03-10 14:22:10        -1 blink-182",
                "          -1 2024-03-10 14:22:10        -1 Blink 182",
                "          -1 2024-03-10 14:22:10        -1 AC-DC",
                "          -1 2024-03-10 14:22:10        -1 Águas Claras",
                "          -1 2024-03-10 14:22:10        -1 Legião Urbana",
            ]
        )
        artists = pg.parse_rclone_lsd_output(sample_lsd)
        self.assertEqual(
            artists,
            [
                "AC-DC",
                "Águas Claras",
                "Blink 182",
                "blink-182",
                "Legião Urbana",
                "Nirvana",
            ],
        )

    def test_format_artist_columns_3_and_4_cols_aligned(self):
        artists = [f"Artista {i:02d}" for i in range(1, 13)]
        counts = {a: i * 3 for i, a in enumerate(artists, start=1)}

        out_3 = pg.format_artist_columns(artists, counts=counts, terminal_width=120)
        lines_3 = out_3.splitlines()
        self.assertEqual(len(lines_3), 4)  # 12 items / 3 cols = 4 rows
        self.assertIn("[ 1] Artista 01 (3)", lines_3[0])
        self.assertIn("[ 5] Artista 05 (15)", lines_3[0])
        self.assertIn("[ 9] Artista 09 (27)", lines_3[0])
        for line in lines_3:
            self.assertLessEqual(len(line), 120)

        out_4 = pg.format_artist_columns(artists, counts=None, terminal_width=144)
        lines_4 = out_4.splitlines()
        self.assertEqual(len(lines_4), 3)  # 12 items / 4 cols = 3 rows
        self.assertNotIn("(", lines_4[0])
        for line in lines_4:
            self.assertLessEqual(len(line), 144)

    def test_parse_number_selection_ranges_and_invalid(self):
        indices, invalid = pg.parse_number_selection("1, 5, 10-12, 15 - 14, 99, abc", 20)
        self.assertEqual(indices, [1, 5, 10, 11, 12, 14, 15])
        self.assertEqual(invalid, ["99", "abc"])

        all_indices, invalid_all = pg.parse_number_selection("todos", 4)
        self.assertEqual(all_indices, [1, 2, 3, 4])
        self.assertEqual(invalid_all, [])

    def test_match_artists_by_names_groups_variations_and_strips_header(self):
        catalog = [
            "Blink 182",
            "blink-182",
            "Guns N' Roses",
            "Legião Urbana",
            "Nirvana",
            "Red Hot Chili Peppers",
        ]
        selected, notes, unmatched = pg.match_artists_by_names(
            "# ARTISTS: Blink 182, guns n roses, legiao urbana, Red Hot, Desconhecido",
            catalog,
        )
        self.assertEqual(
            selected,
            [
                "Blink 182",
                "blink-182",
                "Guns N' Roses",
                "Legião Urbana",
                "Red Hot Chili Peppers",
            ],
        )
        self.assertEqual(unmatched, ["Desconhecido"])
        # Confirm Blink 182 grouped both variants
        blink_note = [m for t, m in notes if t.lower() == "blink 182"]
        self.assertEqual(blink_note, [["Blink 182", "blink-182"]])

    def test_build_and_parse_m3u8_roundtrip_and_missing_artists(self):
        catalog = ["Blink 182", "blink-182", "Foo Fighters", "Nirvana", "Pearl Jam"]
        tracks = [
            "../Blink 182/1999 - Enema/01 - Dumpweed.m4a",
            "../Nirvana/faixa_solta.m4a",
        ]
        content = pg.build_m3u8_content(["Blink 182", "Nirvana"], tracks)
        self.assertTrue(content.startswith("#EXTM3U\n# ARTISTS: Blink 182, Nirvana\n"))
        self.assertIn("../Blink 182/1999 - Enema/01 - Dumpweed.m4a", content)
        self.assertIn("../Nirvana/faixa_solta.m4a", content)

        # Must detect Blink 182 and Nirvana as present, while blink-182 STILL appears missing!
        parsed = pg.parse_existing_playlist(content, catalog)
        self.assertEqual(parsed["matched_artists"], ["Blink 182", "Nirvana"])
        self.assertEqual(parsed["missing_artists"], ["blink-182", "Foo Fighters", "Pearl Jam"])
        self.assertEqual(len(parsed["existing_track_lines"]), 2)

    def test_parse_legacy_m3u_without_artists_header(self):
        catalog = ["Foo Fighters", "Nirvana", "Pearl Jam"]
        legacy = "#EXTM3U\n../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\nPearl Jam/Ten/Alive.mp3\n"
        parsed = pg.parse_existing_playlist(legacy, catalog)
        self.assertEqual(parsed["matched_artists"], ["Nirvana", "Pearl Jam"])
        self.assertEqual(parsed["missing_artists"], ["Foo Fighters"])

    def test_fast_scan_timeout_falls_back_gracefully(self):
        with mock.patch(
            "playlist_gen.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd=["rclone"], timeout=3.0),
        ):
            files, counts = pg.try_fast_scan_audio_files("gdrive:Músicas", ["Nirvana"], timeout=3.0)
            self.assertIsNone(files)
            self.assertIsNone(counts)

    def test_sanitize_playlist_filename(self):
        self.assertEqual(pg.sanitize_playlist_filename("Rock Anos 90"), "Rock Anos 90.m3u8")
        self.assertEqual(pg.sanitize_playlist_filename("Rock.m3u"), "Rock.m3u8")
        self.assertEqual(pg.sanitize_playlist_filename("Rock.m3u8"), "Rock.m3u8")
        self.assertEqual(pg.sanitize_playlist_filename('A/B:C*D?"E'), "ABCDE.m3u8")
        self.assertEqual(pg.sanitize_playlist_filename("   "), "")

    def test_format_rclone_error_friendly_messages(self):
        e_net = pg.format_rclone_error("dial tcp: lookup www.googleapis.com: no such host", 1, "listar")
        self.assertIn("rede", e_net.message.lower())

        e_auth = pg.format_rclone_error("oauth2: cannot fetch token: invalid_grant", 1, "listar")
        self.assertIn("autenticacao", e_auth.message.lower())

        e_cfg = pg.format_rclone_error("didn't find section in config file", 1, "listar")
        self.assertIn("configurado", e_cfg.message.lower())


class TestPlaylistGenInteractiveFlows(unittest.TestCase):
    def test_fluxo_criar_playlist_end_to_end_mocked(self):
        lsd_out = "\n".join(
            [
                "  -1 2025-01-01 10:00:00  -1 Playlists",
                "  -1 2025-01-01 10:00:00  -1 Blink 182",
                "  -1 2025-01-01 10:00:00  -1 blink-182",
                "  -1 2025-01-01 10:00:00  -1 Nirvana",
            ]
        )
        lsf_out = "\n".join(
            [
                "Blink 182/1999 - Enema/01 - Dumpweed.m4a",
                "blink-182/2001 - TOYPAJ/01 - Anthem Part Two.m4a",
                "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                "Nirvana/cover.jpg",
            ]
        )

        uploaded: dict[str, str] = {}

        def fake_upload(local_path: Path, remote: str, filename: str, config: dict):
            uploaded["filename"] = filename
            uploaded["content"] = local_path.read_text(encoding="utf-8")

        # Inputs: Mode B -> "Blink 182, Nirvana" -> no extra filters -> confirm S -> playlist name -> no local copy
        inputs = iter(["b", "Blink 182, Nirvana", "n", "s", "Rock Teste", "n"])

        buf = io.StringIO()
        with (
            mock.patch("playlist_gen.list_drive_artists", return_value=pg.parse_rclone_lsd_output(lsd_out)),
            mock.patch(
                "playlist_gen.try_fast_scan_audio_files",
                return_value=(
                    pg.group_audio_files_by_artist(lsf_out.splitlines(), {"Blink 182", "blink-182", "Nirvana"}),
                    {"Blink 182": 1, "blink-182": 1, "Nirvana": 1},
                ),
            ),
            mock.patch("playlist_gen.upload_playlist_file", side_effect=fake_upload),
            mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
            redirect_stdout(buf),
        ):
            pg.fluxo_criar_playlist("gdrive:Músicas", pg.DEFAULT_IGNORED_FOLDERS, {})

        self.assertEqual(uploaded["filename"], "Rock Teste.m3u8")
        self.assertIn("#EXTM3U\n# ARTISTS: Blink 182, blink-182, Nirvana\n", uploaded["content"])
        self.assertIn("../Blink 182/1999 - Enema/01 - Dumpweed.m4a", uploaded["content"])
        self.assertIn("../blink-182/2001 - TOYPAJ/01 - Anthem Part Two.m4a", uploaded["content"])
        self.assertIn("../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", uploaded["content"])
        self.assertNotIn("cover.jpg", uploaded["content"])

    def test_fluxo_editar_playlist_adds_missing_artists_and_saves_local(self):
        existing_m3u8 = (
            "#EXTM3U\n"
            "# ARTISTS: Nirvana\n"
            "../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\n"
        )
        catalog = ["Foo Fighters", "Nirvana", "Pearl Jam"]
        cached = {
            "Foo Fighters": ["Foo Fighters/1997 - TCATS/01 - Everlong.m4a"],
            "Nirvana": ["Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"],
            "Pearl Jam": ["Pearl Jam/1991 - Ten/01 - Alive.m4a"],
        }
        counts = {k: len(v) for k, v in cached.items()}

        uploaded: dict[str, str] = {}

        def fake_upload(local_path: Path, remote: str, filename: str, config: dict):
            uploaded["filename"] = filename
            uploaded["content"] = local_path.read_text(encoding="utf-8")

        # Missing artists will be [1] Foo Fighters, [2] Pearl Jam -> choose "1-2", confirm S, save local S
        inputs = iter(["1", "1-2", "s", "s"])
        buf = io.StringIO()

        with tempfile.TemporaryDirectory() as tmpdir:
            local_out = Path(tmpdir) / "playlists_m3u"
            with (
                mock.patch("playlist_gen.LOCAL_OUTPUT_DIR", local_out),
                mock.patch("playlist_gen.list_remote_playlists", return_value=["Rock 90s.m3u8"]),
                mock.patch("playlist_gen.read_remote_playlist", return_value=existing_m3u8),
                mock.patch("playlist_gen.scan_catalog_with_display", return_value=(catalog, cached, counts)),
                mock.patch("playlist_gen.upload_playlist_file", side_effect=fake_upload),
                mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
                redirect_stdout(buf),
            ):
                pg.fluxo_editar_playlist("gdrive:Músicas", pg.DEFAULT_IGNORED_FOLDERS, {})

            self.assertEqual(uploaded["filename"], "Rock 90s.m3u8")
            self.assertTrue(
                uploaded["content"].startswith("#EXTM3U\n# ARTISTS: Foo Fighters, Nirvana, Pearl Jam\n")
            )
            self.assertIn("../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", uploaded["content"])
            self.assertIn("../Foo Fighters/1997 - TCATS/01 - Everlong.m4a", uploaded["content"])
            self.assertIn("../Pearl Jam/1991 - Ten/01 - Alive.m4a", uploaded["content"])

            local_saved = local_out / "Rock 90s.m3u8"
            self.assertTrue(local_saved.is_file())
            self.assertEqual(local_saved.read_text(encoding="utf-8"), uploaded["content"])

    def test_fluxo_buscar_por_genero_end_to_end_with_adjustments(self):
        catalog = [
            "Blink-182",
            "Charlie Brown Jr.",
            "Korn",
            "Nirvana",
            "Sublime",
        ]
        cached_tracks = {
            "Blink-182": ["Blink-182/1999 - Enema/01 - Dumpweed.m4a"],
            "Charlie Brown Jr.": ["Charlie Brown Jr./1997 - Transpiracao/01 - Proibida Pra Mim.m4a"],
            "Korn": ["Korn/1998 - Follow the Leader/01 - Freak on a Leash.m4a"],
            "Nirvana": ["Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"],
            "Sublime": ["Sublime/1996 - Sublime/01 - Santeria.m4a"],
        }
        counts = {k: len(v) for k, v in cached_tracks.items()}

        preloaded_cache = {
            "Blink-182": {"genres": ["pop punk", "punk rock"], "country": "US", "nacional": False, "source": "musicbrainz"},
            "Charlie Brown Jr.": {"genres": ["skate punk", "brazilian rock"], "country": "BR", "nacional": True, "source": "musicbrainz"},
            "Korn": {"genres": ["nu-metal", "alternative metal"], "country": "US", "nacional": False, "source": "musicbrainz"},
            "Nirvana": {"genres": ["grunge", "rock"], "country": "US", "nacional": False, "source": "musicbrainz"},
            "Sublime": {"genres": ["ska punk", "reggae rock"], "country": "US", "nacional": False, "source": "musicbrainz"},
        }

        uploaded: dict[str, str] = {}

        def fake_upload(local_path: Path, remote: str, filename: str, config: dict):
            uploaded["filename"] = filename
            uploaded["content"] = local_path.read_text(encoding="utf-8")

        # Filter: "punk, nu metal, ska" + origin [2] (internacionais only -> Blink-182(#1), Korn(#3), Sublime(#5); excludes CBJr(#2))
        # Adjust: "-3, +4" (remove Korn #3, add Nirvana #4 from general Drive catalog) -> Enter to proceed
        # Extra filters: n -> confirm: s -> name: "Skate e Punk" -> local copy: n
        inputs = iter(
            [
                "punk, nu metal, ska",
                "2",
                "-3, +4",
                "",
                "n",
                "s",
                "Skate e Punk",
                "n",
            ]
        )

        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = Path(tmpdir) / "artistas_generos.json"
            gl.save_genre_cache(preloaded_cache, cache_file)

            with (
                mock.patch("playlist_gen.scan_catalog_with_display", return_value=(catalog, cached_tracks, counts)),
                mock.patch("playlist_gen.upload_playlist_file", side_effect=fake_upload),
                mock.patch("builtins.input", side_effect=lambda _prompt="": next(inputs)),
                redirect_stdout(buf),
            ):
                pg.fluxo_buscar_por_genero(
                    "gdrive:Músicas",
                    pg.DEFAULT_IGNORED_FOLDERS,
                    {},
                    cache_path=cache_file,
                )

        self.assertEqual(uploaded["filename"], "Skate e Punk.m3u8")
        self.assertTrue(
            uploaded["content"].startswith("#EXTM3U\n# ARTISTS: Blink-182, Nirvana, Sublime\n")
        )
        self.assertIn("../Blink-182/1999 - Enema/01 - Dumpweed.m4a", uploaded["content"])
        self.assertIn("../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", uploaded["content"])
        self.assertIn("../Sublime/1996 - Sublime/01 - Santeria.m4a", uploaded["content"])
        self.assertNotIn("Charlie Brown Jr.", uploaded["content"])
        self.assertNotIn("Korn", uploaded["content"])


class TestGenreLookup(unittest.TestCase):
    def test_detect_is_brazilian(self):
        self.assertTrue(gl.detect_is_brazilian(country="BR"))
        self.assertTrue(gl.detect_is_brazilian(area_name="Brazil"))
        self.assertTrue(gl.detect_is_brazilian(tags=["rock nacional", "punk"]))
        self.assertFalse(gl.detect_is_brazilian(country="US", tags=["pop punk"]))
        self.assertIsNone(gl.detect_is_brazilian(tags=["rock"]))

    def test_filter_artists_by_genres_word_boundaries_and_origin(self):
        artists = ["Alaska Band", "Blink-182", "Charlie Brown Jr.", "Korn", "Sublime"]
        cache = {
            "Alaska Band": {"genres": ["alaska folk"], "country": "US", "nacional": False},
            "Blink-182": {"genres": ["pop-punk", "punk rock"], "country": "US", "nacional": False},
            "Charlie Brown Jr.": {"genres": ["skate punk", "rock nacional"], "country": "BR", "nacional": True},
            "Korn": {"genres": ["nu-metal"], "country": "US", "nacional": False},
            "Sublime": {"genres": ["ska punk", "reggae rock"], "country": "US", "nacional": False},
        }

        # 'ska' must match Sublime ('ska punk') and NOT Alaska Band ('alaska folk')
        matches_intl = gl.filter_artists_by_genres(
            artists, cache, "pop punk, ska, nu metal, punk", origin_mode="internacional"
        )
        self.assertEqual([m["artist"] for m in matches_intl], ["Blink-182", "Korn", "Sublime"])

        matches_all = gl.filter_artists_by_genres(
            artists, cache, "punk", origin_mode="todos"
        )
        self.assertEqual([m["artist"] for m in matches_all], ["Blink-182", "Charlie Brown Jr.", "Sublime"])

        matches_br = gl.filter_artists_by_genres(
            artists, cache, "punk", origin_mode="nacional"
        )
        self.assertEqual([m["artist"] for m in matches_br], ["Charlie Brown Jr."])

    def test_apply_selection_adjustments(self):
        updated, added, removed, invalid = gl.apply_selection_adjustments(
            "-2, -5, +8, +10-11, -999, foo",
            {1, 2, 5, 7},
            max_index=20,
        )
        self.assertEqual(updated, {1, 7, 8, 10, 11})
        self.assertEqual(added, [8, 10, 11])
        self.assertEqual(removed, [2, 5])
        self.assertEqual(invalid, ["-999", "foo"])

    def test_ensure_artists_in_cache_reuses_variants_and_persists(self):
        calls: list[str] = []

        def fake_fetch(artist_name, deezer_genre_map_holder=None, mb_last_call=None):
            calls.append(artist_name)
            return {
                "genres": ["pop punk", "punk rock"],
                "country": "US",
                "nacional": False,
                "source": "musicbrainz",
                "updated_at": "2026-12-13",
            }, False

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = Path(tmpdir) / "artistas_generos.json"
            with mock.patch("genre_lookup.fetch_artist_genre_metadata", side_effect=fake_fetch):
                cache, stats = gl.ensure_artists_in_cache(
                    ["Blink 182", "blink-182"], cache_path=cache_file
                )

            # Should query API only ONCE for Blink 182 and reuse for blink-182
            self.assertEqual(calls, ["Blink 182"])
            self.assertEqual(stats["fetched"], 1)
            self.assertEqual(stats["reused_variants"], 1)
            self.assertIn("Blink 182", cache)
            self.assertIn("blink-182", cache)

            # Re-loading from disk should require zero API calls
            calls.clear()
            with mock.patch("genre_lookup.fetch_artist_genre_metadata", side_effect=fake_fetch):
                cache2, stats2 = gl.ensure_artists_in_cache(
                    ["Blink 182", "blink-182"], cache_path=cache_file
                )
            self.assertEqual(calls, [])
            self.assertEqual(stats2["already_cached"], 2)
            self.assertEqual(cache2["blink-182"]["genres"], ["pop punk", "punk rock"])

    def test_query_musicbrainz_and_deezer_mocked(self):
        mb_payload = {
            "artists": [
                {
                    "name": "Blink-182",
                    "score": 100,
                    "country": "US",
                    "area": {"name": "United States"},
                    "tags": [
                        {"count": 15, "name": "pop punk"},
                        {"count": 12, "name": "punk rock"},
                        {"count": 8, "name": "skate punk"},
                    ],
                }
            ]
        }
        with mock.patch("genre_lookup.http_get_json", return_value=(mb_payload, None)):
            res, err = gl.query_musicbrainz_artist("Blink 182")
        self.assertIsNone(err)
        self.assertEqual(res["country"], "US")
        self.assertFalse(res["nacional"])
        self.assertEqual(res["genres"], ["pop punk", "punk rock", "skate punk"])

        def fake_deezer_get(url, headers=None, timeout=8.0):
            if "search/artist" in url:
                return {"data": [{"id": 123, "name": "Sublime"}]}, None
            if "/artist/123/albums" in url:
                return {"data": [{"genre_id": 152}, {"genre_id": 144}]}, None
            return None, "http_404"

        with (
            mock.patch("genre_lookup.http_get_json", side_effect=fake_deezer_get),
            mock.patch("genre_lookup.time.sleep"),
        ):
            dz_res, dz_err = gl.query_deezer_artist("Sublime", genre_map={152: "rock", 144: "reggae"})
        self.assertIsNone(dz_err)
        self.assertEqual(dz_res["genres"], ["rock", "reggae"])

    def test_network_error_not_cached_permanently(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_file = Path(tmpdir) / "artistas_generos.json"
            with mock.patch("genre_lookup.fetch_artist_genre_metadata", return_value=(None, True)):
                cache, stats = gl.ensure_artists_in_cache(["Nirvana"], cache_path=cache_file)
            self.assertNotIn("Nirvana", cache)
            self.assertEqual(stats["network_errors"], 1)


if __name__ == "__main__":
    unittest.main()
