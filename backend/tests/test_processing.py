import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from moto import mock_aws
from starlette.middleware.sessions import SessionMiddleware

from app import main
from app.storage import object_client

ROOT = Path(tempfile.mkdtemp(prefix="cpm-test-"))
main.MEDIA_DIR = ROOT / "media"
main.SOURCE_DIR = main.MEDIA_DIR / "sources"
main.CLIP_DIR = main.MEDIA_DIR / "clips"
main.SOURCE_DIR.mkdir(parents=True)
main.CLIP_DIR.mkdir()
main.media = main.Media(main.MEDIA_DIR)
main.media.bucket = None
main.DB_PATH = ROOT / "test.sqlite3"
main.processing.lock_path = ROOT / "worker.lock"
TEST_DATABASE_URL = os.getenv("CPM_TEST_DATABASE_URL")
main.DATABASE_URL = None
if TEST_DATABASE_URL:
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    schema = f"test_cpm_{uuid.uuid4().hex}"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as con:
        con.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    main.DATABASE_URL = make_conninfo(TEST_DATABASE_URL, options=f"-csearch_path={schema}")
main.processing.db_url = main.DATABASE_URL

main.SESSION_SECRET = "local-regression-test"
OWNER = "ana@example.com"
OTHER = "bia@example.com"
VIDEO_ID = "abcdefghijk"
CAPTIONS = [
    {"start": 1.1, "end": 5.0, "text": "Abertura"},
    {"start": 5.1, "end": 12.4, "text": "Um argumento com contexto"},
    {"start": 12.5, "end": 17.9, "text": "A conclusão"},
    {"start": 18.1, "end": 24.5, "text": "Mudança de assunto"},
]
CANDIDATES = [
    {"start": 1.5, "end": 12.0, "score": 97, "title": "Um momento", "reason": "Contexto", "caption": "Conclusão"},
    {"start": 4.9, "end": 17.9, "score": 85, "title": "Sobreposto", "reason": "", "caption": ""},
    {"start": 1.1, "end": 60, "score": 80, "title": "Fora", "reason": "", "caption": ""},
]


def fixture(name, size):
    path = ROOT / name
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100", "-t", "25", "-c:v", "libx264",
        "-preset", "ultrafast", "-threads", "1", "-c:a", "aac", str(path),
    ], check=True, timeout=30)
    return path


def cookie(owner, **extras):
    secret = next(m.kwargs["secret_key"] for m in main.app.user_middleware if m.cls is SessionMiddleware)
    payload = {"user": {"email": owner, "name": "Tester", "sub": owner}, **extras}
    session = TimestampSigner(secret).sign(base64.b64encode(json.dumps(payload).encode())).decode()
    return {"Cookie": f"session={session}"}


def probe(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format",
                                   "-of", "json", str(path)], timeout=15)
    return json.loads(out)


def provider_response(payload, status=200, content=b""):
    return SimpleNamespace(ok=status < 400, status_code=status, json=lambda: payload, content=content, text="", raise_for_status=lambda: None)


class ProcessingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.landscape = fixture("landscape.mp4", "320x180")
        cls.vertical = fixture("vertical.mov", "120x240")

    def setUp(self):
        # The optional PostgreSQL target must be an isolated test database.
        main._init_db()
        with main._db() as con:
            for table in ("processing", "clips", "sources", "analyses", "channels", "subscriptions", "users"):
                con.execute(f"DELETE FROM {table}")
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.headers = cookie(OWNER)

    def upload(self, path=None, headers=None, video_id=None):
        path = path or self.landscape
        route = f"/api/editor/source/{video_id}/upload" if video_id else "/api/sources/upload"
        with path.open("rb") as handle:
            response = self.client.post(route, headers=headers or self.headers, files={
                "file": (path.name, handle, "video/quicktime" if path.suffix == ".mov" else "video/mp4"),
            })
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def start(self, path, data, headers=None, method="POST"):
        response = self.client.request(method, path, json=data, headers=headers or self.headers)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()["task_id"]

    def status(self, task):
        response = self.client.get(f"/api/processing/{task}", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def wait(self, task):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            status = self.status(task)
            if status["status"] in {"done", "failed"}:
                return status
            time.sleep(0.08)
        self.fail(f"Tempo limite: {status}")

    def test_google_login_and_youtube_oauth_scope(self):
        profile = {"email": OWNER, "name": "Ana Teste", "sub": "oauth-google"}
        self.assertEqual(self.client.get("/api/me").status_code, 401)
        with patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "fixture", "GOOGLE_CLIENT_SECRET": "fake"}):
            login = self.client.get("/auth/google", follow_redirects=False)
            self.assertEqual(login.status_code, 307)
            query = parse_qs(urlsplit(login.headers["location"]).query)
            self.assertEqual(query["scope"], ["openid email profile"])
            with patch.object(main.requests, "post", return_value=provider_response({
                "access_token": "login-token"
            })), patch.object(main.requests, "get", return_value=provider_response(profile)):
                callback = self.client.get("/auth/youtube/callback", params={
                    "code": "fixture", "state": query["state"][0],
                }, follow_redirects=False)
                self.assertEqual(callback.status_code, 307, callback.text)
            self.assertEqual(self.client.get("/api/me").json()["email"], OWNER)
            youtube = self.client.get("/auth/youtube", follow_redirects=False)
            scope = parse_qs(urlsplit(youtube.headers["location"]).query)["scope"][0]
            self.assertIn(main.YOUTUBE_CAPTIONS_SCOPE, scope)
            self.assertIn("https://www.googleapis.com/auth/youtube.upload", scope)

    def test_manual_formats_audio_zoom_and_covers(self):
        source = self.upload(self.vertical)
        expected = {"short": (720, 1280), "horizontal": (1280, 720), "square": (720, 720), "portrait": (720, 900)}
        for fmt, dimensions in expected.items():
            with self.subTest(fmt=fmt):
                task = self.start("/api/jobs/guided", {
                    "video_id": source["video_id"], "start_seconds": 1, "end_seconds": 3,
                    "crop_x": 0.2, "crop_zoom": 1.35, "format": fmt, "cover_type": "frame",
                    "layout_mode": "gameplay_creator" if fmt == "short" else "auto",
                })
                result = self.wait(task)
                self.assertEqual(result["status"], "done", result)
                self.assertEqual(result["progress"], 100)
                job = result["result"]["created"][0]
                output = probe(main.CLIP_DIR / f"clip-{job['id']}.mp4")
                video, audio = output["streams"]
                self.assertEqual((video["width"], video["height"]), dimensions)
                self.assertEqual(audio["codec_type"], "audio")
                self.assertFalse(job["subtitles_burned"])
                self.assertAlmostEqual(float(output["format"]["duration"]), 2.0, places=1)
                self.assertEqual(self.client.get(job["cover_url"], headers=self.headers).status_code, 200)

    def test_manual_requested_captions_and_approval_persistence(self):
        source = self.upload()
        with patch.object(main, "_openai_transcribe_interval", return_value=[
            {"start": 0.2, "end": 1.8, "text": "Legenda sincronizada"},
        ]) as transcribe:
            task = self.start("/api/editor/transcribe", {"video_id": source["video_id"], "start_seconds": 2, "end_seconds": 5})
            result = self.wait(task)
            self.assertEqual(result["status"], "done", result)
            segments = result["result"]["segments"]
            transcribe.assert_called_once()
            task = self.start("/api/jobs/guided", {"video_id": source["video_id"],
                "start_seconds": 2, "end_seconds": 5, "auto_subtitles": segments, "overlay_text": "Título"})
            result = self.wait(task)
            self.assertEqual(result["status"], "done", result)
            job = result["result"]["created"][0]
            self.assertEqual(job["subtitles"][0]["start"], 2.2)
            self.assertTrue(job["subtitles_burned"])
            self.assertIsNone(job.get("cover_url"))
            self.assertEqual(transcribe.call_count, 1)
        task = self.start(f"/api/jobs/{job['id']}/edit", {"crop_x": 0.7, "crop_zoom": 1.5, "subtitle_lines": ["Revisada"]}, method="PATCH")
        updated = self.wait(task)["result"]["updated"]
        self.assertEqual(updated["crop_zoom"], 1.5)
        self.assertEqual(self.client.get(updated["preview_url"], headers=self.headers).status_code, 200)
        url = f"/api/jobs/{job['id']}/approve"
        self.assertEqual(self.client.post(url, headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/api/publications", headers=self.headers).json()["ready"][0]["id"], job["id"])
        self.assertEqual(self.client.get(f"/api/jobs/{job['id']}/download", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(updated["preview_url"], headers=cookie(OTHER)).status_code, 404)
        expires = int(time.time()) + 60
        signature = main._publication_signature(job["id"], updated["clip_file"], expires)
        path = f"/api/publications/media/{job['id']}/{updated['clip_file']}?expires={expires}&signature="
        self.assertEqual(self.client.head(path+signature).status_code, 200)
        self.assertEqual(self.client.head(path+"invalid").status_code, 404)

    def test_queue_sequential_progress_and_idempotency(self):
        source = self.upload()
        entered, release = threading.Event(), threading.Event()
        original = main._make_clip

        def gated(*args, **kwargs):
            entered.set()
            if not release.wait(10):
                raise RuntimeError("Teste bloqueado")
            return original(*args, **kwargs)

        payload = {"video_id": source["video_id"], "start_seconds": 0, "end_seconds": 1}
        with patch.object(main, "_make_clip", side_effect=gated):
            try:
                one = self.start("/api/jobs/guided", payload, {**self.headers, "Idempotency-Key": "one"})
                self.assertTrue(entered.wait(10))
                two = self.start("/api/jobs/guided", payload)
                self.assertEqual(self.start("/api/jobs/guided", payload, {**self.headers, "Idempotency-Key": "one"}), one)
                self.assertEqual(self.status(one)["progress"], 45)
                self.assertEqual(self.status(two)["status"], "queued")
                self.assertEqual(self.client.get(f"/api/processing/{one}", headers=cookie(OTHER)).status_code, 404)
            finally:
                release.set()
            for task in (one, two):
                self.assertEqual(self.wait(task)["status"], "done")

    def test_automatic_timestamps_and_ai_cover(self):
        source = self.upload()
        cover = ROOT / "cover.jpg"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(self.landscape), "-frames:v", "1",
                        "-threads", "1", str(cover)], check=True, timeout=15)
        image = provider_response({"data": [{"b64_json": base64.b64encode(cover.read_bytes()).decode()}]})
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(
            main, "_text_candidates", return_value=CANDIDATES
        ), patch.object(main, "_openai_transcribe_interval", return_value=CAPTIONS), patch.object(
            main.requests, "post", return_value=image
        ) as post:
            task = self.start("/api/jobs", {"video_id": source["video_id"], "quantity": 3, "min_seconds": 10,
                                            "max_seconds": 20, "cover_type": "ai"})
            result = self.wait(task)
        self.assertEqual(result["status"], "done", result)
        jobs = result["result"]["created"]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job["start_seconds"], job["end_seconds"]), (1.1, 12.4))
        self.assertEqual(job["subtitles"], [])
        self.assertEqual(post.call_args.args[0], "https://api.openai.com/v1/images/generations")
        self.assertEqual(self.client.get(job["cover_url"], headers=self.headers).status_code, 200)

    def test_visual_fallback_real_frames_and_render(self):
        source = self.upload()
        output = {"output_text": json.dumps({"highlights": [
            {"id": 999, "score": 100, "title": "Inválido"},
            {"id": "1", "score": 85, "title": "Momento visual", "reason": "Mudança visual"},
            {"id": 1, "score": 80, "title": "Duplicado"}]})}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(
            main, "_openai_transcribe_interval", return_value=[]
        ), patch.object(main, "_openai_post", return_value=output) as post:
            task = self.start("/api/jobs", {"video_id": source["video_id"], "quantity": 1,
                "min_seconds": 15, "max_seconds": 20, "cover_type": "none"})
            result = self.wait(task)
        self.assertEqual(result["status"], "done", result)
        job = result["result"]["created"][0]
        self.assertEqual(job["analysis_method"], "visual_samples")
        self.assertEqual(job["title"], "Momento visual")
        self.assertTrue(15 <= job["end_seconds"]-job["start_seconds"] <= 20)
        fmt = post.call_args.args[0]["text"]["format"]
        self.assertTrue(fmt["strict"])
        self.assertIn(1, fmt["schema"]["properties"]["highlights"]["items"]["properties"]["id"]["enum"])
        images = [part for part in post.call_args.args[0]["input"][0]["content"] if part["type"] == "input_image"]
        self.assertTrue(1 <= len(images) <= 18)
        self.assertTrue(base64.b64decode(images[0]["image_url"].split(",")[1]).startswith(b"\xff\xd8"))
        self.assertEqual(self.client.get(job["preview_url"], headers=self.headers).status_code, 200)

    def test_visual_window_bounds_and_gameplay_mode(self):
        body = main.JobCreate(quantity=3, min_seconds=15, max_seconds=55, focus="Gameplay: jogadas")
        windows = main._visual_windows(body, 3600)
        self.assertEqual(len(windows), 12)
        self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(windows, windows[1:])))
        self.assertTrue(all(0 <= w["start"] < w["end"] <= 3600 and 15 <= w["end"]-w["start"] <= 55 for w in windows))
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(
            main, "_visual_highlights", return_value=[{"start": 0, "end": 15}]
        ) as visual, patch.object(main, "_text_candidates") as text:
            self.assertEqual(main._editorial_highlights(body, CAPTIONS, 25, self.landscape), [{"start": 0, "end": 15}])
            visual.assert_called_once()
            text.assert_not_called()

    def test_gameplay_reaction_candidates_and_live_budget(self):
        body = main.JobCreate(quantity=3, min_seconds=25, max_seconds=55, focus="Gameplay", keywords=["chefão"])
        duration = 2 * 3600 + 54 * 60
        cues = [{"start": 1540, "end": 1545, "text": "Nossa! Matei o chefão!"},
                {"start": duration-75, "end": duration-70, "text": "Wow! We won!"}]
        windows = main._visual_windows(body, duration, subtitles=cues)
        self.assertEqual(len(windows), 12)
        self.assertTrue(all(25 <= w["end"]-w["start"] <= 55 for w in windows))
        self.assertTrue(all(a["end"] <= b["start"] for a,b in zip(windows, windows[1:])))
        for cue in cues:
            self.assertTrue(any(w["start"] <= cue["start"] and w["end"] >= cue["end"] for w in windows))
        self.assertTrue(all(0 <= w["start"] < w["end"] <= duration for w in windows))
        bounded = main._visual_windows(body, 25, subtitles=[])
        self.assertEqual(bounded, [{"id": 1, "start": 0.0, "end": 25}])

    def test_gameplay_layout_webcam_and_retry_transcript(self):
        source = self.upload()
        box = {"present": True, "x": .70, "y": .05, "w": .25, "h": .35}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(
            main, "_openai_transcribe_interval", return_value=CAPTIONS
        ) as transcribe, patch.object(main, "_openai_post", return_value={
            "output_text": json.dumps({"highlights": [{"id": 1, "score": 90, "title":"Jogada",
                "reason": "Momento", "caption":"Reação", "creator_box": box}]})}) as post:
            payload = {"video_id":source["video_id"], "focus":"Gameplay", "quantity":1,
                       "min_seconds":15, "max_seconds":20, "cover_type":"none", "create_subtitles":True}
            first = self.wait(self.start("/api/jobs", payload))
            self.assertEqual(first["status"],"done",first)
            job = first["result"]["created"][0]
            self.assertEqual(job["layout_mode"],"fit_creator")
            self.assertEqual(job["creator_box"], {k:box[k] for k in ("x","y","w","h")})
            self.assertTrue(job["subtitles_burned"])
            streams = probe(main.CLIP_DIR / f"clip-{job['id']}.mp4")["streams"]
            self.assertEqual((streams[0]["width"], streams[0]["height"]), (720,1280))
            self.assertEqual(streams[1]["codec_type"], "audio")
            task = self.start("/api/jobs", {**payload,"short_layout":"fit"})
            second = self.wait(task)
            self.assertEqual(second["status"],"done",second)
            self.assertEqual(second["result"]["created"][0]["layout_mode"],"fit")
            self.assertEqual(transcribe.call_count, 1)
            self.assertEqual(post.call_count, 1)
        for invalid in (None, {"present":False}, {"present":True,"x":.9,"y":0,"w":.2,"h":.2},
                        {"present":True,"x":float("nan"),"y":0,"w":.2,"h":.2}):
            self.assertIsNone(main.valid_creator_box(invalid))

    def test_private_default_and_no_implicit_public_schedule(self):
        source=self.upload()
        job=self.wait(self.start("/api/jobs/guided", {"video_id":source["video_id"],"start_seconds":0,
            "end_seconds":1,"format":"horizontal"}))["result"]["created"][0]
        session=cookie(OWNER, youtube_access_token="fixture")
        self.client.post(f"/api/jobs/{job['id']}/approve",headers=session)
        route=f"/api/publications/{job['id']}/multi-publish"
        publish=f"/api/publications/{job['id']}/publish"
        with patch.object(main,"_youtube_upload",return_value={"id":"yt-fixture"}) as yt, patch.object(main,"_instagram_publish") as ig:
            self.assertEqual(self.client.post(route,json={"title":"Teste","platforms":["instagram"]},headers=session).status_code,422)
            self.assertEqual(self.client.post(route,json={"title":"Teste","publish_at":"2099-01-01T12:00:00Z"},headers=session).status_code,422)
            self.assertEqual(self.client.post(publish,json={"title":"Teste","publish_at":"2099-01-01T12:00:00Z"},headers=session).status_code,422)
            yt.assert_not_called(); ig.assert_not_called()
            response=self.client.post(publish,json={"title":"Teste privado"},headers=session)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(yt.call_args.args[2]["status"]["privacyStatus"],"private")

    def test_text_boundaries_keep_valid_duration_after_snap(self):
        body = main.JobCreate(quantity=1, min_seconds=15, max_seconds=25)
        candidate = {"start": 0, "end": 15, "title": "Trecho", "score": 80}
        with patch.object(main, "_text_candidates", return_value=[candidate]):
            selected = main._editorial_highlights(body, CAPTIONS, 25)
        self.assertEqual((selected[0]["start"], selected[0]["end"]), (0, 15))

    def test_automatic_subtitles_only_on_request(self):
        source = self.upload()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture"}), patch.object(
            main, "_text_candidates", return_value=CANDIDATES
        ), patch.object(main, "_openai_transcribe_interval", return_value=CAPTIONS) as transcribe:
            task = self.start("/api/jobs", {"video_id": source["video_id"], "quantity": 1, "min_seconds": 10,
                              "max_seconds": 20, "cover_type": "none", "create_subtitles": True})
            result = self.wait(task)
        self.assertEqual(result["status"], "done", result)
        job = result["result"]["created"][0]
        self.assertTrue(job["subtitles_burned"])
        self.assertEqual(job["subtitles"][0]["start"], 1.1)
        transcribe.assert_called_once()

    def test_youtube_official_analysis_then_original_upload(self):
        session = cookie(OWNER, youtube_access_token="oauth-fixture", channel={"id": "mine"})
        vtt = b"WEBVTT\n\n00:00:01.100 --> 00:00:12.400\nTrecho do canal\n"
        data = {"items": [{"snippet": {"channelId": "mine", "title": "Meu canal"}, "contentDetails": {"duration": "PT25S"}}]}

        def api_get(url, **kwargs):
            if url.endswith("/videos"):
                return provider_response(data)
            if url.endswith("/tokeninfo"):
                return provider_response({"scope": main.YOUTUBE_CAPTIONS_SCOPE})
            if url.endswith("/captions"):
                return provider_response({"items": [{"id": "track", "snippet": {"language": "pt-BR"}}]})
            if url.endswith("/captions/track"):
                return provider_response({}, content=vtt)
            self.fail(f"Chamada inesperada: {url}")

        payload = {"video_id": VIDEO_ID, "min_seconds": 10, "max_seconds": 20, "quantity": 1, "cover_type": "none"}
        with patch.object(main.requests, "get", side_effect=api_get), patch.object(
            main, "_text_candidates", return_value=CANDIDATES
        ) as editorial:
            metadata = self.client.get(f"/api/editor/source/{VIDEO_ID}", headers=session).json()
            self.assertTrue(metadata["owned_channel"])
            task = self.start("/api/jobs", payload, session)
            result = self.wait(task)
            self.assertEqual(result["error"]["code"], "SOURCE_UPLOAD_REQUIRED")
            self.assertTrue(result["error"]["ai_analyzed"])
            self.upload(video_id=VIDEO_ID, headers=session)
            task = self.start("/api/jobs", payload, session)
            result = self.wait(task)
            self.assertEqual(result["status"], "done", result)
            self.assertEqual(result["result"]["created"][0]["source_url"], f"https://www.youtube.com/watch?v={VIDEO_ID}")
            editorial.assert_called_once()

    def test_source_isolation_and_invalid_link(self):
        first = self.upload()
        second = self.upload(self.vertical, cookie(OTHER))
        self.assertNotEqual(first["source_url"], second["source_url"])
        self.assertEqual(self.client.get(first["source_url"], headers=cookie(OTHER)).status_code, 404)
        self.assertEqual(self.client.get(second["source_url"], headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(first["source_url"], headers=self.headers).status_code, 200)
        for url in (f"https://example.com/watch?v={VIDEO_ID}", f"https://youtu.be/{VIDEO_ID}"):
            bad = self.client.post("/api/jobs", headers=self.headers, json={"video_url": url})
            self.assertEqual(bad.status_code, 422)
        no_channel = self.client.get(f"/api/editor/source/{VIDEO_ID}", headers=self.headers)
        self.assertEqual(no_channel.status_code, 401)
        session = cookie(OWNER, youtube_access_token="fixture", channel={"id": "mine"})
        other_video = {"items": [{"snippet": {"channelId": "other"}, "contentDetails": {"duration": "PT25S"}}]}
        with patch.object(main.requests, "get", return_value=provider_response(other_video)):
            self.assertEqual(self.client.get(f"/api/editor/source/{VIDEO_ID}", headers=session).status_code, 403)

    def test_lives_uses_only_mine_filter(self):
        session = cookie(OWNER, youtube_access_token="fixture")
        data = {"items": [{"id": VIDEO_ID, "snippet": {"title": "Live de teste"}, "status": {"lifeCycleStatus": "complete"}}]}
        with patch.object(main.requests, "get", return_value=provider_response(data)) as get:
            response = self.client.get("/api/lives", headers=session)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["kind"], "live")
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["mine"], "true")
        self.assertNotIn("broadcastStatus", params)

    def test_ffmpeg_timeout_and_automatic_cleanup(self):
        with patch.object(main.subprocess, "run", side_effect=subprocess.TimeoutExpired("ffmpeg", 1)) as proc:
            with self.assertRaises(main.HTTPException) as error:
                main._run_ffmpeg(["ffmpeg", "-i", "input", "output"], timeout=1)
            self.assertEqual(error.exception.status_code, 504)
            self.assertEqual(proc.call_args.kwargs["timeout"], 1)
            self.assertIn("-filter_threads", proc.call_args.args[0])
        expired = main.SOURCE_DIR / "expired.mp4"
        expired.write_bytes(b"test")
        os.utime(expired, (1, 1))
        main._sweep_media()
        self.assertFalse(expired.exists())

    def test_publications_require_approval_and_store_platform_results(self):
        source = self.upload()
        task = self.start("/api/jobs/guided", {"video_id": source["video_id"],
                          "start_seconds": 0, "end_seconds": 1, "format": "horizontal"})
        job = self.wait(task)["result"]["created"][0]
        route = f"/api/publications/{job['id']}/multi-publish"
        session = cookie(OWNER, youtube_access_token="fixture")
        post = {"platforms": ["youtube", "instagram", "tiktok"], "title": "Teste de revisão", "privacy_status": "public"}
        self.assertEqual(self.client.post(route, json=post, headers=session).status_code, 409)
        self.assertEqual(self.client.post(f"/api/jobs/{job['id']}/approve", headers=session).status_code, 200)
        with patch.object(main, "_youtube_upload", return_value={"id": "yt-fixture"}), patch.object(
            main, "_instagram_publish", return_value={"media_id": "ig-fixture"}
        ), patch.object(main, "_tiktok_publish", return_value={"publish_id": "tt-fixture"}):
            response = self.client.post(route, json=post, headers=session)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["job"]["status"], "Publicado")
        history = self.client.get("/api/publications", headers=session).json()["history"]
        self.assertEqual(set(history[0]["publication"]["platforms"]), {"youtube", "instagram", "tiktok"})
        self.assertEqual(self.client.post(route, json=post, headers=session).status_code, 409)

    def test_s3_restores_private_media_after_local_eviction(self):
        with mock_aws(), patch.dict(os.environ, {"AWS_DEFAULT_REGION": "us-east-1"}):
            object_client.cache_clear()
            self.addCleanup(object_client.cache_clear)
            client = object_client()
            client.create_bucket(Bucket="cpm-private-fixture")
            with patch.object(main.media, "bucket", "cpm-private-fixture"):
                source = self.upload()
                task = self.start("/api/jobs/guided", {"video_id": source["video_id"],
                                  "start_seconds": 1, "end_seconds": 2, "cover_type": "frame"})
                result = self.wait(task)
                self.assertEqual(result["status"], "done", result)
                job = result["result"]["created"][0]
                files = [main.MEDIA_DIR / path.removeprefix("/media/") for path in
                         (source["source_url"], job["preview_url"], job["cover_url"])]
                for path in files:
                    path.unlink()
                self.assertEqual(self.client.get(job["preview_url"], headers=cookie(OTHER)).status_code, 404)
                self.assertFalse(files[1].exists())
                for path in (source["source_url"], job["preview_url"], job["cover_url"]):
                    self.assertEqual(self.client.get(path, headers=self.headers).status_code, 200)
                self.assertTrue(all(path.is_file() for path in files))

    def test_openai_model_fallback(self):
        bad = main.HTTPException(404, "Modelo indisponível")
        good = {"output": [{"content": [{"type": "output_text", "text": "{}"}]}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "fixture", "OPENAI_TEXT_MODEL": "obsolete"}), patch.object(
            main, "_openai_post", side_effect=[bad, good]
        ) as post:
            self.assertEqual(main._editorial_response("teste"), "{}")
            self.assertEqual([call.args[0]["model"] for call in post.call_args_list], ["obsolete", "gpt-4.1-mini"])

    def test_cover_failure_keeps_cut(self):
        source = self.upload()
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            task = self.start("/api/jobs/guided", {
                "video_id": source["video_id"], "start_seconds": 1, "end_seconds": 2, "cover_type": "ai"})
            result = self.wait(task)
        self.assertEqual(result["status"], "done", result)
        job = result["result"]["created"][0]
        self.assertIn("cover_warning", job)
        self.assertEqual(self.client.get(job["preview_url"], headers=self.headers).status_code, 200)


class RecoveryTest(unittest.TestCase):
    def test_requeues_interrupted_task_on_startup(self):
        main._init_db()
        signed = cookie(OWNER)
        with TestClient(main.app) as client:
            response = client.get("/api/health")
            self.assertEqual(response.status_code, 200)
        mid = main.processing.enqueue(OWNER, "guided", {"video_id": "local_missing", "start_seconds": 0,
            "end_seconds": 1}, {"user": {"email": OWNER}})["task_id"]
        with main._db() as con:
            con.execute("UPDATE processing SET status='running',attempts=1 WHERE id=?", (mid,))
        with TestClient(main.app) as client:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                job = client.get(f"/api/processing/{mid}", headers=signed).json()
                if job["status"] == "failed":
                    break
                time.sleep(0.1)
            self.assertEqual(job["error"]["code"], "SOURCE_UPLOAD_REQUIRED")
        with main._db() as con:
            row = con.execute("SELECT attempts,context FROM processing WHERE id=?", (mid,)).fetchone()
        self.assertEqual(row["attempts"], 2)
        self.assertIsNone(row["context"])


def tearDownModule():
    shutil.rmtree(ROOT, ignore_errors=True)
    if TEST_DATABASE_URL:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as con:
            con.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
