import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import genre_lookup as gl
import web_server as ws
from core.catalog import build_artist_album_tree, save_catalog_cache
from core.jobs import JobManager
from core.maintenance import analyze_audit_items


def _find_route_endpoint(app, path: str, method: str = "GET"):
    for route in app.routes:
        if getattr(route, "path", None) == path and method.upper() in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"Rota nao encontrada: {method} {path}")


class TestCoreModules(unittest.TestCase):
    def test_build_artist_album_tree_groups_albums_and_loose_tracks(self):
        tracks = [
            "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
            "Nirvana/1991 - Nevermind/02 - In Bloom.m4a",
            "Nirvana/1993 - In Utero/01 - Serve the Servants.m4a",
            "Nirvana/Loose Track.mp3",
        ]
        tree = build_artist_album_tree("Nirvana", tracks)
        self.assertEqual(tree["total_tracks"], 4)
        self.assertEqual(tree["album_count"], 2)
        self.assertEqual(
            [a["album"] for a in tree["albums"]],
            [
                "1991 - Nevermind",
                "1993 - In Utero",
                "(Faixas Soltas na Raiz)",
            ],
        )

    def test_analyze_audit_items_produces_filterable_rows(self):
        items = [
            {"Path": "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit (Official Video).m4a", "Size": 4_000_000},
            {"Path": "Nirvana/1991 - Nevermind/02 - LowBitrate.mp3", "Size": 600_000},
            {"Path": "Nirvana/1991 - Nevermind/03 - Full Album.m4a", "Size": 25_000_000},
            {"Path": "Nirvana/1991 - Nevermind/04 - Clean Studio.m4a", "Size": 5_000_000},
        ]
        res = analyze_audit_items(items, remote_alvo="gdrive:Músicas", inspect_tags=False)
        self.assertEqual(res["total_analyzed"], 4)
        self.assertEqual(res["summary"]["total_issues"], 3)
        self.assertEqual(res["summary"]["clip_live"], 2)
        self.assertEqual(res["summary"]["low_bitrate"], 1)
        self.assertEqual(res["summary"]["long_duration"], 1)

    def test_job_manager_streams_logs_and_completes(self):
        jm = JobManager()

        def sample_task(log_cb):
            log_cb("step 1")
            log_cb("step 2")
            return {"ok": True}

        jid = jm.start_job("test", sample_task)
        for _ in range(30):
            snap = jm.get_job(jid)
            if snap["status"] != "running":
                break
            time.sleep(0.02)

        self.assertEqual(snap["status"], "done")
        self.assertEqual(snap["logs"], ["step 1", "step 2"])
        self.assertEqual(snap["result"], {"ok": True})
        self.assertEqual(jm.get_job(jid, after=1)["logs"], ["step 2"])


class TestFastAPIBackend(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.catalog_cache = self.tmp_path / "catalogo_cache.json"
        self.genre_cache = self.tmp_path / "artistas_generos.json"

        save_catalog_cache(
            {
                "remote": "gdrive:Músicas",
                "updated_at": "2026-12-13 14:00:00",
                "artists": ["Blink-182", "Charlie Brown Jr.", "Nirvana"],
                "counts": {"Blink-182": 1, "Charlie Brown Jr.": 1, "Nirvana": 2},
                "tracks_by_artist": {
                    "Blink-182": ["Blink-182/1999 - Enema/01 - Dumpweed.m4a"],
                    "Charlie Brown Jr.": ["Charlie Brown Jr./1997 - Transpiracao/01 - Proibida.m4a"],
                    "Nirvana": [
                        "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                        "Nirvana/faixa_solta.m4a",
                    ],
                },
                "total_artists": 3,
                "total_tracks": 4,
            },
            self.catalog_cache,
        )
        gl.save_genre_cache(
            {
                "Blink-182": {"genres": ["pop punk", "punk rock"], "country": "US", "nacional": False, "source": "musicbrainz"},
                "Charlie Brown Jr.": {"genres": ["skate punk", "rock nacional"], "country": "BR", "nacional": True, "source": "musicbrainz"},
                "Nirvana": {"genres": ["grunge", "alternative rock"], "country": "US", "nacional": False, "source": "musicbrainz"},
            },
            self.genre_cache,
        )

        self.patchers = [
            mock.patch.object(ws, "CATALOG_CACHE_FILE", self.catalog_cache),
            mock.patch.object(gl, "GENRE_CACHE_FILE", self.genre_cache),
            mock.patch.object(ws, "get_lan_ip", return_value="192.168.1.50"),
        ]
        for p in self.patchers:
            p.start()

        self.app = ws.create_app(port=8000)

    def tearDown(self):
        for p in self.patchers:
            p.stop()
        self.tmpdir.cleanup()

    def test_frontend_assets_and_status_endpoint(self):
        self.assertTrue((ws.WEB_DIR / "index.html").is_file())
        self.assertTrue((ws.WEB_DIR / "styles.css").is_file())
        self.assertTrue((ws.WEB_DIR / "app.js").is_file())

        serve_index = _find_route_endpoint(self.app, "/", "GET")
        resp = serve_index()
        self.assertTrue(Path(resp.path).is_file())

        api_status = _find_route_endpoint(self.app, "/api/status", "GET")
        st = api_status()
        self.assertEqual(st["port"], 8000)
        self.assertEqual(st["lan_url"], "http://192.168.1.50:8000")
        self.assertEqual(st["catalog_cache"]["total_artists"], 3)

    def test_catalog_and_artist_details(self):
        api_get_catalog = _find_route_endpoint(self.app, "/api/catalog", "GET")
        data = api_get_catalog()
        self.assertTrue(data["cached"])
        self.assertEqual(data["total_artists"], 3)
        self.assertEqual(data["total_tracks"], 4)

        api_get_artist = _find_route_endpoint(self.app, "/api/catalog/artist/{artist_name:path}", "GET")
        tree = api_get_artist("Nirvana", live=False)
        self.assertEqual(tree["artist"], "Nirvana")
        self.assertEqual(tree["total_tracks"], 2)
        self.assertEqual(len(tree["albums"]), 2)

    def test_playlist_genre_filter_preview_and_generate(self):
        api_filter = _find_route_endpoint(self.app, "/api/playlists/filter-genres", "POST")
        res = api_filter(ws.FilterGenresRequest(genres="punk", origin_mode="internacional"))
        self.assertEqual(res["artists"], ["Blink-182"])

        api_preview = _find_route_endpoint(self.app, "/api/playlists/preview", "POST")
        prev = api_preview(ws.PlaylistPreviewRequest(artists=["Blink-182", "Nirvana"]))
        self.assertEqual(prev["total_tracks"], 3)
        self.assertEqual(prev["cola"], "Blink-182, Nirvana")

        uploaded = {}

        def fake_write_upload(filename, content, remote, config, save_local=False):
            uploaded["filename"] = filename
            uploaded["content"] = content
            return {"filename": filename, "remote_path": f"{remote}/Playlists/{filename}", "local_path": None}

        api_generate = _find_route_endpoint(self.app, "/api/playlists/generate", "POST")
        with mock.patch.object(ws, "write_and_upload_playlist", side_effect=fake_write_upload):
            saved = api_generate(ws.PlaylistGenerateRequest(name="Punk Rock", artists=["Blink-182", "Nirvana"]))
        self.assertEqual(saved["total_tracks"], 3)
        self.assertEqual(uploaded["filename"], "Punk Rock.m3u8")
        self.assertTrue(uploaded["content"].startswith("#EXTM3U\n# ARTISTS: Blink-182, Nirvana\n"))
        self.assertIn("../Nirvana/faixa_solta.m4a", uploaded["content"])

    def test_remote_playlist_edit_flow(self):
        existing_content = (
            "#EXTM3U\n"
            "# ARTISTS: Nirvana\n"
            "../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\n"
        )
        api_read = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}", "GET")
        with mock.patch.object(ws, "read_remote_playlist", return_value=existing_content):
            payload = api_read("Rock.m3u8")
        self.assertEqual(payload["matched_artists"], ["Nirvana"])
        self.assertEqual([m["name"] for m in payload["missing_artists"]], ["Blink-182", "Charlie Brown Jr."])

        saved_capture = {}

        def fake_write_upload(filename, content, remote, config, save_local=False):
            saved_capture["filename"] = filename
            saved_capture["content"] = content
            return {"filename": filename, "remote_path": f"{remote}/Playlists/{filename}", "local_path": None}

        api_complete = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}/complete", "POST")
        with (
            mock.patch.object(ws, "read_remote_playlist", return_value=existing_content),
            mock.patch.object(ws, "write_and_upload_playlist", side_effect=fake_write_upload),
        ):
            comp = api_complete("Rock.m3u8", ws.PlaylistCompleteRequest(add_artists=["Blink-182"]))
        self.assertEqual(comp["total_tracks"], 2)
        self.assertTrue(saved_capture["content"].startswith("#EXTM3U\n# ARTISTS: Blink-182, Nirvana\n"))

    def test_match_names_with_candidates_and_recent_artists(self):
        from core.catalog import SUBPROCESS_NO_WINDOW_FLAGS, record_last_download
        import subprocess
        import sys

        if sys.platform == "win32":
            self.assertEqual(SUBPROCESS_NO_WINDOW_FLAGS, subprocess.CREATE_NO_WINDOW)

        # Match pasted list (comma + newline, case-insensitive) restricted to missing candidates
        api_match = _find_route_endpoint(self.app, "/api/playlists/match-names", "POST")
        res = api_match(
            ws.MatchNamesRequest(
                names="blink 182\nCHARLIE BROWN JR., Desconhecido",
                candidates=["Blink-182", "Charlie Brown Jr."],
            )
        )
        self.assertEqual(res["selected"], ["Blink-182", "Charlie Brown Jr."])
        self.assertEqual(res["unmatched"], ["Desconhecido"])

        # Record a last download and verify /api/playlists/recent-artists returns it
        record_last_download(
            ["Foo Fighters", "Sublime"],
            [
                "Foo Fighters/1997 - TCATS/01 - Everlong.m4a",
                "Sublime/1996 - Sublime/01 - Santeria.m4a",
            ],
            query="https://open.spotify.com/album/xyz",
            cache_path=self.catalog_cache,
        )
        api_recent = _find_route_endpoint(self.app, "/api/playlists/recent-artists", "GET")
        recent = api_recent(limit=15)
        self.assertEqual(recent["source"], "ultimo_download")
        self.assertEqual(recent["artists"], ["Foo Fighters", "Sublime"])

    def test_global_silent_popen_patch_and_iniciar_app_safety(self):
        import subprocess
        import sys
        import desktop_app  # noqa: F401
        from core.downloader import _build_silent_env

        if sys.platform == "win32":
            self.assertTrue(getattr(subprocess.Popen, "_music_fetcher_silent", False))
            env = _build_silent_env({})
            self.assertIn("_win_silent", env.get("PYTHONPATH", ""))

        iniciar_code_lines = [
            line for line in Path(ws.BASE_DIR / "iniciar_app.pyw").read_text(encoding="utf-8").splitlines()
            if not line.lstrip().startswith("#")
        ]
        iniciar_code = "\n".join(iniciar_code_lines)
        self.assertNotIn("os.system", iniciar_code)
        self.assertNotIn("python.exe", iniciar_code)


if __name__ == "__main__":
    unittest.main()
