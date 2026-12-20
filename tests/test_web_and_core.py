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
        self.assertIn("cache_capas/", gitignore)
        self.assertIn("cache_audio/", gitignore)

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

        # Parsing do __NEXT_DATA__ da pagina embed de playlist
        embed_playlist_html = (
            '<html><script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"state":{"data":{"entity":{'
            '"name":"Punk Classics",'
            '"trackList":['
            '{"title":"Dammit","subtitle":"blink-182"},'
            '{"title":"Basket Case","subtitle":"Green Day,\u00a0Billie Joe"}'
            ']}}}}}}</script></html>'
        )
        parsed_pl = dl.parse_spotify_embed_html(embed_playlist_html, "playlist")
        self.assertIsNotNone(parsed_pl)
        self.assertEqual(parsed_pl["name"], "Punk Classics")
        self.assertEqual(len(parsed_pl["tracks"]), 2)
        self.assertEqual(parsed_pl["tracks"][0]["artist"], "blink-182")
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

        # 1. Primeiro GET baixa atomicamente para cache_audio/ e serve com Accept-Ranges e Content-Length
        payload_100 = bytes(range(100))
        dl_calls = []

        def fake_download_to_file(remote, clean_rel, dest_path):
            dl_calls.append((remote, clean_rel))
            dest_path.write_bytes(payload_100)

        with (
            mock.patch.object(ws, "AUDIO_CACHE_DIR", cache_dir),
            mock.patch.object(ac, "_download_remote_to_file", side_effect=fake_download_to_file),
        ):
            resp1 = api_stream(fake_req, path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
            self.assertIsInstance(resp1, StreamingResponse)
            self.assertEqual(resp1.status_code, 200)
            self.assertEqual(resp1.media_type, "audio/mp4")
            self.assertEqual(resp1.headers["accept-ranges"], "bytes")
            self.assertEqual(resp1.headers["content-length"], "100")
            self.assertEqual(len(dl_calls), 1)

            # 2. Segundo GET com Range: bytes=0- serve direto do disco (206) sem chamar rclone de novo
            range0_req = types.SimpleNamespace(method="GET", headers={"range": "bytes=0-"}, client=types.SimpleNamespace(host="127.0.0.1"))
            resp_r0 = api_stream(range0_req, path="Nirvana/1991 - Nevermind/01 - Smells Like Teen Spirit.m4a")
            self.assertEqual(resp_r0.status_code, 206)
            self.assertEqual(resp_r0.headers["content-range"], "bytes 0-99/100")
            self.assertEqual(resp_r0.headers["content-length"], "100")
            self.assertEqual(len(dl_calls), 1)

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

        with (
            mock.patch.object(ws, "AUDIO_CACHE_DIR", cache_dir),
            mock.patch.object(
                ac,
                "_download_remote_to_file",
                side_effect=RcloneError("Caminho remoto nao encontrado no Drive.", detail="object not found"),
            ),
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
        self.assertIn('<button class="nav-item active" data-tab="home">', html)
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


if __name__ == "__main__":
    unittest.main()
