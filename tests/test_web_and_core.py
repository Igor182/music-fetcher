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
        self.favorites_file = self.tmp_path / "favoritas.json"
        self.playlists_summary_cache = self.tmp_path / "playlists_cache.json"
        self.last_session_file = self.tmp_path / "last_session.json"
        self.ui_state_file = self.tmp_path / "ui_state.json"
        self.drive_cache_file = self.tmp_path / "drive_cache.json"
        self.album_years_cache_file = self.tmp_path / "album_years_cache.json"
        self.audio_cache_dir = self.tmp_path / "cache_audio_default"
        self.lyrics_cache_dir = self.tmp_path / "cache_letras_default"
        self.covers_cache_dir = self.tmp_path / "cache_capas_default"
        self.webview_profile_dir = self.tmp_path / "webview_profile_default"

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
            mock.patch.object(ws, "FAVORITES_FILE", self.favorites_file),
            mock.patch.object(ws, "PLAYLISTS_SUMMARY_CACHE_FILE", self.playlists_summary_cache),
            mock.patch.object(ws, "LAST_SESSION_FILE", self.last_session_file),
            mock.patch.object(ws, "UI_STATE_FILE", self.ui_state_file),
            mock.patch.object(ws, "DRIVE_CACHE_FILE", self.drive_cache_file),
            mock.patch.object(ws, "ALBUM_YEARS_CACHE_FILE", self.album_years_cache_file),
            mock.patch.object(ws, "AUDIO_CACHE_DIR", self.audio_cache_dir),
            mock.patch.object(ws, "LYRICS_CACHE_DIR", self.lyrics_cache_dir),
            mock.patch.object(ws, "COVERS_CACHE_DIR", self.covers_cache_dir),
            mock.patch.object(ws, "WEBVIEW_PROFILE_DIR", self.webview_profile_dir),
            mock.patch.object(gl, "GENRE_CACHE_FILE", self.genre_cache),
            mock.patch.object(ws, "get_lan_ip", return_value="192.168.1.50"),
        ]
        for p in self.patchers:
            p.start()

        ws.invalidate_drive_read_caches()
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

    def test_gitignore_includes_window_state_and_cover_cache(self):
        gitignore = (ws.BASE_DIR / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("window_state.json", gitignore)
        self.assertIn("last_session.json", gitignore)
        self.assertIn("ui_state.json", gitignore)
        self.assertIn("drive_cache.json", gitignore)
        self.assertIn("album_years_cache.json", gitignore)
        self.assertIn("cache_capas/", gitignore)
        self.assertIn("cache_audio/", gitignore)
        self.assertIn("cache_letras/", gitignore)
        self.assertIn("webview_profile/", gitignore)
        self.assertIn("favoritas.json", gitignore)
        self.assertIn("playlists_cache.json", gitignore)

    def test_desktop_webview_disables_private_mode_for_media_session(self):
        import types
        import desktop_app

        def fake_start(private_mode=True, storage_path=None, icon=None):
            return None

        fake_webview = types.SimpleNamespace(start=fake_start)
        storage_dir = self.tmp_path / "webview_profile"
        fake_icon = self.tmp_path / "app.ico"
        kwargs = desktop_app.build_webview_start_kwargs(
            fake_webview,
            icon_path=fake_icon,
            storage_dir=storage_dir,
        )
        self.assertIs(kwargs.get("private_mode"), False)
        self.assertEqual(kwargs.get("storage_path"), str(storage_dir))
        self.assertTrue(storage_dir.is_dir())
        self.assertEqual(kwargs.get("icon"), str(fake_icon))

        # Endpoint /api/window/fullscreen delega para callback nativo quando registrado
        api_fs = _find_route_endpoint(self.app, "/api/window/fullscreen", "POST")
        calls = []
        ws.set_fullscreen_callback(lambda want: (calls.append(want) or True))
        try:
            r_on = api_fs(ws.WindowFullscreenRequest(fullscreen=True))
            r_off = api_fs(ws.WindowFullscreenRequest(fullscreen=False))
            self.assertTrue(r_on["handled"])
            self.assertTrue(r_off["handled"])
            self.assertEqual(calls, [True, False])
        finally:
            ws.set_fullscreen_callback(None)

    def test_persistent_ui_state_and_drive_disk_cache(self):
        api_get_ui = _find_route_endpoint(self.app, "/api/ui-state", "GET")
        api_save_ui = _find_route_endpoint(self.app, "/api/ui-state", "POST")

        # Merge parcial em ui_state.json preserva campos salvos anteriormente
        api_save_ui(ws.UiStateUpdateRequest(theme="amoled", accent="purple", nowplaying_open=True))
        api_save_ui(
            ws.UiStateUpdateRequest(
                recent_tracks=[
                    {
                        "path": "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                        "title": "Smells Like Teen Spirit",
                        "artist": "Nirvana",
                        "album": "1991 - Nevermind",
                        "playedAt": 1700000000000,
                    }
                ],
                track_durations={"nirvana/1991 - nevermind/01 - smells like teen spirit.m4a": 301.4},
            )
        )
        loaded = api_get_ui()["state"]
        self.assertEqual(loaded["theme"], "amoled")
        self.assertEqual(loaded["accent"], "purple")
        self.assertIs(loaded["nowplaying_open"], True)
        self.assertEqual(len(loaded["recent_tracks"]), 1)
        self.assertEqual(
            loaded["track_durations"]["nirvana/1991 - nevermind/01 - smells like teen spirit.m4a"],
            301,
        )
        self.assertTrue(self.ui_state_file.is_file())

        # Cache de leituras do Drive persiste em drive_cache.json e sobrevive a reinicio da RAM
        ws.invalidate_drive_read_caches()
        api_list = _find_route_endpoint(self.app, "/api/playlists/remote", "GET")
        api_read = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}", "GET")
        m3u_content = "#EXTM3U\n# ARTISTS: Nirvana\n../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\n"

        with (
            mock.patch.object(ws, "list_remote_playlists", return_value=["Rock.m3u8"]) as m_list,
            mock.patch.object(ws, "read_remote_playlist", return_value=m3u_content) as m_read,
        ):
            self.assertEqual(api_list(refresh=False)["playlists"], ["Rock.m3u8"])
            self.assertEqual(len(api_read("Rock.m3u8", refresh=False)["tracks"]), 1)
            self.assertEqual(m_list.call_count, 1)
            self.assertEqual(m_read.call_count, 1)
            self.assertTrue(self.drive_cache_file.is_file())

            # Simula reinicio completo do servidor (zera RAM, mantem drive_cache.json em disco)
            ws._STREAM_SIZE_CACHE.clear()
            ws._PLAYLIST_LIST_CACHE.clear()
            ws._PLAYLIST_CONTENT_CACHE.clear()
            ws._DRIVE_CACHE_LOADED_PATH = None

            self.assertEqual(api_list(refresh=False)["playlists"], ["Rock.m3u8"])
            self.assertEqual(len(api_read("Rock.m3u8", refresh=False)["tracks"]), 1)
            # Nao precisou chamar rclone novamente apos reinicio
            self.assertEqual(m_list.call_count, 1)
            self.assertEqual(m_read.call_count, 1)

        # invalidate_drive_read_caches remove tambem o arquivo do disco
        ws.invalidate_drive_read_caches()
        self.assertFalse(self.drive_cache_file.is_file())

    def test_album_year_resolution_and_persistent_cache(self):
        import core.covers as covers

        api_year = _find_route_endpoint(self.app, "/api/album/year", "GET")

        # 1. Pasta ja contem ano no nome -> imediato sem rede
        res_folder = api_year(artist="Nirvana", album="1991 - Nevermind")
        self.assertEqual(res_folder["year"], "1991")

        # 2. Pasta sem ano no nome -> consulta API e persiste em album_years_cache.json
        with mock.patch.object(covers, "lookup_album_year_online", return_value="2003") as m_online:
            res1 = api_year(artist="Blink-182", album="Blink-182")
            res2 = api_year(artist="Blink-182", album="Blink-182")
            self.assertEqual(res1["year"], "2003")
            self.assertEqual(res2["year"], "2003")
            self.assertEqual(m_online.call_count, 1)
            self.assertTrue(self.album_years_cache_file.is_file())

    def test_lyrics_lrc_parsing_endpoint_and_disk_cache(self):
        import core.lyrics as ly

        self.assertEqual(ly.clean_title_for_lyrics("01 - Smells Like Teen Spirit (2011 Remaster).m4a"), "Smells Like Teen Spirit")
        parsed = ly.parse_lrc_lines("[00:12.50] Load up on guns\n[00:16.00] Bring your friends")
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["time"], 12.5)
        self.assertEqual(parsed[1]["text"], "Bring your friends")

        api_lyrics = _find_route_endpoint(self.app, "/api/lyrics", "GET")
        fake_res = {
            "found": True,
            "instrumental": False,
            "synced": True,
            "lines": parsed,
            "plain": "Load up on guns\nBring your friends",
            "source": "LRCLIB",
            "matched_artist": "Nirvana",
            "matched_title": "Smells Like Teen Spirit",
            "matched_album": "Nevermind",
        }
        with mock.patch.object(ly, "lookup_lrclib_lyrics", return_value=fake_res) as m_lrc:
            r1 = api_lyrics(artist="Nirvana", title="01 - Smells Like Teen Spirit", album="1991 - Nevermind")
            r2 = api_lyrics(artist="Nirvana", title="01 - Smells Like Teen Spirit", album="1991 - Nevermind")
            self.assertTrue(r1["found"])
            self.assertTrue(r1["synced"])
            self.assertFalse(r1["cached"])
            self.assertTrue(r2["cached"])
            self.assertEqual(m_lrc.call_count, 1)

    def test_desktop_window_state_persistence(self):
        import types
        import desktop_app

        primary = types.SimpleNamespace(x=0, y=0, width=1920, height=1080)
        secondary = types.SimpleNamespace(x=1920, y=0, width=1920, height=1080)
        state_file = self.tmp_path / "window_state.json"

        # Primeira execucao (sem arquivo): centralizado no monitor principal
        first = desktop_app.load_window_state(state_file, screens=[secondary, primary])
        self.assertEqual(first["width"], 1320)
        self.assertEqual(first["height"], 860)
        self.assertEqual(first["x"], (1920 - 1320) // 2)
        self.assertEqual(first["y"], (1080 - 860) // 2)
        self.assertFalse(first["maximized"])

        # Salvar e restaurar posicao/tamanho/maximizado
        saved_in = {"x": 220, "y": 140, "width": 1440, "height": 900, "maximized": True}
        desktop_app.save_window_state(saved_in, state_file)
        restored = desktop_app.load_window_state(state_file, screens=[primary])
        self.assertEqual(restored, saved_in)

        # Monitor desconectado: janela fora da tela e recentralizada mantendo tamanho e maximized
        desktop_app.save_window_state(
            {"x": 4500, "y": 200, "width": 1200, "height": 800, "maximized": False},
            state_file,
        )
        recentered = desktop_app.load_window_state(state_file, screens=[primary])
        self.assertEqual(recentered["width"], 1200)
        self.assertEqual(recentered["height"], 800)
        self.assertEqual(recentered["x"], (1920 - 1200) // 2)
        self.assertEqual(recentered["y"], (1080 - 800) // 2)

        # Eventos de mover, redimensionar, maximizar e fechar
        class FakeEvent:
            def __init__(self):
                self.handlers = []

            def __iadd__(self, fn):
                self.handlers.append(fn)
                return self

            def fire(self, *args):
                for fn in self.handlers:
                    fn(*args)

        fake_events = types.SimpleNamespace(
            moved=FakeEvent(),
            resized=FakeEvent(),
            maximized=FakeEvent(),
            minimized=FakeEvent(),
            restored=FakeEvent(),
            closing=FakeEvent(),
        )
        fake_window = types.SimpleNamespace(
            x=100, y=100, width=1320, height=860, events=fake_events, native=None
        )
        desktop_app.attach_window_state_persistence(
            fake_window,
            {"x": 100, "y": 100, "width": 1320, "height": 860, "maximized": False},
            state_path=state_file,
            debounce_seconds=0,
        )
        fake_window.x, fake_window.y = 250, 120
        fake_events.moved.fire(250, 120)
        fake_window.width, fake_window.height = 1400, 910
        fake_events.resized.fire(1400, 910)
        fake_events.maximized.fire()
        # Mover/redimensionar enquanto maximizado nao deve sobrescrever geometria normal
        fake_events.moved.fire(-8, -8)
        fake_events.resized.fire(1936, 1096)
        fake_events.closing.fire()

        final_state = desktop_app.load_window_state(state_file, screens=[primary])
        self.assertEqual(
            final_state,
            {"x": 250, "y": 120, "width": 1400, "height": 910, "maximized": True},
        )

        # Monitor secundario conectado (direita e esquerda com X negativo) preserva exatamente o monitor
        left_monitor = types.SimpleNamespace(x=-1920, y=0, width=1920, height=1080)
        desktop_app.save_window_state(
            {"x": -1600, "y": 120, "width": 1320, "height": 860, "maximized": True},
            state_file,
        )
        restored_left = desktop_app.load_window_state(state_file, screens=[primary, left_monitor])
        self.assertEqual(restored_left["x"], -1600)
        self.assertTrue(restored_left["maximized"])

        # Se o monitor esquerdo for desconectado, recentraliza automaticamente no principal
        recentered_after_unplug = desktop_app.load_window_state(state_file, screens=[primary])
        self.assertEqual(recentered_after_unplug["x"], (1920 - 1320) // 2)
        self.assertTrue(recentered_after_unplug["maximized"])

        # Janela maximizada movida para monitor 2 (via RestoreBounds nativo) salva coordenadas do monitor 2
        fake_native = types.SimpleNamespace(
            WindowState="Maximized",
            RestoreBounds=types.SimpleNamespace(X=2100, Y=110, Width=1360, Height=880),
            Location=types.SimpleNamespace(X=1912, Y=-8),
            Size=types.SimpleNamespace(Width=1936, Height=1096),
        )
        fake_win_m2 = types.SimpleNamespace(
            x=1912,
            y=-8,
            width=1936,
            height=1096,
            events=types.SimpleNamespace(
                moved=FakeEvent(),
                resized=FakeEvent(),
                maximized=FakeEvent(),
                minimized=FakeEvent(),
                restored=FakeEvent(),
                closing=FakeEvent(),
                closed=FakeEvent(),
            ),
            native=fake_native,
        )
        with mock.patch.object(
            desktop_app, "get_all_screen_rects", return_value=[(0, 0, 1920, 1080), (1920, 0, 1920, 1080)]
        ):
            desktop_app.attach_window_state_persistence(
                fake_win_m2,
                {"x": 300, "y": 110, "width": 1320, "height": 860, "maximized": False},
                state_path=state_file,
                debounce_seconds=0,
            )
            fake_win_m2.events.closing.fire()
        saved_m2 = desktop_app.load_window_state(state_file, screens=[primary, secondary])
        self.assertEqual(saved_m2, {"x": 2100, "y": 110, "width": 1360, "height": 880, "maximized": True})

    def test_spotify_url_cleaning_parsing_and_ytdlp_fallback(self):
        from core import downloader as dl

        # Limpeza de parametros de rastreamento e locale intl-pt
        self.assertEqual(
            dl.clean_spotify_url("https://open.spotify.com/intl-pt/track/4cOdK2wGLETKBW3PvgPWqT?si=abc123&pt=xyz"),
            "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
        )
        self.assertEqual(
            dl.clean_spotify_url("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=999&utm_source=copy-link"),
            "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M",
        )
        self.assertEqual(
            dl.clean_spotify_url("spotify:track:4cOdK2wGLETKBW3PvgPWqT"),
            "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT",
        )

        # Parsing do __NEXT_DATA__ da pagina embed de playlist (nunca coloca nome da playlist como album!)
        embed_playlist_html = (
            '<html><script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"state":{"data":{"entity":{'
            '"name":"This Is Pearl Jam",'
            '"trackList":['
            '{"title":"Black","subtitle":"Pearl Jam"},'
            '{"title":"Basket Case","subtitle":"Green Day,\u00a0Billie Joe"}'
            ']}}}}}}</script></html>'
        )
        parsed_pl = dl.parse_spotify_embed_html(embed_playlist_html, "playlist")
        self.assertIsNotNone(parsed_pl)
        self.assertEqual(parsed_pl["name"], "This Is Pearl Jam")
        self.assertEqual(len(parsed_pl["tracks"]), 2)
        self.assertEqual(parsed_pl["tracks"][0]["artist"], "Pearl Jam")
        self.assertEqual(parsed_pl["tracks"][0]["album"], "")
        self.assertIsNone(parsed_pl["tracks"][0]["track_number"])
        self.assertEqual(parsed_pl["tracks"][1]["artist"], "Green Day")

        # Parsing de meta tags OpenGraph para track
        page_html = (
            '<html><head>'
            '<title>Smells Like Teen Spirit - song and lyrics by Nirvana | Spotify</title>'
            '<meta property="og:title" content="Smells Like Teen Spirit">'
            '<meta property="og:description" content="Nirvana · Nevermind · Song · 1991">'
            '</head></html>'
        )
        parsed_tr = dl.parse_spotify_page_meta_html(page_html, "track")
        self.assertEqual(parsed_tr["tracks"][0]["title"], "Smells Like Teen Spirit")
        self.assertEqual(parsed_tr["tracks"][0]["artist"], "Nirvana")
        self.assertEqual(parsed_tr["tracks"][0]["year"], "1991")

        # Args do spotdl incluem --simple-tui, --print-errors e --use-official-api com credenciais
        args = dl.build_spotdl_quality_and_auth_args(
            {"spotify_client_id": "cid", "spotify_client_secret": "csec"}
        )
        self.assertIn("--simple-tui", args)
        self.assertIn("--print-errors", args)
        self.assertIn("--use-official-api", args)

        # Fluxo integrado: spotdl falha com erro real -> fallback yt-dlp baixa -> rclone sobe
        logs: list[str] = []
        seen_cmds: list[list[str]] = []

        def fake_stream(cmd, env=None, log_cb=None, captured_out=None):
            seen_cmds.append(list(cmd))
            joined = " ".join(cmd)
            if "spotdl" in joined:
                err_line = "SpotifyError: HTTP 429 rate limit exceeded"
                if captured_out is not None:
                    captured_out.append(err_line)
                if log_cb:
                    log_cb(err_line)
                return 1
            if "yt_dlp" in joined or "yt-dlp" in joined:
                out_idx = cmd.index("-o") + 1
                out_path = Path(cmd[out_idx].replace("%(ext)s", "m4a"))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"FAKE_M4A_DATA")
                return 0
            if cmd[0] == "rclone":
                return 0
            return 0

        fake_meta = {
            "kind": "track",
            "name": "Dammit",
            "source": "spotify_embed",
            "tracks": [
                {
                    "artist": "blink-182",
                    "artists_all": "blink-182",
                    "title": "Dammit",
                    "album": "Dude Ranch",
                    "year": "1997",
                    "track_number": 3,
                }
            ],
        }
        cfg = {
            "rclone_remote": "gdrive:Músicas",
            "temp_dir": str(self.tmp_path / "dl_tmp"),
            "audio_format": "m4a",
            "audio_bitrate": "256k",
        }
        with (
            mock.patch.object(dl, "resolve_spotdl_command", return_value=["python", "-m", "spotdl"]),
            mock.patch.object(dl, "resolve_ytdlp_argv", return_value=["python", "-m", "yt_dlp"]),
            mock.patch.object(dl, "run_streaming_subprocess", side_effect=fake_stream),
            mock.patch.object(dl, "fetch_spotify_metadata_fallback", return_value=fake_meta),
            mock.patch.object(dl, "aplicar_metadados_fallback"),
            mock.patch.object(dl, "record_last_download"),
        ):
            res = dl.download_and_upload(
                "https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT?si=track123&pt=abc",
                config=cfg,
                log_cb=logs.append,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["count"], 1)
        # spotdl recebeu URL limpa sem ?si= e &pt=
        self.assertIn("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT", seen_cmds[0])
        self.assertNotIn("?si=", " ".join(seen_cmds[0]))
        # Erro real do spotdl foi capturado e registrado no log
        self.assertTrue(any("HTTP 429 rate limit exceeded" in l for l in logs))
        self.assertTrue(any("FALLBACK" in l for l in logs))

    def test_replace_track_auto_falls_back_to_ytdlp_on_spotdl_session_error(self):
        from core import downloader as dl

        logs: list[str] = []
        seen_cmds: list[list[str]] = []
        applied_meta: list[tuple[dict, bool, bool]] = []

        def fake_stream(cmd, env=None, log_cb=None, captured_out=None):
            seen_cmds.append(list(cmd))
            joined = " ".join(cmd)
            if "spotdl" in joined:
                err_lines = [
                    r"spotapi\song.py:122 in paginate_songs",
                    "BaseClientError: Could not get session auth tokens",
                ]
                for el in err_lines:
                    if captured_out is not None:
                        captured_out.append(el)
                    if log_cb:
                        log_cb(el)
                return 1
            if "yt_dlp" in joined or "yt-dlp" in joined:
                out_idx = cmd.index("-o") + 1
                out_path = Path(cmd[out_idx].replace("%(ext)s", "m4a"))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"FAKE_M4A_REPLACED")
                return 0
            if cmd[0] == "rclone":
                return 0
            return 0

        def fake_apply_meta(path_new, meta_orig, overwrite=False, fetch_cover_if_missing=False):
            applied_meta.append((dict(meta_orig), overwrite, fetch_cover_if_missing))

        meta_sample = {
            "artist": "Nirvana",
            "album_artist": "Nirvana",
            "album": "Nevermind",
            "year": "1991",
            "track": 1,
            "title": "Smells Like Teen Spirit",
            "cover_bytes": None,
            "cover_is_png": False,
        }

        with (
            mock.patch.object(dl.subprocess, "run"),
            mock.patch.object(dl, "extrair_metadados_originais", return_value=meta_sample),
            mock.patch.object(dl, "resolve_spotdl_command", return_value=["python", "-m", "spotdl"]),
            mock.patch.object(dl, "resolve_ytdlp_argv", return_value=["python", "-m", "yt_dlp"]),
            mock.patch.object(dl, "run_streaming_subprocess", side_effect=fake_stream),
            mock.patch.object(dl, "aplicar_metadados_fallback", side_effect=fake_apply_meta),
        ):
            res = dl.replace_track_on_drive(
                rel_path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                remote="gdrive:Músicas",
                config={"audio_format": "m4a", "audio_bitrate": "256k"},
                source_mode="auto",
                log_cb=logs.append,
            )

        self.assertTrue(res["ok"])
        self.assertTrue(res["fallback_used"])
        # Confirmou chamada ao yt-dlp com ytsearch1 official audio
        yt_cmds = [c for c in seen_cmds if "yt_dlp" in " ".join(c)]
        self.assertEqual(len(yt_cmds), 1)
        self.assertIn("ytsearch1:Nirvana - Smells Like Teen Spirit official audio", yt_cmds[0])
        # Confirmou preservacao de metadados com overwrite=True e busca de capa
        self.assertEqual(len(applied_meta), 1)
        meta_passed, overwrite_flag, fetch_cover_flag = applied_meta[0]
        self.assertEqual(meta_passed["artist"], "Nirvana")
        self.assertEqual(meta_passed["album_artist"], "Nirvana")
        self.assertEqual(meta_passed["album"], "Nevermind")
        self.assertEqual(meta_passed["title"], "Smells Like Teen Spirit")
        self.assertEqual(meta_passed["track"], 1)
        self.assertTrue(overwrite_flag)
        self.assertTrue(fetch_cover_flag)
        # Confirmou log claro na UI sobre falha de sessao no spotdl e fallback automatico
        self.assertTrue(any("Falha de sessao no spotdl" in l and "yt-dlp" in l for l in logs))
        self.assertTrue(any("Could not get session auth tokens" in l for l in logs))

    def test_ytdlp_anti_403_format_player_client_js_runtime_and_retry(self):
        from core import downloader as dl

        # Verifica flags com node presente vs ausente
        with (
            mock.patch.object(dl, "resolve_ytdlp_argv", return_value=["python", "-m", "yt_dlp"]),
            mock.patch.object(dl, "detect_js_runtime", return_value="node"),
        ):
            cmd_node = dl.build_ytdlp_audio_cmd(
                "ytsearch1:Pennywise - Same Old Story official audio",
                "out.%(ext)s",
                extractor_args=dl.YTDLP_JS_PRIMARY_EXTRACTOR_ARGS,
            )
        self.assertIn("-f", cmd_node)
        self.assertEqual(cmd_node[cmd_node.index("-f") + 1], "140/234/ba[ext=m4a]/bestaudio/best")
        self.assertIn("--extractor-args", cmd_node)
        self.assertEqual(cmd_node[cmd_node.index("--extractor-args") + 1], "youtube:player_client=tv,web,default")
        self.assertIn("--js-runtimes", cmd_node)
        self.assertEqual(cmd_node[cmd_node.index("--js-runtimes") + 1], "node")
        self.assertNotIn("--rm-cache-dir", cmd_node)

        with (
            mock.patch.object(dl, "resolve_ytdlp_argv", return_value=["python", "-m", "yt_dlp"]),
            mock.patch.object(dl, "detect_js_runtime", return_value=None),
        ):
            cmd_no_node = dl.build_ytdlp_audio_cmd("ytsearch1:test", "out.%(ext)s")
        self.assertNotIn("--js-runtimes", cmd_no_node)
        self.assertNotIn("--extractor-args", cmd_no_node)

        # Retry automatico sem JS runtime ao receber HTTP 403 Forbidden:
        # tentativa 1 usa formato 140/234 no cliente padrao; tentativa 2 usa HLS 234/233 + --rm-cache-dir + default,android_vr,ios
        work_dir = self.tmp_path / "yt_retry_test"
        work_dir.mkdir(parents=True, exist_ok=True)
        seen_cmds: list[list[str]] = []
        logs: list[str] = []

        def fake_stream_403(cmd, env=None, log_cb=None, captured_out=None):
            seen_cmds.append(list(cmd))
            if len(seen_cmds) == 1:
                line = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
                if captured_out is not None:
                    captured_out.append(line)
                if log_cb:
                    log_cb(line)
                return 1
            out_idx = cmd.index("-o") + 1
            out_file = Path(cmd[out_idx].replace("%(ext)s", "m4a"))
            out_file.write_bytes(b"FAKE_M4A_AFTER_403_RETRY")
            return 0

        with (
            mock.patch.object(dl, "resolve_ytdlp_argv", return_value=["python", "-m", "yt_dlp"]),
            mock.patch.object(dl, "detect_js_runtime", return_value=None),
            mock.patch.object(dl, "run_streaming_subprocess", side_effect=fake_stream_403),
        ):
            rc, files = dl.run_ytdlp_with_403_retry(
                target="ytsearch1:Pennywise - Same Old Story - 2005 Remaster official audio",
                output_template=str(work_dir / "track.%(ext)s"),
                work_dir=work_dir,
                audio_format="m4a",
                log_cb=logs.append,
            )

        self.assertEqual(rc, 0)
        self.assertEqual(len(files), 1)
        self.assertEqual(len(seen_cmds), 2)
        self.assertEqual(seen_cmds[0][seen_cmds[0].index("-f") + 1], "140/234/ba[ext=m4a]/bestaudio/best")
        self.assertNotIn("--rm-cache-dir", seen_cmds[0])
        self.assertEqual(seen_cmds[1][seen_cmds[1].index("-f") + 1], "234/233/140/bestaudio/best")
        self.assertEqual(
            seen_cmds[1][seen_cmds[1].index("--extractor-args") + 1],
            "youtube:player_client=default,android_vr,ios",
        )
        self.assertIn("--rm-cache-dir", seen_cmds[1])
        self.assertTrue(any("403" in l and "RETRY" in l for l in logs))

    def test_spotify_playlist_ytdlp_fallback_uses_deezer_itunes_metadata_and_album_folder(self):
        from core import covers, downloader as dl
        import corrigir_recentes_drive as crd

        fake_jpeg = b"\xff\xd8\xff\xe0FAKE_HIGH_RES_COVER"
        enriched_api = {
            "artist": "Pearl Jam",
            "album_artist": "Pearl Jam",
            "album": "Ten",
            "title": "Black",
            "year": "1991",
            "track": 5,
            "cover_url": "https://cdn.example/ten_1000.jpg",
            "cover_bytes": fake_jpeg,
            "cover_is_png": False,
            "source": "deezer",
        }
        fake_spotify_pl = {
            "kind": "playlist",
            "name": "This Is Pearl Jam",
            "source": "spotify_embed",
            "tracks": [
                {
                    "artist": "Pearl Jam",
                    "artists_all": "Pearl Jam",
                    "title": "Black",
                    "album": "This Is Pearl Jam",
                    "year": "",
                    "track_number": 1,
                }
            ],
        }
        run_dir = self.tmp_path / "pl_fallback_run"
        run_dir.mkdir(parents=True, exist_ok=True)
        applied_calls = []

        def fake_ytdlp_retry(target, output_template, work_dir, **kwargs):
            out_file = Path(output_template.replace("%(ext)s", "m4a"))
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(b"FAKE_M4A")
            return 0, [out_file]

        def fake_apply_meta(path_new, meta_orig, overwrite=False, fetch_cover_if_missing=False):
            applied_calls.append((path_new, dict(meta_orig), overwrite, fetch_cover_if_missing))

        with (
            mock.patch.object(dl, "fetch_spotify_metadata_fallback", return_value=fake_spotify_pl),
            mock.patch.object(covers, "lookup_track_metadata", return_value=enriched_api),
            mock.patch.object(dl, "run_ytdlp_with_403_retry", side_effect=fake_ytdlp_retry),
            mock.patch.object(dl, "aplicar_metadados_fallback", side_effect=fake_apply_meta),
        ):
            files = dl.download_spotify_via_ytdlp_fallback(
                "https://open.spotify.com/playlist/37i9dQZF1DZ06evO0ENanq",
                run_dir=run_dir,
                config={"audio_format": "m4a", "audio_bitrate": "256k"},
            )

        self.assertEqual(len(files), 1)
        rel_created = str(files[0].relative_to(run_dir)).replace("\\", "/")
        self.assertEqual(rel_created, "Pearl Jam/Ten/Black.m4a")
        self.assertNotIn("This Is", rel_created)

        _, meta_written, overwrite_flag, _ = applied_calls[0]
        self.assertEqual(meta_written["artist"], "Pearl Jam")
        self.assertEqual(meta_written["album_artist"], "Pearl Jam")
        self.assertEqual(meta_written["album"], "Ten")
        self.assertEqual(meta_written["year"], "1991")
        self.assertEqual(meta_written["track"], 5)
        self.assertEqual(meta_written["cover_bytes"], fake_jpeg)
        self.assertTrue(overwrite_flag)

        # Verifica deteccao de pastas 'This Is ...' no script de correcao
        detected = crd.detect_misorganized_folders(
            {
                "artists": ["Pearl Jam", "This Is Nirvana"],
                "tracks_by_artist": {
                    "Pearl Jam": ["Pearl Jam/This Is Pearl Jam/01 - Black.m4a"],
                    "This Is Nirvana": ["This Is Nirvana/Singles/Smells.m4a"],
                },
            }
        )
        self.assertIn("Pearl Jam/This Is Pearl Jam", detected)
        self.assertIn("This Is Nirvana", detected)

        # 'This Is War' e album real de Thirty Seconds To Mars (nao deve ser tratado como playlist!)
        self.assertFalse(covers.is_likely_playlist_name("This Is War", artist_hint="Thirty Seconds To Mars"))
        self.assertTrue(covers.is_likely_playlist_name("This Is Pearl Jam", artist_hint="Pearl Jam"))
        # Cover de outro artista (Iration) recebe penalidade forte contra o artista original
        score_orig = covers._score_track_candidate(
            "Tom Petty & The Heartbreakers", "Mary Jane's Last Dance", "Greatest Hits",
            "Tom Petty and the Heartbreakers", "Mary Jane's Last Dance",
        )
        score_cover = covers._score_track_candidate(
            "Iration", "Mary Jane's Last Dance", "Where It All Began",
            "Tom Petty and the Heartbreakers", "Mary Jane's Last Dance",
        )
        self.assertGreater(score_orig, score_cover)
        self.assertLess(score_cover, 0)

    def test_cover_cache_and_endpoint(self):
        from core import covers
        from fastapi import HTTPException

        self.assertEqual(covers.clean_album_for_search("1991 - Nevermind"), "Nevermind")
        self.assertEqual(covers.clean_album_for_search("(Faixas Soltas na Raiz)"), "")

        cover_dir = self.tmp_path / "cache_capas"
        fake_jpeg = b"\xff\xd8\xff\xe0FAKE_JPEG_BYTES"
        api_cover = _find_route_endpoint(self.app, "/api/cover", "GET")

        with (
            mock.patch.object(ws, "COVERS_CACHE_DIR", cover_dir),
            mock.patch.object(covers, "lookup_deezer_cover_url", return_value="https://cdn.example/cover.jpg") as m_dz,
            mock.patch.object(covers, "_download_image_bytes", return_value=(fake_jpeg, "image/jpeg")) as m_dl,
        ):
            resp1 = api_cover(artist="Nirvana", album="1991 - Nevermind")
            self.assertEqual(resp1.media_type, "image/jpeg")
            self.assertTrue(Path(resp1.path).is_file())
            self.assertEqual(m_dz.call_count, 1)
            self.assertEqual(m_dl.call_count, 1)

            # Segunda chamada serve direto do cache local sem consultar API
            resp2 = api_cover(artist="Nirvana", album="1991 - Nevermind")
            self.assertEqual(resp2.path, resp1.path)
            self.assertEqual(m_dz.call_count, 1)
            self.assertEqual(m_dl.call_count, 1)

        # Quando nao encontra, retorna 404 para a UI exibir placeholder com iniciais
        with (
            mock.patch.object(ws, "COVERS_CACHE_DIR", cover_dir),
            mock.patch.object(covers, "lookup_deezer_cover_url", return_value=None),
            mock.patch.object(covers, "lookup_itunes_cover_url", return_value=None),
        ):
            with self.assertRaises(HTTPException) as ctx:
                api_cover(artist="Banda Inexistente XYZ", album="")
            self.assertEqual(ctx.exception.status_code, 404)

    def test_embedded_cover_priority_and_strict_album_api_fallback(self):
        from core import audio_cache as ac, covers
        from mutagen.id3 import APIC, ID3

        cover_dir = self.tmp_path / "cache_capas_embedded"
        audio_dir = self.tmp_path / "cache_audio_embedded"
        audio_dir.mkdir(parents=True, exist_ok=True)

        # Cria um arquivo MP3 real com capa PNG embutida (frame APIC) dentro de cache_audio/
        rel_mp3 = "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"
        # Usa um .mp3 no catalogo para testar extracao real de APIC via mutagen
        mp3_rel = "Blink-182/1999 - Enema/01 - Dumpweed.mp3"
        save_catalog_cache(
            {
                "remote": "gdrive:Músicas",
                "updated_at": "2026-12-21 22:00:00",
                "artists": ["Blink-182", "Nirvana"],
                "counts": {"Blink-182": 1, "Nirvana": 1},
                "tracks_by_artist": {
                    "Blink-182": [mp3_rel],
                    "Nirvana": [rel_mp3],
                },
                "total_artists": 2,
                "total_tracks": 2,
            },
            self.catalog_cache,
        )

        fake_png = b"\x89PNG\r\n\x1a\n" + b"FAKE_EMBEDDED_PNG_COVER_DATA"
        cached_mp3 = ac.make_audio_cache_path(mp3_rel, cache_dir=audio_dir)
        cached_mp3.write_bytes(b"")
        tags = ID3()
        tags.add(APIC(encoding=3, mime="image/png", type=3, desc="Cover", data=fake_png))
        tags.save(str(cached_mp3))

        # 1. Prioriza capa embutida do arquivo sem consultar Deezer nem iTunes e salva em cache_capas/
        with (
            mock.patch.object(covers, "lookup_deezer_cover_url") as m_dz,
            mock.patch.object(covers, "lookup_itunes_cover_url") as m_it,
        ):
            res = covers.get_or_fetch_cover(
                "Blink-182",
                "1999 - Enema",
                cache_dir=cover_dir,
                remote="gdrive:Músicas",
                audio_cache_dir=audio_dir,
                catalog_cache_path=self.catalog_cache,
            )
            self.assertIsNotNone(res)
            saved_path, mime = res
            self.assertEqual(mime, "image/png")
            self.assertEqual(saved_path.read_bytes(), fake_png)
            self.assertEqual(m_dz.call_count, 0)
            self.assertEqual(m_it.call_count, 0)

        # 2. Nunca retorna capa generica do artista/outro album quando nome do album nao bate na API
        deezer_wrong_album = {
            "data": [
                {
                    "title": "Greatest Hits Collection",
                    "artist": {"name": "Blink-182"},
                    "cover_big": "https://cdn.deezer.com/images/cover/wrong/500x500.jpg",
                }
            ]
        }
        with mock.patch.object(covers, "_http_get_json", return_value=deezer_wrong_album):
            self.assertIsNone(covers.lookup_deezer_cover_url("Blink-182", "Enema of the State"))

        itunes_wrong_album = {
            "results": [
                {
                    "artistName": "Blink-182",
                    "collectionName": "California",
                    "artworkUrl100": "https://is1.mzstatic.com/image/wrong/100x100bb.jpg",
                }
            ]
        }
        with mock.patch.object(covers, "_http_get_json", return_value=itunes_wrong_album):
            self.assertIsNone(covers.lookup_itunes_cover_url("Blink-182", "Dude Ranch"))

        # 3. clear_album_covers_cache remove capas de albuns e .miss, preservando fotos de artistas
        art_key = covers.make_cover_cache_key("Blink-182", "")
        art_file = cover_dir / f"{art_key}.jpg"
        art_file.write_bytes(b"\xff\xd8\xff\xe0ARTIST_PHOTO")
        miss_file = cover_dir / f"{covers.make_cover_cache_key('Outro', 'Album')}.miss"
        miss_file.write_text("miss\n", encoding="utf-8")

        removed = covers.clear_album_covers_cache(cover_dir)
        self.assertGreaterEqual(removed, 2)
        self.assertTrue(art_file.is_file())
        self.assertFalse(miss_file.exists())
        self.assertFalse(saved_path.exists())

    def test_stream_endpoint_validation_and_rclone_cat(self):
        import os
        import threading
        import types
        from fastapi import HTTPException
        from fastapi.responses import StreamingResponse
        from core import audio_cache as ac
        from core.catalog import RcloneError

        api_stream = _find_route_endpoint(self.app, "/api/stream", "GET")
        api_prefetch = _find_route_endpoint(self.app, "/api/stream/prefetch", "POST")
        fake_req = types.SimpleNamespace(method="GET", headers={}, client=types.SimpleNamespace(host="127.0.0.1"))
        cache_dir = self.tmp_path / "cache_audio"

        # Path traversal e extensao invalida devem retornar 400
        with self.assertRaises(HTTPException) as ctx1:
            api_stream(fake_req, path="../segredo.m4a")
        self.assertEqual(ctx1.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx2:
            api_stream(fake_req, path="Nirvana/readme.txt")
        self.assertEqual(ctx2.exception.status_code, 400)

        # 1. Primeiro GET faz streaming progressivo via rclone cat e salva em paralelo em cache_audio/
        import io

        payload_100 = bytes(range(100))
        cat_cmds = []
        dl_calls = []

        class _FakeCatProc:
            def __init__(self, data: bytes):
                self.stdout = io.BytesIO(data)
                self.stderr = io.BytesIO(b"")
                self._rc = 0

            def poll(self):
                return self._rc

            def wait(self, timeout=None):
                return self._rc

            def terminate(self):
                pass

            def kill(self):
                pass

        def fake_popen(cmd, **kwargs):
            cat_cmds.append(list(cmd))
            offset = 0
            count = None
            if "--offset" in cmd:
                offset = int(cmd[cmd.index("--offset") + 1])
            if "--count" in cmd:
                count = int(cmd[cmd.index("--count") + 1])
            chunk = payload_100[offset : offset + count] if count is not None else payload_100[offset:]
            return _FakeCatProc(chunk)

        def fake_download_to_file(remote, clean_rel, dest_path):
            dl_calls.append((remote, clean_rel))
            dest_path.write_bytes(payload_100)

        with (
            mock.patch.object(ws, "AUDIO_CACHE_DIR", cache_dir),
            mock.patch.object(ws, "_get_remote_file_size", return_value=100) as m_size_initial,
            mock.patch.object(ws.subprocess, "Popen", side_effect=fake_popen),
            mock.patch.object(ac, "_download_remote_to_file", side_effect=fake_download_to_file),
        ):
            resp1 = api_stream(fake_req, path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
            self.assertIsInstance(resp1, StreamingResponse)
            self.assertEqual(resp1.status_code, 200)
            self.assertEqual(resp1.media_type, "audio/mp4")
            self.assertEqual(resp1.headers["accept-ranges"], "bytes")
            # Nao bloqueia em rclone lsjson antes de comecar o stream inicial
            self.assertEqual(m_size_initial.call_count, 0)
            self.assertEqual(len(cat_cmds), 1)
            self.assertIn("--buffer-size", cat_cmds[0])
            self.assertIn("16M", cat_cmds[0])
            self.assertIn("--low-level-retries", cat_cmds[0])
            self.assertIn("6", cat_cmds[0])

            # Consome o stream progressivo (simula navegador recebendo chunks) -> grava cache_audio/ em paralelo
            import asyncio

            async def _collect(ait):
                buf = bytearray()
                async for c in ait:
                    buf.extend(c)
                return bytes(buf)

            streamed_bytes = asyncio.run(_collect(resp1.body_iterator))
            self.assertEqual(streamed_bytes, payload_100)

            # 2. Segundo GET com Range: bytes=0- serve direto do disco (206) sem chamar rclone cat de novo
            range0_req = types.SimpleNamespace(method="GET", headers={"range": "bytes=0-"}, client=types.SimpleNamespace(host="127.0.0.1"))
            resp_r0 = api_stream(range0_req, path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
            self.assertEqual(resp_r0.status_code, 206)
            self.assertEqual(resp_r0.headers["content-range"], "bytes 0-99/100")
            self.assertEqual(resp_r0.headers["content-length"], "100")
            self.assertEqual(len(cat_cmds), 1)

            # 3. Seek parcial Range: bytes=10-19 retorna 206 e o fatiamento exato do disco
            range_req = types.SimpleNamespace(method="GET", headers={"range": "bytes=10-19"}, client=types.SimpleNamespace(host="127.0.0.1"))
            resp_seek = api_stream(range_req, path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
            self.assertEqual(resp_seek.status_code, 206)
            self.assertEqual(resp_seek.headers["content-range"], "bytes 10-19/100")
            self.assertEqual(resp_seek.headers["content-length"], "10")
            cached_file = ac.get_cached_audio_path("Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", cache_dir=cache_dir)
            self.assertIsNotNone(cached_file)
            self.assertEqual(b"".join(ws._iter_local_file_range(cached_file, 10, 10)), payload_100[10:20])

            # 4. HEAD em arquivo em cache responde instantaneamente do disco sem lsjson
            head_req = types.SimpleNamespace(method="HEAD", headers={}, client=types.SimpleNamespace(host="127.0.0.1"))
            with mock.patch.object(ws, "_get_remote_file_size") as m_size:
                resp_head = api_stream(head_req, path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
                self.assertEqual(resp_head.status_code, 200)
                self.assertEqual(resp_head.headers["accept-ranges"], "bytes")
                self.assertEqual(resp_head.headers["content-length"], "100")
                self.assertEqual(m_size.call_count, 0)

            # 5. Prefetch de faixa ja em cache retorna hit; faixa nova baixa em background
            pf_hit = api_prefetch(path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
            self.assertTrue(pf_hit["cached"])
            self.assertEqual(pf_hit["status"], "hit")

            pf_miss = api_prefetch(path="Nirvana/faixa_solta.m4a")
            self.assertFalse(pf_miss["cached"])
            self.assertEqual(pf_miss["status"], "prefetching")
            for _ in range(40):
                if ac.get_cached_audio_path("Nirvana/faixa_solta.m4a", cache_dir=cache_dir, touch=False):
                    break
                time.sleep(0.02)
            self.assertIsNotNone(ac.get_cached_audio_path("Nirvana/faixa_solta.m4a", cache_dir=cache_dir, touch=False))

        # 6. Lock por path evita baixar duas vezes em requisicoes simultaneas
        concurrent_dir = self.tmp_path / "cache_concurrent"
        concurrent_downloads = 0
        dl_lock = threading.Lock()

        def slow_download(remote, clean_rel, dest_path):
            nonlocal concurrent_downloads
            time.sleep(0.08)
            with dl_lock:
                concurrent_downloads += 1
            dest_path.write_bytes(b"AUDIO_DATA_SHARED")

        results = []
        with mock.patch.object(ac, "_download_remote_to_file", side_effect=slow_download):
            def _worker():
                results.append(ac.ensure_audio_cached("gdrive:Músicas", "Blink-182/song.m4a", cache_dir=concurrent_dir))

            t1 = threading.Thread(target=_worker)
            t2 = threading.Thread(target=_worker)
            t1.start()
            t2.start()
            t1.join()
            t2.join()

        self.assertEqual(concurrent_downloads, 1)
        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], results[1])

        # 7. Politica LRU remove arquivos menos recentemente acessados ao exceder limite
        lru_dir = self.tmp_path / "cache_lru"
        lru_dir.mkdir(parents=True, exist_ok=True)
        f_old = ac.make_audio_cache_path("Artist/old.m4a", cache_dir=lru_dir)
        f_mid = ac.make_audio_cache_path("Artist/mid.m4a", cache_dir=lru_dir)
        f_new = ac.make_audio_cache_path("Artist/new.m4a", cache_dir=lru_dir)
        f_old.write_bytes(b"1" * 60)
        f_mid.write_bytes(b"2" * 60)
        f_new.write_bytes(b"3" * 60)
        os.utime(f_old, (1000, 1000))
        os.utime(f_mid, (2000, 2000))
        os.utime(f_new, (3000, 3000))

        evict_stats = ac.enforce_lru_limit(cache_dir=lru_dir, max_bytes=125, protect_path=f_new)
        self.assertEqual(evict_stats["evicted_count"], 1)
        self.assertFalse(f_old.exists())
        self.assertTrue(f_mid.exists())
        self.assertTrue(f_new.exists())
        self.assertLessEqual(evict_stats["total_bytes"], 125)

        # 8. Cache de tamanho lsjson e 404 para arquivo inexistente no Drive
        ws._STREAM_SIZE_CACHE.clear()
        lsjson_out = types.SimpleNamespace(returncode=0, stdout='{"Size": 543210}', stderr="")
        with mock.patch.object(ws.subprocess, "run", return_value=lsjson_out) as m_lsjson:
            s1 = ws._get_remote_file_size("gdrive:Músicas", "Nirvana/cache_test.m4a")
            s2 = ws._get_remote_file_size("gdrive:Músicas", "Nirvana/cache_test.m4a")
            self.assertEqual(s1, 543210)
            self.assertEqual(s2, 543210)
            self.assertEqual(m_lsjson.call_count, 1)

        class _FakeNotFoundProc:
            def __init__(self):
                self.stdout = io.BytesIO(b"")
                self.stderr = io.BytesIO(b"ERROR : object not found")

            def poll(self):
                return 3

            def wait(self, timeout=None):
                return 3

            def terminate(self):
                pass

            def kill(self):
                pass

        with (
            mock.patch.object(ws, "AUDIO_CACHE_DIR", cache_dir),
            mock.patch.object(ws, "_get_remote_file_size", return_value=None),
            mock.patch.object(ws.subprocess, "Popen", return_value=_FakeNotFoundProc()),
        ):
            with self.assertRaises(HTTPException) as ctx404:
                api_stream(fake_req, path="Nirvana/inexistente.m4a")
            self.assertEqual(ctx404.exception.status_code, 404)

    def test_drive_read_caches_and_invalidation(self):
        ws.invalidate_drive_read_caches()
        api_list = _find_route_endpoint(self.app, "/api/playlists/remote", "GET")
        api_read = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}", "GET")
        api_save = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}/tracks", "PUT")

        with mock.patch.object(ws, "list_remote_playlists", return_value=["Rock.m3u8"]) as m_list:
            r1 = api_list(refresh=False)
            r2 = api_list(refresh=False)
            self.assertEqual(r1["playlists"], ["Rock.m3u8"])
            self.assertEqual(r2["playlists"], ["Rock.m3u8"])
            self.assertEqual(m_list.call_count, 1)

            # refresh=True recarrega do Drive
            api_list(refresh=True)
            self.assertEqual(m_list.call_count, 2)

        initial_m3u = "#EXTM3U\n# ARTISTS: Nirvana\n../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\n"
        with mock.patch.object(ws, "read_remote_playlist", return_value=initial_m3u) as m_read:
            p1 = api_read("Rock.m3u8", refresh=False)
            p2 = api_read("Rock.m3u8", refresh=False)
            self.assertEqual(len(p1["tracks"]), 1)
            self.assertEqual(len(p2["tracks"]), 1)
            self.assertEqual(m_read.call_count, 1)

            # Salvar alteracoes atualiza o cache imediatamente sem precisar reler do Drive
            with mock.patch.object(
                ws,
                "write_and_upload_playlist",
                return_value={"filename": "Rock.m3u8", "remote_path": "gdrive:Músicas/Playlists/Rock.m3u8", "local_path": None},
            ):
                api_save(
                    "Rock.m3u8",
                    ws.PlaylistSaveTracksRequest(
                        tracks=[
                            "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                            "Blink-182/1999 - Enema/01 - Dumpweed.m4a",
                        ]
                    ),
                )

            p3 = api_read("Rock.m3u8", refresh=False)
            self.assertEqual(len(p3["tracks"]), 2)
            self.assertEqual(m_read.call_count, 1)

            # Invalidacao geral (ex: Atualizar do Drive) limpa cache e obriga nova leitura
            ws.invalidate_drive_read_caches()
            api_read("Rock.m3u8", refresh=False)
            self.assertEqual(m_read.call_count, 2)

        # Endpoint /api/playlists/summary retorna contagem e mosaico para a Home usando cache
        api_summary = _find_route_endpoint(self.app, "/api/playlists/summary", "GET")
        ws.invalidate_drive_read_caches()
        with (
            mock.patch.object(ws, "list_remote_playlists", return_value=["Rock.m3u8"]),
            mock.patch.object(ws, "read_remote_playlist", return_value=initial_m3u) as m_sum_read,
        ):
            s1 = api_summary(refresh=False)
            self.assertEqual(len(s1["playlists"]), 1)
            self.assertEqual(s1["playlists"][0]["display_name"], "Rock")
            self.assertEqual(s1["playlists"][0]["track_count"], 1)
            self.assertEqual(
                s1["playlists"][0]["mosaic_covers"],
                [{"artist": "Nirvana", "album": "1991 - Nevermind"}],
            )
            # Segunda chamada aproveita cache sem reler do Drive
            api_summary(refresh=False)
            self.assertEqual(m_sum_read.call_count, 1)

    def test_spotify_playlist_editor_tracks_search_and_save(self):
        existing_content = (
            "#EXTM3U\n"
            "# ARTISTS: Nirvana\n"
            "../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\n"
        )
        api_read = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}", "GET")
        with mock.patch.object(ws, "read_remote_playlist", return_value=existing_content):
            payload = api_read("Rock.m3u8")

        self.assertEqual(payload["display_name"], "Rock")
        self.assertEqual(len(payload["tracks"]), 1)
        self.assertEqual(payload["tracks"][0]["title"], "Smells Like Teen Spirit")
        self.assertEqual(payload["tracks"][0]["artist"], "Nirvana")
        self.assertEqual(payload["tracks"][0]["album"], "1991 - Nevermind")
        self.assertEqual(payload["mosaic_covers"], [{"artist": "Nirvana", "album": "1991 - Nevermind"}])

        # Busca rapida de faixas no catalogo
        api_search = _find_route_endpoint(self.app, "/api/catalog/tracks/search", "GET")
        search_res = api_search(q="blink dumpweed", limit=20)
        self.assertEqual(search_res["total"], 1)
        self.assertEqual(search_res["items"][0]["artist"], "Blink-182")
        self.assertEqual(search_res["items"][0]["title"], "Dumpweed")

        # Mix aleatorio (catalogo inteiro e filtrado por genero)
        api_random = _find_route_endpoint(self.app, "/api/catalog/tracks/random", "GET")
        rand_all = api_random(limit=10, genre="")
        self.assertEqual(rand_all["total"], 4)
        self.assertEqual(len(rand_all["items"]), 4)

        rand_grunge = api_random(limit=10, genre="grunge")
        self.assertEqual(rand_grunge["total"], 2)
        self.assertTrue(all(it["artist"] == "Nirvana" for it in rand_grunge["items"]))

        # Salvar alteracoes (adicao/remocao de faixas) mantendo caminhos relativos para o Musicolet
        saved_capture = {}

        def fake_write_upload(filename, content, remote, config, save_local=False):
            saved_capture["filename"] = filename
            saved_capture["content"] = content
            return {"filename": filename, "remote_path": f"{remote}/Playlists/{filename}", "local_path": None}

        api_save_tracks = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}/tracks", "PUT")
        with mock.patch.object(ws, "write_and_upload_playlist", side_effect=fake_write_upload):
            saved = api_save_tracks(
                "Rock.m3u8",
                ws.PlaylistSaveTracksRequest(
                    tracks=[
                        "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                        "../Blink-182/1999 - Enema/01 - Dumpweed.m4a",
                    ]
                ),
            )

        self.assertEqual(saved["total_tracks"], 2)
        self.assertEqual(saved["artists"], ["Blink-182", "Nirvana"])
        self.assertIn("#EXTM3U\n# ARTISTS: Blink-182, Nirvana\n", saved_capture["content"])
        self.assertIn("../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", saved_capture["content"])
        self.assertIn("../Blink-182/1999 - Enema/01 - Dumpweed.m4a", saved_capture["content"])

    def test_frontend_contains_grid_covers_and_mini_player(self):
        html = (ws.WEB_DIR / "index.html").read_text(encoding="utf-8")
        css = (ws.WEB_DIR / "styles.css").read_text(encoding="utf-8")
        js = (ws.WEB_DIR / "app.js").read_text(encoding="utf-8")

        # Home como aba padrao e primeira opcao do menu lateral
        self.assertIn('<button class="nav-item active" data-tab="home"', html)
        self.assertIn('<section class="tab-panel active" id="tab-home">', html)
        self.assertIn('id="home-playlists-grid"', html)
        self.assertIn('id="home-recent-grid"', html)
        self.assertIn('id="home-artists-grid"', html)
        self.assertLess(html.index('data-tab="home"'), html.index('data-tab="catalog"'))

        # Mini player sempre renderizado (sem classe hidden) com memoria de ultima faixa, Shuffle, Repeat e Favoritar
        self.assertIn('<div class="mini-player is-idle" id="mini-player"', html)
        self.assertNotIn('class="mini-player hidden"', html)
        self.assertIn('id="mp-shuffle-btn"', html)
        self.assertIn('id="mp-repeat-btn"', html)
        self.assertIn('id="mp-fav-btn"', html)
        self.assertLess(html.index('id="mp-shuffle-btn"'), html.index('id="mp-prev-btn"'))
        self.assertLess(html.index('id="mp-next-btn"'), html.index('id="mp-repeat-btn"'))

        # Home interativa: busca global, me surpreenda, chips de genero, favoritas e shuffle em playlist
        self.assertIn('id="home-global-search"', html)
        self.assertIn('id="home-search-results"', html)
        self.assertIn('id="btn-home-surprise"', html)
        self.assertIn('id="home-genre-chips"', html)
        self.assertIn('id="home-genre-spotlight"', html)
        self.assertIn('id="home-favorites-grid"', html)
        self.assertIn('id="btn-pl-shuffle-all"', html)

        self.assertIn("music_fetcher_last_track", js)
        self.assertIn("music_fetcher_recent_tracks", js)
        self.assertIn("music_fetcher_favorite_tracks", js)
        self.assertIn("music_fetcher_player_shuffle", js)
        self.assertIn("music_fetcher_player_repeat", js)
        self.assertIn("restoreLastTrackState", js)
        self.assertIn("saveLastTrackState", js)
        self.assertIn("/api/playlists/summary", js)
        self.assertIn("/api/catalog/tracks/random", js)
        self.assertIn("buildShuffledQueue", js)
        self.assertIn("cycleRepeatMode", js)
        self.assertIn("toggleFavoriteTrack", js)

        self.assertIn('id="catalog-view-toggle"', html)
        self.assertIn('data-view="grade"', html)
        self.assertIn('id="mini-player-audio"', html)
        self.assertIn('id="pl-spotify-viewer"', html)
        self.assertIn('id="pl-hero-mosaic"', html)
        self.assertIn('id="btn-pl-play-all"', html)
        self.assertIn('id="btn-pl-toggle-add-track"', html)
        self.assertIn('id="btn-pl-save-tracks"', html)
        self.assertIn("grid-template-columns: repeat(auto-fill, minmax(260px, 1fr))", css)
        self.assertIn("music_fetcher_catalog_view", js)
        self.assertIn('loading="lazy"', js)
        self.assertIn("/api/cover?", js)
        self.assertIn("/api/stream?path=", js)
        self.assertIn("btn-play-track", js)
        self.assertIn("mpAudio.seekable", js)
        self.assertIn("playFromQueue", js)
        self.assertIn("playNextInQueue", js)
        self.assertIn("/api/stream/prefetch?path=", js)
        self.assertIn("prefetchNextInQueue", js)

        # Novas secoes da Home, Musicas Curtidas persistente e menu de contexto
        self.assertIn('id="home-mixes-grid"', html)
        self.assertIn('id="home-albums-grid"', html)
        self.assertIn('id="btn-home-playlists-retry"', html)
        self.assertIn('id="track-context-menu"', html)
        self.assertIn('id="add-to-playlist-modal"', html)
        self.assertIn('id="edit-meta-modal"', html)
        self.assertIn('id="delete-track-modal"', html)
        self.assertIn(".liked-card", css)
        self.assertIn(".context-menu", css)
        self.assertIn(".home-artists-explore", css)
        self.assertIn("/api/favorites", js)
        self.assertIn("/api/catalog/albums/random", js)
        self.assertIn("/api/catalog/track/edit", js)
        self.assertIn("/api/catalog/track/delete", js)
        self.assertIn("contextmenu", js)
        self.assertIn("openTrackContextMenu", js)

        # Fila de Reproducao (Queue) estilo Spotify
        self.assertIn('id="mp-queue-btn"', html)
        self.assertIn('id="queue-drawer"', html)
        self.assertIn('id="queue-now-playing"', html)
        self.assertIn('id="queue-up-next-list"', html)
        self.assertIn('id="btn-queue-clear"', html)
        self.assertIn('id="btn-queue-shuffle-next"', html)
        self.assertIn('data-ctx-action="add-to-queue"', html)
        self.assertIn(".queue-drawer.open", css)
        self.assertIn(".mp-queue-btn.active", css)
        self.assertIn("renderQueueDrawer", js)
        self.assertIn("toggleQueueDrawer", js)
        self.assertIn("addTrackToQueue", js)
        self.assertIn("removeQueueItemAt", js)
        self.assertIn("clearUpcomingQueue", js)

        # Artista clicavel, Modo Tela Cheia ("Now Playing") e fila inteligente na busca
        self.assertIn('id="mp-fullscreen-btn"', html)
        self.assertIn('id="fs-player"', html)
        self.assertIn('id="fs-cover"', html)
        self.assertIn('id="fs-title"', html)
        self.assertIn('id="fs-artist"', html)
        self.assertIn('id="fs-seek"', html)
        self.assertIn('id="btn-close-fs-player"', html)
        self.assertIn(".artist-link", css)
        self.assertIn(".fs-player.open", css)
        self.assertIn("renderArtistLinkHtml", js)
        self.assertIn("toggleFullscreenPlayer", js)
        self.assertIn("playSearchTrackWithSmartQueue", js)
        self.assertIn("/api/session/last", js)
        self.assertIn("sendBeacon", js)
        self.assertIn("pagehide", js)
        self.assertIn("restoreSessionFromServer", js)
        self.assertIn("buildSessionSnapshot", js)

        # Grade de albuns do artista, pagina dedicada do album e link clicavel do album
        self.assertIn('id="album-page-view"', html)
        self.assertIn('id="album-hero"', html)
        self.assertIn('id="album-tracks-list"', html)
        self.assertIn('id="btn-album-play"', html)
        self.assertIn('id="btn-album-shuffle"', html)
        self.assertIn('id="btn-album-back"', html)
        self.assertIn(".artist-albums-grid", css)
        self.assertIn(".album-spotify-card", css)
        self.assertIn(".album-link", css)
        self.assertIn("music_fetcher_artist_albums_view", js)
        self.assertIn("renderAlbumLinkHtml", js)
        self.assertIn("openAlbumPage", js)
        self.assertIn("renderAlbumPage", js)

        # Organizador de faixas soltas, Media Session API, Criador Inteligente e Temas/Paletas
        self.assertIn('id="loose-organizer-card"', html)
        self.assertIn('id="loose-artist-input"', html)
        self.assertIn('id="loose-table-body"', html)
        self.assertIn('id="btn-loose-apply"', html)
        self.assertIn('id="pl-mode-smart"', html)
        self.assertIn('id="smart-pl-query"', html)
        self.assertIn('id="btn-smart-pl-save"', html)
        self.assertIn('id="btn-appearance-toggle"', html)
        self.assertIn('id="appearance-popover"', html)
        self.assertIn(':root[data-theme="light"]', css)
        self.assertIn(':root[data-accent="blue"]', css)
        self.assertIn(':root[data-accent="purple"]', css)
        self.assertIn(':root[data-accent="amber"]', css)
        self.assertIn(':root[data-accent="coral"]', css)
        self.assertIn("navigator.mediaSession", js)
        self.assertIn("setPositionState", js)
        self.assertIn("setActionHandler", js)
        self.assertIn("initMediaSessionHandlers", js)
        self.assertIn("applyAppearance", js)
        self.assertIn("/api/playlists/smart-preview", js)
        self.assertIn("/api/maintenance/loose-tracks/scan", js)

        # Reformulacao da Home (estilo Spotify), Painel Lateral Tocando Agora e Tema Preto AMOLED
        self.assertIn('id="home-quick-grid"', html)
        self.assertIn('id="home-because-grid"', html)
        self.assertIn('id="home-gems-grid"', html)
        self.assertIn('id="nowplaying-panel"', html)
        self.assertIn('id="mp-nowplaying-btn"', html)
        self.assertIn('id="np-next-list"', html)
        self.assertIn('id="btn-np-open-queue"', html)
        self.assertIn('data-theme-choice="amoled"', html)
        self.assertIn(':root[data-theme="amoled"]', css)
        self.assertIn(".home-quick-grid", css)
        self.assertIn(".home-carousel-row", css)
        self.assertIn(".home-artists-circular", css)
        self.assertIn(".nowplaying-panel.open", css)
        self.assertIn("renderHomeQuickGrid", js)
        self.assertIn("renderHomeBecauseYouListened", js)
        self.assertIn("renderHomeHiddenGems", js)
        self.assertIn("toggleNowPlayingPanel", js)
        self.assertIn("renderNowPlayingPanel", js)
        self.assertIn("music_fetcher_nowplaying_open", js)

        # Carrossel com setas laterais e Letras sincronizadas (LRCLIB)
        self.assertIn('class="carousel-shell"', html)
        self.assertIn('class="carousel-arrow prev hidden"', html)
        self.assertIn('id="lyrics-drawer"', html)
        self.assertIn('id="mp-lyrics-btn"', html)
        self.assertIn('id="fs-lyrics-btn"', html)
        self.assertIn('id="fs-lyrics-body"', html)
        self.assertIn(".carousel-arrow", css)
        self.assertIn(".lyrics-drawer.open", css)
        self.assertIn(".fs-stage.has-lyrics", css)
        self.assertIn("initCarouselArrows", js)
        self.assertIn("toggleLyricsDrawer", js)
        self.assertIn("toggleFullscreenLyrics", js)
        self.assertIn("/api/lyrics?", js)

    def test_smart_playlist_parser_preview_and_save(self):
        from core.playlists import parse_smart_playlist_query

        p70 = parse_smart_playlist_query("rock anos 70")
        self.assertIn("rock", p70["genres"])
        self.assertEqual((p70["year_min"], p70["year_max"]), (1970, 1979))

        p90 = parse_smart_playlist_query("punk 90")
        self.assertIn("punk", p90["genres"])
        self.assertEqual((p90["year_min"], p90["year_max"]), (1990, 1999))

        pmpb = parse_smart_playlist_query("mpb calmo")
        self.assertIn("mpb", pmpb["genres"])
        self.assertEqual(pmpb["origin_mode"], "nacional")
        self.assertIn("Calmo", pmpb["moods"])

        # Preview via endpoint no catalogo de teste (com busca externa mockada + fallback local)
        import core.playlists as pl_mod

        api_smart_prev = _find_route_endpoint(self.app, "/api/playlists/smart-preview", "POST")
        with mock.patch.object(
            pl_mod,
            "lookup_external_smart_tracks",
            return_value={
                "source": "Deezer",
                "playlists": ["Punk 90s Classics"],
                "items": [
                    {
                        "title": "Dumpweed",
                        "artist": "Blink-182",
                        "album": "Enema of the State",
                        "cover_url": "https://cdn.deezer.com/enema.jpg",
                        "duration": 144,
                        "source": "Deezer",
                        "query": "Blink-182 - Dumpweed",
                    },
                    {
                        "title": "Basket Case",
                        "artist": "Green Day",
                        "album": "Dookie",
                        "cover_url": "https://cdn.deezer.com/dookie.jpg",
                        "duration": 182,
                        "source": "Deezer",
                        "query": "Green Day - Basket Case",
                    },
                ],
            },
        ):
            prev_punk90 = api_smart_prev(ws.SmartPlaylistPreviewRequest(query="punk anos 90"))
            self.assertEqual(prev_punk90["total"], 2)
            self.assertEqual(prev_punk90["external_source"], "Deezer")
            self.assertEqual(prev_punk90["deezer_matched_count"], 1)
            self.assertEqual(prev_punk90["tracks"][0]["artist"], "Blink-182")
            self.assertTrue(prev_punk90["tracks"][0]["in_drive"])
            self.assertEqual(prev_punk90["tracks"][0]["matched_by"], "deezer")
            self.assertEqual(len(prev_punk90["external_suggestions"]), 1)
            self.assertEqual(prev_punk90["external_suggestions"][0]["title"], "Basket Case")
            artists_found = {t["artist"] for t in prev_punk90["tracks"]}
            self.assertEqual(artists_found, {"Blink-182", "Charlie Brown Jr."})

        # Fallback puramente local quando API externa falha/vazio
        with mock.patch.object(pl_mod, "lookup_external_smart_tracks", return_value={"source": "", "playlists": [], "items": []}):
            prev_br = api_smart_prev(ws.SmartPlaylistPreviewRequest(query="punk nacional anos 90"))
            self.assertEqual(prev_br["total"], 1)
            self.assertEqual(prev_br["tracks"][0]["artist"], "Charlie Brown Jr.")

        # Endpoint /api/playlists/smart-download-track baixa e atualiza catalogo local
        api_smart_dl = _find_route_endpoint(self.app, "/api/playlists/smart-download-track", "POST")
        api_job = _find_route_endpoint(self.app, "/api/jobs/{job_id}", "GET")
        with mock.patch.object(
            ws,
            "download_and_upload",
            return_value={
                "ok": True,
                "files": ["Green Day/1994 - Dookie/07 - Basket Case.m4a"],
                "artists": ["Green Day"],
                "count": 1,
                "remote": "gdrive:Músicas",
            },
        ):
            job_resp = api_smart_dl(
                ws.SmartPlaylistDownloadTrackRequest(artist="Green Day", title="Basket Case", album="Dookie")
            )
            snap = None
            for _ in range(40):
                snap = api_job(job_resp["job_id"], after=0)
                if snap["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(snap["status"], "done")
            self.assertEqual(snap["result"]["track"]["artist"], "Green Day")
            self.assertTrue(snap["result"]["track"]["in_drive"])
            # Verifica que entrou no catalogo local
            from core.catalog import load_catalog_cache

            updated_cat = load_catalog_cache(self.catalog_cache)
            self.assertIn("Green Day", updated_cat["artists"])

        # Salvar playlist inteligente gera .m3u8 e atualiza playlists_cache.json
        uploaded = {}

        def fake_upload(filename, content, remote, config, save_local=False):
            uploaded["filename"] = filename
            uploaded["content"] = content
            return {"filename": filename, "remote_path": f"{remote}/Playlists/{filename}", "local_path": None}

        api_smart_save = _find_route_endpoint(self.app, "/api/playlists/smart-save", "POST")
        with mock.patch.object(ws, "write_and_upload_playlist", side_effect=fake_upload):
            saved = api_smart_save(
                ws.SmartPlaylistSaveRequest(
                    name="Punk Anos 90",
                    tracks=[t["path"] for t in prev_punk90["tracks"]],
                )
            )
        self.assertEqual(saved["total_tracks"], 2)
        self.assertEqual(uploaded["filename"], "Punk Anos 90.m3u8")
        self.assertIn("../Blink-182/1999 - Enema/01 - Dumpweed.m4a", uploaded["content"])
        disk_sum = ws.load_playlists_summary_disk_cache(self.playlists_summary_cache)
        self.assertIsNotNone(disk_sum)
        self.assertTrue(any(p["filename"] == "Punk Anos 90.m3u8" for p in disk_sum["playlists"]))

    def test_loose_tracks_organizer_scan_and_apply(self):
        import types
        from core import audio_cache as ac, covers, downloader as dl, maintenance
        from core.catalog import load_catalog_cache

        # 1. Lista artistas com faixas soltas no catalogo de teste ('Nirvana/faixa_solta.m4a')
        api_loose_artists = _find_route_endpoint(self.app, "/api/maintenance/loose-tracks/artists", "GET")
        info = api_loose_artists()
        self.assertEqual(info["total_artists"], 1)
        self.assertEqual(info["total_loose"], 1)
        self.assertEqual(info["artists"][0]["artist"], "Nirvana")

        # 2. Scan gera previa com album sugerido via Deezer/iTunes
        api_scan = _find_route_endpoint(self.app, "/api/maintenance/loose-tracks/scan", "POST")
        fake_api_meta = {
            "artist": "Nirvana",
            "album_artist": "Nirvana",
            "album": "Bleach",
            "title": "About a Girl",
            "year": "1989",
            "track": 3,
            "cover_url": "https://cdn.example/bleach.jpg",
            "source": "deezer",
        }
        with (
            mock.patch.object(maintenance, "_list_loose_tracks_for_artist_live", return_value=["Nirvana/faixa_solta.m4a"]),
            mock.patch.object(covers, "lookup_track_metadata", return_value=fake_api_meta),
        ):
            job_scan = api_scan(ws.LooseTracksScanRequest(artist="Nirvana", read_tags=False))
            for _ in range(50):
                snap = ws.job_manager.get_job(job_scan["job_id"])
                if snap["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(snap["status"], "done")
        self.assertEqual(snap["result"]["total"], 1)
        self.assertEqual(snap["result"]["items"][0]["suggested_album"], "Bleach")
        self.assertEqual(snap["result"]["items"][0]["year"], "1989")
        self.assertEqual(snap["result"]["items"][0]["track"], 3)

        # 3. Apply grava tags, move via rclone moveto, limpa caches e atualiza catalogo/favoritas
        old_rel = "Nirvana/faixa_solta.m4a"
        cached_loose = ac.make_audio_cache_path(old_rel, cache_dir=self.audio_cache_dir)
        cached_loose.parent.mkdir(parents=True, exist_ok=True)
        cached_loose.write_bytes(b"FAKE_LOOSE_AUDIO")
        ws.save_favorites_store([{"path": old_rel, "title": "About a Girl", "artist": "Nirvana", "album": ""}], self.favorites_file)

        seen_cmds = []

        def fake_stream(cmd, env=None, log_cb=None, captured_out=None):
            seen_cmds.append(list(cmd))
            return 0

        api_apply = _find_route_endpoint(self.app, "/api/maintenance/loose-tracks/apply", "POST")
        with (
            mock.patch.object(dl, "run_streaming_subprocess", side_effect=fake_stream),
            mock.patch.object(dl, "aplicar_metadados_fallback") as m_apply_meta,
            mock.patch.object(covers, "_download_image_bytes", return_value=(b"\xff\xd8\xff\xe0JPG", "image/jpeg")),
            mock.patch.object(maintenance.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="", stderr="")),
            mock.patch.object(ws, "sync_favorites_m3u8_to_drive"),
        ):
            job_apply = api_apply(
                ws.LooseTracksApplyRequest(
                    items=[
                        ws.LooseTrackApplyItem(
                            rel_path=old_rel,
                            artist="Nirvana",
                            title="About a Girl",
                            album="1989 - Bleach",
                            year="1989",
                            track=3,
                            cover_url="https://cdn.example/bleach.jpg",
                        )
                    ]
                )
            )
            for _ in range(50):
                snap_apply = ws.job_manager.get_job(job_apply["job_id"])
                if snap_apply["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(snap_apply["status"], "done")
        self.assertEqual(snap_apply["result"]["moved_count"], 1)
        self.assertEqual(m_apply_meta.call_count, 1)
        self.assertTrue(any(c[:2] == ["rclone", "moveto"] and c[3].endswith("Nirvana/1989 - Bleach/faixa_solta.m4a") for c in seen_cmds))
        self.assertFalse(cached_loose.exists())

        cat_after = load_catalog_cache(self.catalog_cache)
        self.assertIn("Nirvana/1989 - Bleach/faixa_solta.m4a", cat_after["tracks_by_artist"]["Nirvana"])
        self.assertNotIn(old_rel, cat_after["tracks_by_artist"]["Nirvana"])
        favs_after = ws.load_favorites_store(self.favorites_file)
        self.assertEqual([f["path"] for f in favs_after], ["Nirvana/1989 - Bleach/faixa_solta.m4a"])

    def test_last_playback_session_persistence_endpoints(self):
        api_get = _find_route_endpoint(self.app, "/api/session/last", "GET")
        api_save = _find_route_endpoint(self.app, "/api/session/last", "POST")
        api_clear = _find_route_endpoint(self.app, "/api/session/last", "DELETE")

        # Inicialmente vazio
        empty = api_get()
        self.assertFalse(empty["available"])
        self.assertIsNone(empty["session"])

        # Salvar sessao completa (faixa, minutagem exata, volume, shuffle, repeat, fila)
        saved_resp = api_save(
            ws.LastSessionRequest(
                path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                title="Smells Like Teen Spirit",
                artist="Nirvana",
                album="1991 - Nevermind",
                coverUrl="/api/cover?artist=Nirvana&album=1991+-+Nevermind",
                currentTime=142.75,
                duration=301.2,
                volume=0.62,
                shuffle=True,
                repeat="all",
                queue=[
                    {"path": "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", "title": "Smells Like Teen Spirit", "artist": "Nirvana", "album": "1991 - Nevermind"},
                    {"path": "Blink-182/1999 - Enema/01 - Dumpweed.m4a", "title": "Dumpweed", "artist": "Blink-182", "album": "1999 - Enema"},
                ],
                originalQueue=[
                    {"path": "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"},
                    {"path": "Blink-182/1999 - Enema/01 - Dumpweed.m4a"},
                ],
                queueIndex=0,
                queueLabel="Rock",
                updatedAt=1700000000000,
            )
        )
        self.assertTrue(saved_resp["ok"])
        self.assertTrue(self.last_session_file.is_file())

        # Recarregar do disco devolve exatamente onde parou
        loaded = api_get()
        self.assertTrue(loaded["available"])
        sess = loaded["session"]
        self.assertEqual(sess["path"], "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
        self.assertAlmostEqual(sess["currentTime"], 142.75, places=2)
        self.assertAlmostEqual(sess["duration"], 301.2, places=1)
        self.assertAlmostEqual(sess["volume"], 0.62, places=2)
        self.assertTrue(sess["shuffle"])
        self.assertEqual(sess["repeat"], "all")
        self.assertEqual(len(sess["queue"]), 2)
        self.assertEqual(sess["queueIndex"], 0)
        self.assertEqual(sess["queueLabel"], "Rock")

        # DELETE limpa o arquivo
        api_clear()
        self.assertFalse(self.last_session_file.is_file())
        self.assertFalse(api_get()["available"])

    def test_persistent_favorites_playlist_and_resilient_summary_cache(self):
        from core.catalog import RcloneError

        api_get_favs = _find_route_endpoint(self.app, "/api/favorites", "GET")
        api_toggle_fav = _find_route_endpoint(self.app, "/api/favorites/toggle", "POST")
        api_merge_fav = _find_route_endpoint(self.app, "/api/favorites/merge", "POST")
        api_replace_fav = _find_route_endpoint(self.app, "/api/favorites", "PUT")
        api_read_pl = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}", "GET")
        api_save_pl = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}/tracks", "PUT")
        api_add_track = _find_route_endpoint(self.app, "/api/playlists/remote/{filename:path}/add-track", "POST")
        api_summary = _find_route_endpoint(self.app, "/api/playlists/summary", "GET")

        sync_calls = []

        def fake_sync(tracks, remote=None, config=None, background=True):
            sync_calls.append(len(tracks))

        with (
            mock.patch.object(ws, "sync_favorites_m3u8_to_drive", side_effect=fake_sync),
            mock.patch.object(
                ws,
                "write_and_upload_playlist",
                return_value={
                    "filename": "Favoritas.m3u8",
                    "remote_path": "gdrive:Músicas/Playlists/Favoritas.m3u8",
                    "local_path": None,
                },
            ),
        ):
            # 1. Toggle adiciona em favoritas.json e dispara sync de Favoritas.m3u8
            t1 = api_toggle_fav(
                ws.FavoriteToggleRequest(
                    path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a",
                    title="Smells Like Teen Spirit",
                    artist="Nirvana",
                    album="1991 - Nevermind",
                )
            )
            self.assertTrue(t1["favorited"])
            self.assertEqual(t1["count"], 1)
            self.assertTrue(self.favorites_file.is_file())
            self.assertEqual(sync_calls[-1], 1)

            # 2. Merge de favoritas legadas evita duplicatas
            m1 = api_merge_fav(
                ws.FavoriteMergeRequest(
                    tracks=[
                        {"path": "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"},
                        {"path": "Blink-182/1999 - Enema/01 - Dumpweed.m4a"},
                    ]
                )
            )
            self.assertEqual(m1["count"], 2)

            # 3. Ler Favoritas.m3u8 retorna como playlist real estilo Spotify
            fav_pl = api_read_pl("Favoritas.m3u8", refresh=False)
            self.assertTrue(fav_pl.get("is_favorites"))
            self.assertEqual(fav_pl["display_name"], "Músicas Curtidas")
            self.assertEqual(len(fav_pl["tracks"]), 2)

            # 4. Adicionar faixa via add-track em Favoritas.m3u8 e deduplicar
            add1 = api_add_track("Favoritas.m3u8", ws.PlaylistAddTrackRequest(path="Charlie Brown Jr./1997 - Transpiracao/01 - Proibida.m4a"))
            self.assertTrue(add1["added"])
            self.assertEqual(add1["total_tracks"], 3)
            add_dup = api_add_track("Favoritas.m3u8", ws.PlaylistAddTrackRequest(path="Charlie Brown Jr./1997 - Transpiracao/01 - Proibida.m4a"))
            self.assertFalse(add_dup["added"])
            self.assertTrue(add_dup["already_exists"])

            # 5. Salvar tracks em Favoritas.m3u8 atualiza favoritas.json
            save_fav = api_save_pl(
                "Favoritas.m3u8",
                ws.PlaylistSaveTracksRequest(tracks=["Blink-182/1999 - Enema/01 - Dumpweed.m4a"]),
            )
            self.assertEqual(save_fav["total_tracks"], 1)
            self.assertEqual(api_get_favs()["count"], 1)

            # 6. PUT /api/favorites e toggle removendo
            rep = api_replace_fav(ws.FavoriteReplaceRequest(tracks=["Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"]))
            self.assertEqual(rep["count"], 1)
            t_off = api_toggle_fav(ws.FavoriteToggleRequest(path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"))
            self.assertFalse(t_off["favorited"])
            self.assertEqual(t_off["count"], 0)

        # 7. add-track em playlist .m3u8 normal do Drive
        existing_m3u = "#EXTM3U\n# ARTISTS: Nirvana\n../Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a\n"
        uploaded_pl = {}

        def fake_upload_pl(filename, content, remote, config, save_local=False):
            uploaded_pl["filename"] = filename
            uploaded_pl["content"] = content
            return {"filename": filename, "remote_path": f"{remote}/Playlists/{filename}", "local_path": None}

        with (
            mock.patch.object(ws, "read_remote_playlist", return_value=existing_m3u),
            mock.patch.object(ws, "write_and_upload_playlist", side_effect=fake_upload_pl),
        ):
            ws.invalidate_drive_read_caches()
            add_reg = api_add_track("Rock.m3u8", ws.PlaylistAddTrackRequest(path="Blink-182/1999 - Enema/01 - Dumpweed.m4a"))
            self.assertTrue(add_reg["added"])
            self.assertEqual(add_reg["total_tracks"], 2)
            self.assertIn("../Blink-182/1999 - Enema/01 - Dumpweed.m4a", uploaded_pl["content"])
            add_reg_dup = api_add_track("Rock.m3u8", ws.PlaylistAddTrackRequest(path="Blink-182/1999 - Enema/01 - Dumpweed.m4a"))
            self.assertTrue(add_reg_dup["already_exists"])

        # 8. Cache local em disco de /api/playlists/summary + fallback stale quando Drive falha
        ws.invalidate_drive_read_caches()
        with (
            mock.patch.object(ws, "list_remote_playlists", return_value=["Rock.m3u8"]),
            mock.patch.object(ws, "read_remote_playlist", return_value=existing_m3u),
        ):
            fresh = api_summary(refresh=True, cache_only=False)
            self.assertFalse(fresh["from_cache"])
            self.assertEqual(len(fresh["playlists"]), 1)
            self.assertTrue(self.playlists_summary_cache.is_file())

        # cache_only=True devolve imediatamente do disco sem tocar no rclone
        cached_only = api_summary(refresh=False, cache_only=True)
        self.assertTrue(cached_only["from_cache"])
        self.assertEqual(len(cached_only["playlists"]), 1)

        # Quando Drive da erro no refresh, retorna stale=True com cache salvo
        with mock.patch.object(ws, "list_remote_playlists", side_effect=RcloneError("Timeout no Drive")):
            stale_res = api_summary(refresh=True, cache_only=False)
            self.assertTrue(stale_res["from_cache"])
            self.assertTrue(stale_res["stale"])
            self.assertEqual(len(stale_res["playlists"]), 1)
            self.assertIn("Timeout", stale_res["error"])

    def test_random_albums_and_track_edit_delete_operations(self):
        import types
        from core import audio_cache as ac, track_ops
        from core.catalog import load_catalog_cache

        # 1. /api/catalog/albums/random exclui faixas soltas na raiz
        api_random_albums = _find_route_endpoint(self.app, "/api/catalog/albums/random", "GET")
        alb_res = api_random_albums(limit=10)
        album_names = {a["album"] for a in alb_res["albums"]}
        self.assertEqual(album_names, {"1999 - Enema", "1997 - Transpiracao", "1991 - Nevermind"})

        # 2. /api/catalog/track/metadata e /api/catalog/track/lookup
        api_meta = _find_route_endpoint(self.app, "/api/catalog/track/metadata", "GET")
        m_info = api_meta(path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
        self.assertEqual(m_info["artist"], "Nirvana")
        self.assertEqual(m_info["album"], "Nevermind")
        self.assertEqual(m_info["year"], "1991")
        self.assertEqual(m_info["title"], "Smells Like Teen Spirit")

        api_lookup = _find_route_endpoint(self.app, "/api/catalog/track/lookup", "GET")
        with mock.patch.object(
            ws,
            "lookup_track_metadata",
            return_value={"artist": "Nirvana", "album": "Nevermind", "title": "Smells Like Teen Spirit", "year": "1991"},
        ):
            lk = api_lookup(artist="Nirvana", title="Smells Like Teen Spirit")
            self.assertEqual(lk["album"], "Nevermind")

        # 3. Editar metadados + mover/renomear faixa atualiza catalogo_cache.json, favoritas.json e limpa cache_audio/
        old_rel = "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a"
        cached_audio = ac.make_audio_cache_path(old_rel, cache_dir=self.audio_cache_dir)
        cached_audio.parent.mkdir(parents=True, exist_ok=True)
        cached_audio.write_bytes(b"FAKE_AUDIO_BYTES")

        ws.save_favorites_store([{"path": old_rel, "title": "Smells Like Teen Spirit", "artist": "Nirvana", "album": "1991 - Nevermind"}], self.favorites_file)

        uploaded_targets = []

        def fake_stream(cmd, env=None, log_cb=None, captured_out=None):
            if cmd[:2] == ["rclone", "copyto"]:
                uploaded_targets.append((cmd[2], cmd[3]))
            return 0

        api_edit = _find_route_endpoint(self.app, "/api/catalog/track/edit", "POST")
        with (
            mock.patch.object(track_ops, "run_streaming_subprocess", side_effect=fake_stream),
            mock.patch.object(track_ops, "aplicar_metadados_fallback") as m_apply,
            mock.patch.object(track_ops.subprocess, "run", return_value=types.SimpleNamespace(returncode=0, stdout="", stderr="")),
            mock.patch.object(ws, "sync_favorites_m3u8_to_drive"),
        ):
            job_resp = api_edit(
                ws.TrackEditMetadataRequest(
                    rel_path=old_rel,
                    title="Smells Like Teen Spirit (Remastered)",
                    artist="Nirvana",
                    album="Nevermind",
                    year="1991",
                    new_filename="01 - Smells Like Teen Spirit (Remastered).m4a",
                    organize_folder=True,
                )
            )
            for _ in range(50):
                snap = ws.job_manager.get_job(job_resp["job_id"])
                if snap["status"] != "running":
                    break
                time.sleep(0.02)

        self.assertEqual(snap["status"], "done")
        new_rel = snap["result"]["new_path"]
        self.assertEqual(new_rel, "Nirvana/Nevermind/01 - Smells Like Teen Spirit (Remastered).m4a")
        self.assertTrue(snap["result"]["moved"])
        self.assertEqual(m_apply.call_count, 1)
        self.assertFalse(cached_audio.exists())
        self.assertTrue(any(dst.endswith(new_rel) for _, dst in uploaded_targets))

        # catalogo_cache.json e favoritas.json refletem o novo caminho
        cat_after_edit = load_catalog_cache(self.catalog_cache)
        self.assertIn(new_rel, cat_after_edit["tracks_by_artist"]["Nirvana"])
        self.assertNotIn(old_rel, cat_after_edit["tracks_by_artist"]["Nirvana"])
        favs_after_edit = ws.load_favorites_store(self.favorites_file)
        self.assertEqual([f["path"] for f in favs_after_edit], [new_rel])

        # 4. Apagar faixa do Drive remove de cache_audio/, catalogo_cache.json e favoritas.json
        cached_new = ac.make_audio_cache_path(new_rel, cache_dir=self.audio_cache_dir)
        cached_new.write_bytes(b"NEW_AUDIO")

        api_delete = _find_route_endpoint(self.app, "/api/catalog/track/delete", "POST")
        with (
            mock.patch.object(
                track_ops.subprocess,
                "run",
                return_value=types.SimpleNamespace(returncode=0, stdout="", stderr=""),
            ) as m_del_run,
            mock.patch.object(ws, "sync_favorites_m3u8_to_drive"),
        ):
            del_res = api_delete(ws.TrackDeleteRequest(rel_path=new_rel))

        self.assertTrue(del_res["ok"])
        self.assertEqual(del_res["deleted_path"], new_rel)
        self.assertIn("deletefile", m_del_run.call_args[0][0])
        self.assertFalse(cached_new.exists())
        cat_after_del = load_catalog_cache(self.catalog_cache)
        self.assertNotIn(new_rel, cat_after_del["tracks_by_artist"]["Nirvana"])
        self.assertEqual(ws.load_favorites_store(self.favorites_file), [])

    def test_audio_cache_fast_rclone_flags_and_multi_prefetch_frontend(self):
        import types
        from core import audio_cache as ac

        dest = self.tmp_path / "sample.m4a"
        with mock.patch.object(
            ac.subprocess,
            "run",
            return_value=types.SimpleNamespace(returncode=0, stdout="", stderr=""),
        ) as m_run:
            ac._download_remote_to_file("gdrive:Músicas", "Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", dest)

        cmd = m_run.call_args[0][0]
        self.assertEqual(cmd[:2], ["rclone", "copyto"])
        self.assertIn("--no-traverse", cmd)
        self.assertIn("--no-check-dest", cmd)
        self.assertIn("--ignore-times", cmd)
        self.assertEqual(cmd[-1], str(dest))

        app_js = (ws.WEB_DIR / "app.js").read_text(encoding="utf-8")
        css = (ws.WEB_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn("const PREFETCH_LOOKAHEAD = 3;", app_js)
        self.assertIn("requestTrackPrefetch(state.player.path);", app_js)
        self.assertIn("schedulePrefetchAfterPlaying", app_js)
        self.assertIn("normalizeSearchText", app_js)
        self.assertIn("searchTracksInMemory", app_js)
        self.assertIn("/api/catalog/tracks/index", app_js)
        self.assertIn("HOME_SEARCH_TRACK_LIMIT = 12", app_js)
        self.assertIn("HOME_SEARCH_ARTIST_LIMIT = 8", app_js)
        self.assertIn("loadStartedAt", app_js)
        self.assertIn("@keyframes mp-spin", css)
        self.assertIn(".btn-play-track.is-loading", css)

        # Endpoint /api/catalog/tracks/index devolve todas as faixas em formato compacto
        api_index = _find_route_endpoint(self.app, "/api/catalog/tracks/index", "GET")
        idx_res = api_index()
        self.assertEqual(idx_res["total"], 4)
        self.assertEqual(len(idx_res["items"]), 4)
        self.assertEqual(len(idx_res["items"][0]), 4)

    def test_desktop_fullscreen_bridge_and_overflow_lock(self):
        import desktop_app

        class _FakeWindow:
            def __init__(self):
                self.fs_calls = 0
                self.max_calls = 0

            def toggle_fullscreen(self):
                self.fs_calls += 1

            def maximize(self):
                self.max_calls += 1

        win = _FakeWindow()
        tracked = {"x": 0, "y": 0, "width": 1320, "height": 860, "maximized": True}
        flags = {"minimized": False, "fullscreen": False}
        api = desktop_app.DesktopWindowApi()
        api.bind(win, tracked, flags)

        self.assertTrue(api.set_fullscreen(True))
        self.assertTrue(flags["fullscreen"])
        self.assertEqual(win.fs_calls, 1)
        # Chamada idempotente nao alterna novamente
        self.assertTrue(api.set_fullscreen(True))
        self.assertEqual(win.fs_calls, 1)

        self.assertFalse(api.set_fullscreen(False))
        self.assertEqual(win.fs_calls, 2)
        for _ in range(30):
            if not flags["fullscreen"] and win.max_calls >= 1:
                break
            time.sleep(0.02)
        self.assertFalse(flags["fullscreen"])
        self.assertEqual(win.max_calls, 1)

        app_js = (ws.WEB_DIR / "app.js").read_text(encoding="utf-8")
        styles_css = (ws.WEB_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn("api.set_fullscreen", app_js)
        self.assertIn("html.fs-open", styles_css)

    def test_storage_dashboard_endpoints_settings_and_clear(self):
        from core import audio_cache as ac

        api_summary = _find_route_endpoint(self.app, "/api/storage/summary", "GET")
        api_settings = _find_route_endpoint(self.app, "/api/storage/settings", "POST")
        api_clear = _find_route_endpoint(self.app, "/api/storage/clear", "POST")
        api_del_audio = _find_route_endpoint(self.app, "/api/storage/audio-file/delete", "POST")

        self.audio_cache_dir.mkdir(parents=True, exist_ok=True)
        self.covers_cache_dir.mkdir(parents=True, exist_ok=True)
        self.lyrics_cache_dir.mkdir(parents=True, exist_ok=True)

        f1 = ac.make_audio_cache_path("Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a", cache_dir=self.audio_cache_dir)
        f2 = ac.make_audio_cache_path("Blink-182/1999 - Enema/01 - Dumpweed.m4a", cache_dir=self.audio_cache_dir)
        f1.write_bytes(b"A" * 2048)
        f2.write_bytes(b"B" * 4096)
        (self.covers_cache_dir / "cover1.jpg").write_bytes(b"C" * 512)
        (self.lyrics_cache_dir / "lyr1.json").write_text('{"found": true}', encoding="utf-8")

        summary = api_summary()
        self.assertEqual(summary["categories"]["audio"]["count"], 2)
        self.assertEqual(summary["categories"]["audio"]["bytes"], 6144)
        self.assertEqual(summary["categories"]["covers"]["count"], 1)
        self.assertEqual(summary["categories"]["lyrics"]["count"], 1)
        # Mapeia de volta para nome real da faixa no catalogo
        titles = {it["title"] for it in summary["audio_items"]}
        self.assertIn("01 - Smells Like Teen Spirit", titles)

        # Atualiza limite de cache e persiste em ui_state.json
        upd = api_settings(ws.StorageSettingsRequest(audio_cache_max_mb=8192))
        self.assertEqual(upd["audio_cache_max_mb"], 8192)
        self.assertEqual(api_summary()["audio_cache_max_mb"], 8192)

        # Remove arquivo especifico (e bloqueia path traversal)
        del_res = api_del_audio(ws.StorageDeleteAudioFileRequest(filename=f1.name))
        self.assertEqual(del_res["freed_bytes"], 2048)
        self.assertEqual(del_res["summary"]["categories"]["audio"]["count"], 1)

        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx_trav:
            api_del_audio(ws.StorageDeleteAudioFileRequest(filename="../ui_state.json"))
        self.assertEqual(ctx_trav.exception.status_code, 404)

        # Limpeza geral apaga caches mantendo ui_state.json / limite
        clr = api_clear(ws.StorageClearRequest(target="all_caches"))
        self.assertGreaterEqual(clr["removed_count"], 3)
        self.assertEqual(clr["summary"]["categories"]["audio"]["count"], 0)
        self.assertEqual(clr["summary"]["categories"]["covers"]["count"], 0)
        self.assertEqual(clr["summary"]["categories"]["lyrics"]["count"], 0)
        self.assertEqual(clr["summary"]["audio_cache_max_mb"], 8192)

        # Frontend contem a nova aba Armazenamento
        html = (ws.WEB_DIR / "index.html").read_text(encoding="utf-8")
        app_js = (ws.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn('data-tab="storage"', html)
        self.assertIn('id="tab-storage"', html)
        self.assertIn('id="storage-limit-slider"', html)
        self.assertIn('id="storage-segmented-bar"', html)
        self.assertIn("loadStorageSummary", app_js)

        # Novas melhorias: Criacao Inteligente externa, Tocar/Aleatorio no Artista e Mini Player 3 colunas
        styles_css = (ws.WEB_DIR / "styles.css").read_text(encoding="utf-8")
        self.assertIn('id="smart-pl-external-wrap"', html)
        self.assertIn('class="mp-progress-row"', html)
        self.assertIn("grid-template-columns: 1fr minmax(320px, 560px) 1fr;", styles_css)
        self.assertIn("data-artist-play-all", app_js)
        self.assertIn("data-artist-shuffle-all", app_js)
        self.assertIn("/api/playlists/smart-download-track", app_js)

    def test_stream_head_duration_parser_and_endpoint(self):
        import struct

        # 1. MP4 mvhd version 0: timescale=1000, duration=195500 -> 195.5s
        mvhd_v0 = b"\x00\x00\x00\x20mvhd" + b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", 1000, 195500) + b"\x00" * 16
        self.assertAlmostEqual(ws._estimate_duration_from_head_bytes(mvhd_v0, ".m4a"), 195.5, places=2)

        # 2. FLAC STREAMINFO: sample_rate=44100, total_samples=44100*210 -> 210.0s
        packed = (44100 << 44) | (1 << 41) | (15 << 36) | (44100 * 210)
        flac_hdr = b"fLaC" + bytes([0x80, 0x00, 0x00, 34]) + b"\x00" * 10 + packed.to_bytes(8, "big") + b"\x00" * 16
        self.assertAlmostEqual(ws._estimate_duration_from_head_bytes(flac_hdr, ".flac"), 210.0, places=2)

        # 3. Endpoint /api/stream/duration retorna duracao em cache de memoria
        rel = "Blink-182/1999 - Enema/01 - Dumpweed.m4a"
        with ws._STREAM_DURATION_LOCK:
            ws._STREAM_DURATION_CACHE[rel.casefold()] = 144.25
        api_dur = _find_route_endpoint(self.app, "/api/stream/duration", "GET")
        res = api_dur(path=rel)
        self.assertAlmostEqual(res["duration"], 144.25, places=2)

    def test_sidebar_collapse_persistence_and_ui_assets(self):
        api_ui_get = _find_route_endpoint(self.app, "/api/ui-state", "GET")
        api_ui_post = _find_route_endpoint(self.app, "/api/ui-state", "POST")

        post_res = api_ui_post(ws.UiStateUpdateRequest(sidebar_collapsed=True))
        self.assertTrue(post_res["state"]["sidebar_collapsed"])
        get_res = api_ui_get()
        self.assertTrue(get_res["state"]["sidebar_collapsed"])

        html = (ws.WEB_DIR / "index.html").read_text(encoding="utf-8")
        css = (ws.WEB_DIR / "styles.css").read_text(encoding="utf-8")
        js = (ws.WEB_DIR / "app.js").read_text(encoding="utf-8")

        self.assertIn('id="btn-sidebar-toggle"', html)
        self.assertIn('id="album-context-menu"', html)
        self.assertIn('id="edit-album-modal"', html)
        self.assertIn(".sidebar.collapsed", css)
        self.assertIn("--seek-pct", css)
        self.assertNotIn("backdrop-filter", css)
        self.assertNotIn("filter: blur(", css)
        self.assertIn("applySidebarCollapsed", js)
        self.assertIn("openAlbumContextMenu", js)
        self.assertIn("openEditAlbumModal", js)
        self.assertIn("/api/catalog/album/edit", js)
        self.assertIn("/api/stream/duration?path=", js)

    def test_edit_album_on_drive_name_cover_and_raw_files(self):
        import base64
        import shutil
        from mutagen.id3 import ID3, TALB, TIT2, TPE1

        # Cria um MP3 minimo valido com ID3 no catalogo de teste
        src_mp3 = self.tmp_path / "source_track.mp3"
        # Header MPEG frame valido + ID3v2
        src_mp3.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 417)
        tags = ID3()
        tags.add(TIT2(encoding=3, text=["Smells Like Teen Spirit"]))
        tags.add(TPE1(encoding=3, text=["Nirvana"]))
        tags.add(TALB(encoding=3, text=["Old Album"]))
        tags.save(src_mp3, v2_version=3)

        old_rel = "Nirvana/Old Album/01 - Smells Like Teen Spirit.mp3"
        cache = ws.load_catalog_cache(self.catalog_cache)
        cache["artists"] = sorted(set(cache["artists"] + ["Nirvana"]))
        cache["tracks_by_artist"]["Nirvana"] = [old_rel]
        cache["counts"]["Nirvana"] = 1
        ws.save_catalog_cache(cache, self.catalog_cache)

        # Tambem adiciona nas favoritas para verificar atualizacao do caminho
        ws.save_favorites_store([{"path": old_rel, "title": "Smells Like Teen Spirit", "artist": "Nirvana", "album": "Old Album"}], self.favorites_file)

        uploaded_bytes = {}
        deleted_remotes = []
        rmdirs_remotes = []

        def _fake_stream_subproc(cmd, env=None, log_cb=None, captured_out=None):
            # cmd: ["rclone", "copyto", src, dst]
            src_arg, dst_arg = cmd[2], cmd[3]
            if src_arg.startswith("gdrive:"):
                shutil.copy2(src_mp3, Path(dst_arg))
            else:
                uploaded_bytes[dst_arg] = Path(src_arg).read_bytes()
            return 0

        def _fake_run(cmd, **kwargs):
            if cmd[1] == "deletefile":
                deleted_remotes.append(cmd[2])
            elif cmd[1] == "rmdirs":
                rmdirs_remotes.append(cmd[2])
            return mock.Mock(returncode=0, stdout="", stderr="")

        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 32
        data_url = "data:image/png;base64," + base64.b64encode(fake_png).decode("ascii")

        import core.track_ops as track_ops_mod

        api_edit_album = _find_route_endpoint(self.app, "/api/catalog/album/edit", "POST")
        api_job = _find_route_endpoint(self.app, "/api/jobs/{job_id}", "GET")

        with (
            mock.patch.object(track_ops_mod, "run_streaming_subprocess", side_effect=_fake_stream_subproc),
            mock.patch.object(track_ops_mod.subprocess, "run", side_effect=_fake_run),
            mock.patch.object(ws, "sync_favorites_m3u8_to_drive"),
        ):
            resp = api_edit_album(
                ws.EditAlbumRequest(
                    artist="Nirvana",
                    old_album="Old Album",
                    new_album="Nevermind",
                    year="1991",
                    rename_folder=True,
                    cover_data_url=data_url,
                )
            )
            job_id = resp["job_id"]
            job = None
            for _ in range(100):
                job = api_job(job_id=job_id, after=0)
                if job["status"] in ("done", "error"):
                    break
                time.sleep(0.03)

        self.assertEqual(job["status"], "done", msg=str(job))
        res = job["result"]
        self.assertEqual(res["updated_count"], 1)
        self.assertEqual(res["new_folder"], "Nevermind")
        self.assertTrue(res["cover_updated"])

        new_remote = "gdrive:Músicas/Nirvana/Nevermind/01 - Smells Like Teen Spirit.mp3"
        self.assertIn(new_remote, uploaded_bytes)
        self.assertIn("gdrive:Músicas/Nirvana/Old Album/01 - Smells Like Teen Spirit.mp3", deleted_remotes)
        self.assertIn("gdrive:Músicas/Nirvana/Old Album", rmdirs_remotes)

        # Verifica tags e capa realmente gravadas no arquivo bruto enviado ao Drive
        verify_mp3 = self.tmp_path / "verified_out.mp3"
        verify_mp3.write_bytes(uploaded_bytes[new_remote])
        out_id3 = ID3(verify_mp3)
        self.assertEqual(str(out_id3["TALB"]), "Nevermind")
        apics = out_id3.getall("APIC")
        self.assertEqual(len(apics), 1)
        self.assertEqual(apics[0].mime, "image/png")
        self.assertEqual(bytes(apics[0].data), fake_png)

        # Catalogo, cache de capas, ano e favoritas atualizados
        updated_cat = ws.load_catalog_cache(self.catalog_cache)
        self.assertEqual(
            updated_cat["tracks_by_artist"]["Nirvana"],
            ["Nirvana/Nevermind/01 - Smells Like Teen Spirit.mp3"],
        )
        favs = ws.load_favorites_store(self.favorites_file)
        self.assertEqual(favs[0]["path"], "Nirvana/Nevermind/01 - Smells Like Teen Spirit.mp3")
        self.assertEqual(
            ws.get_cached_album_year("Nirvana", "Nevermind", cache_path=self.album_years_cache_file),
            "1991",
        )

    def test_track_cover_search_and_custom_cover_embed(self):
        import base64
        import shutil
        from mutagen.id3 import ID3, TIT2, TPE1

        # 1. Endpoint /api/catalog/track/cover-search retorna candidatos deduplicados de Deezer + iTunes
        import core.covers as cov_mod

        def _fake_json(url, timeout=8.0):
            if "api.deezer.com/search/album" in url:
                return {
                    "data": [
                        {
                            "title": "Californication",
                            "artist": {"name": "Red Hot Chili Peppers"},
                            "cover_xl": "https://cdn-images.dzcdn.net/images/cover/abc123/1000x1000.jpg",
                        }
                    ]
                }
            if "api.deezer.com/search/track" in url:
                return {"data": []}
            if "itunes.apple.com/search" in url:
                return {
                    "results": [
                        {
                            "trackName": "Scar Tissue",
                            "artistName": "Red Hot Chili Peppers",
                            "collectionName": "Californication",
                            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/100x100bb.jpg",
                        }
                    ]
                }
            return None

        api_cov_search = _find_route_endpoint(self.app, "/api/catalog/track/cover-search", "GET")
        with mock.patch.object(cov_mod, "_http_get_json", side_effect=_fake_json):
            res_search = api_cov_search(artist="Red Hot Chili Peppers", title="Scar Tissue", album="Californication", limit=6)
        self.assertEqual(res_search["count"], 2)
        self.assertEqual(res_search["items"][0]["source"], "Deezer")
        self.assertIn("600x600bb", res_search["items"][1]["cover_url"])

        # 2. Endpoint /api/catalog/track/edit grava capa personalizada (cover_data_url) na faixa bruta
        src_mp3 = self.tmp_path / "scar.mp3"
        src_mp3.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 417)
        tags = ID3()
        tags.add(TIT2(encoding=3, text=["Scar Tissue"]))
        tags.add(TPE1(encoding=3, text=["Red Hot Chili Peppers"]))
        tags.save(src_mp3, v2_version=3)

        uploaded = {}

        def _fake_stream_subproc(cmd, env=None, log_cb=None, captured_out=None):
            src_arg, dst_arg = cmd[2], cmd[3]
            if src_arg.startswith("gdrive:"):
                shutil.copy2(src_mp3, Path(dst_arg))
            else:
                uploaded[dst_arg] = Path(src_arg).read_bytes()
            return 0

        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 32
        data_url = "data:image/png;base64," + base64.b64encode(fake_png).decode("ascii")

        import core.track_ops as track_ops_mod

        api_edit_track = _find_route_endpoint(self.app, "/api/catalog/track/edit", "POST")
        api_job = _find_route_endpoint(self.app, "/api/jobs/{job_id}", "GET")
        with (
            mock.patch.object(track_ops_mod, "run_streaming_subprocess", side_effect=_fake_stream_subproc),
            mock.patch.object(ws, "sync_favorites_m3u8_to_drive"),
        ):
            job_resp = api_edit_track(
                ws.TrackEditMetadataRequest(
                    rel_path="Red Hot Chili Peppers/Californication/03 - Scar Tissue.mp3",
                    title="Scar Tissue",
                    artist="Red Hot Chili Peppers",
                    album="Californication",
                    cover_data_url=data_url,
                )
            )
            job = None
            for _ in range(100):
                job = api_job(job_id=job_resp["job_id"], after=0)
                if job["status"] in ("done", "error"):
                    break
                time.sleep(0.03)

        self.assertEqual(job["status"], "done", msg=str(job))
        self.assertTrue(job["result"]["cover_updated"])
        remote_key = "gdrive:Músicas/Red Hot Chili Peppers/Californication/03 - Scar Tissue.mp3"
        self.assertIn(remote_key, uploaded)
        out_file = self.tmp_path / "scar_out.mp3"
        out_file.write_bytes(uploaded[remote_key])
        out_id3 = ID3(out_file)
        apics = out_id3.getall("APIC")
        self.assertEqual(len(apics), 1)
        self.assertEqual(bytes(apics[0].data), fake_png)

        # Verifica elementos de UI no modal de faixa
        html = (ws.WEB_DIR / "index.html").read_text(encoding="utf-8")
        js = (ws.WEB_DIR / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="btn-edit-meta-search-cover"', html)
        self.assertIn('id="edit-meta-cover-results"', html)
        self.assertIn("/api/catalog/track/cover-search?", js)


if __name__ == "__main__":
    unittest.main()
