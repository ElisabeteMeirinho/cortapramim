import os
import secrets
import subprocess
import json
from pathlib import Path

import yt_dlp
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

load_dotenv()

app = FastAPI(title="Corta Pra Mim API", version="0.9.0-beta")
RENDER_URL = os.getenv("RENDER_EXTERNAL_URL", "").rstrip("/")
FRONTEND_URL = (os.getenv("FRONTEND_URL") or RENDER_URL or "http://127.0.0.1:5500").rstrip("/")
PRODUCTION = os.getenv("RENDER", "false").lower() == "true" or os.getenv("APP_ENV", "").lower() == "production"
MOCK_YOUTUBE = os.getenv("MOCK_YOUTUBE", "false").lower() == "true"
BETA_ALLOWED_EMAILS = {e.strip().lower() for e in os.getenv("BETA_ALLOWED_EMAILS", "").split(",") if e.strip()}

app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET", "dev-only-secret-change-me"),
    same_site="lax",
    https_only=PRODUCTION,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys([FRONTEND_URL, "http://localhost:5500", "http://127.0.0.1:5500"])),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

GOOGLE_LOGIN_SCOPE = "openid email profile"
YOUTUBE_SCOPE = (
    "openid email profile "
    "https://www.googleapis.com/auth/youtube.readonly "
    "https://www.googleapis.com/auth/youtube.upload"
)

MOCK_VIDEOS = [
    {"id":"v1","title":"LIVE — Construindo nosso setup novo","publishedAt":"2026-08-10T22:15:00Z","duration":"2h 18min","views":"12,8 mil","kind":"live","thumbnail":"https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg"},
    {"id":"v2","title":"Testamos isso e deu muito errado","publishedAt":"2026-08-08T18:20:00Z","duration":"18min","views":"8,4 mil","kind":"video","thumbnail":"https://i.ytimg.com/vi/ScMzIvxBSi4/hqdefault.jpg"},
    {"id":"v3","title":"5 coisas que eu faria diferente","publishedAt":"2026-08-05T16:00:00Z","duration":"24min","views":"21,1 mil","kind":"video","thumbnail":"https://i.ytimg.com/vi/ysz5S6PUM-U/hqdefault.jpg"},
]

MEDIA_DIR = Path(__file__).resolve().parent.parent / "media"
SOURCE_DIR = MEDIA_DIR / "sources"
CLIP_DIR = MEDIA_DIR / "clips"
SOURCE_DIR.mkdir(parents=True, exist_ok=True)
CLIP_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=str(MEDIA_DIR)), name="media")

ALLOWED_SOURCE_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MAX_SOURCE_UPLOAD_BYTES = int(os.getenv("MAX_SOURCE_UPLOAD_MB", "700")) * 1024 * 1024

JOBS = []

class GuidedJobCreate(BaseModel):
    video_id: str
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)
    crop_x: float = Field(ge=0, le=1, default=0.5)
    approval_mode: str = "manual"
    format: str = "short"

class JobCreate(BaseModel):
    video_id: str
    min_seconds: int = Field(ge=10, le=180, default=25)
    max_seconds: int = Field(ge=10, le=180, default=55)
    quantity: int = Field(ge=1, le=20, default=5)
    focus: str = "melhores momentos"
    keywords: list[str] = []
    approval_mode: str = "manual"
    create_thumbnail: bool = True
    source_mode: str = "youtube_auto"


class SourceSelection(BaseModel):
    source_mode: str = "youtube"


class PublicationCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    privacy_status: str = "public"
    publish_at: str | None = None
    made_for_kids: bool = False


def _client_config():
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI") or (f"{RENDER_URL}/auth/youtube/callback" if RENDER_URL else "http://127.0.0.1:8000/auth/youtube/callback")
    if not client_id or not client_secret:
        raise HTTPException(500, "Configure GOOGLE_CLIENT_ID e GOOGLE_CLIENT_SECRET.")
    return client_id, client_secret, redirect_uri


def _google_auth_redirect(request: Request, flow: str, scope: str, prompt: str = "select_account"):
    client_id, _, redirect_uri = _client_config()
    state = secrets.token_urlsafe(24)
    request.session["oauth_state"] = state
    request.session["oauth_flow"] = flow
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": prompt,
        "state": state,
    }
    req = requests.Request("GET", "https://accounts.google.com/o/oauth2/v2/auth", params=params).prepare()
    return RedirectResponse(req.url)


def _fetch_google_user(access_token: str):
    r = requests.get(
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=20,
    )
    if not r.ok:
        raise HTTPException(r.status_code, "Não foi possível carregar o perfil da Conta Google.")
    data = r.json()
    return {
        "name": data.get("name") or data.get("email", "Usuário"),
        "email": data.get("email"),
        "picture": data.get("picture"),
        "sub": data.get("sub"),
    }


@app.get("/api/health")
def health():
    return {"name":"Corta Pra Mim API","status":"ok","version":"0.9.0-beta","environment":"render" if RENDER_URL else "local"}


@app.get("/api/status")
def status(request: Request):
    return {
        "authenticated": bool(request.session.get("user")),
        "connected": bool(request.session.get("youtube_access_token")),
        "mock": MOCK_YOUTUBE,
    }


@app.get("/api/me")
def me(request: Request):
    user = request.session.get("user")
    if not user:
        raise HTTPException(401, "Faça login com sua Conta Google.")
    return user


@app.get("/auth/google")
def google_login(request: Request, next: str | None = None):
    if next == "youtube":
        request.session["after_login"] = "youtube"
    return _google_auth_redirect(request, "login", GOOGLE_LOGIN_SCOPE, "select_account")


@app.get("/auth/youtube")
def youtube_login(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/auth/google?next=youtube")
    if MOCK_YOUTUBE:
        request.session["youtube_access_token"] = "mock-token"
        request.session["channel"] = {"title":"Canal Demo","subscriberCount":"42,7 mil"}
        return RedirectResponse(f"{FRONTEND_URL}/index.html?connected=1")
    return _google_auth_redirect(request, "youtube", YOUTUBE_SCOPE, "consent")


@app.get("/auth/youtube/callback")
def google_callback(request: Request, code: str, state: str):
    if state != request.session.get("oauth_state"):
        raise HTTPException(400, "OAuth state inválido.")

    client_id, client_secret, redirect_uri = _client_config()
    data = {
        "code": code,
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    r = requests.post("https://oauth2.googleapis.com/token", data=data, timeout=20)
    if not r.ok:
        raise HTTPException(400, f"Falha ao autenticar com Google: {r.text}")
    token_data = r.json()
    access_token = token_data["access_token"]
    user = _fetch_google_user(access_token)
    if BETA_ALLOWED_EMAILS and (user.get("email") or "").lower() not in BETA_ALLOWED_EMAILS:
        request.session.clear()
        return RedirectResponse(f"{FRONTEND_URL}/home.html?beta_denied=1")
    request.session["user"] = user

    flow = request.session.pop("oauth_flow", "login")
    request.session.pop("oauth_state", None)

    if flow == "youtube":
        request.session["youtube_access_token"] = access_token
        if token_data.get("refresh_token"):
            request.session["youtube_refresh_token"] = token_data["refresh_token"]
        return RedirectResponse(f"{FRONTEND_URL}/index.html?connected=1")

    if request.session.pop("after_login", None) == "youtube":
        return RedirectResponse("/auth/youtube")
    return RedirectResponse(f"{FRONTEND_URL}/index.html?login=1")


@app.post("/auth/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


def _refresh_youtube_token(request: Request) -> str | None:
    refresh_token = request.session.get("youtube_refresh_token")
    if not refresh_token:
        return None
    client_id, client_secret, _ = _client_config()
    r = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=20,
    )
    if not r.ok:
        return None
    token = r.json().get("access_token")
    if token:
        request.session["youtube_access_token"] = token
    return token


def _headers(request: Request):
    token = request.session.get("youtube_access_token")
    if not token:
        raise HTTPException(401, "YouTube não conectado.")
    return {"Authorization": f"Bearer {token}"}


def _job_clip_path(job: dict) -> Path:
    preview = job.get("preview_url") or ""
    name = Path(preview).name
    path = CLIP_DIR / name
    if not name or not path.exists() or path.stat().st_size < 10_000:
        raise HTTPException(409, "O arquivo do corte não está disponível para publicação.")
    return path


def _youtube_upload(request: Request, clip_path: Path, metadata: dict) -> dict:
    url = "https://www.googleapis.com/upload/youtube/v3/videos"
    params = {"uploadType": "resumable", "part": "snippet,status"}
    size = clip_path.stat().st_size

    def start_session(token: str):
        return requests.post(
            url,
            params=params,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(size),
                "X-Upload-Content-Type": "video/mp4",
            },
            json=metadata,
            timeout=30,
        )

    token = request.session.get("youtube_access_token")
    if not token:
        raise HTTPException(401, "Conecte o YouTube antes de publicar.")
    init = start_session(token)
    if init.status_code == 401:
        token = _refresh_youtube_token(request)
        if token:
            init = start_session(token)
    if not init.ok:
        raise HTTPException(init.status_code, f"YouTube recusou o início do upload: {init.text[:1000]}")
    upload_url = init.headers.get("Location")
    if not upload_url:
        raise HTTPException(502, "O YouTube não retornou a URL de upload.")
    with clip_path.open("rb") as fh:
        uploaded = requests.put(
            upload_url,
            data=fh,
            headers={"Content-Type": "video/mp4", "Content-Length": str(size)},
            timeout=300,
        )
    if not uploaded.ok:
        raise HTTPException(uploaded.status_code, f"Falha ao enviar o vídeo ao YouTube: {uploaded.text[:1000]}")
    return uploaded.json()


@app.get("/api/channel")
def channel(request: Request):
    token = request.session.get("youtube_access_token")
    if MOCK_YOUTUBE and token == "mock-token":
        return {"title":"Canal Demo","subscriberCount":"42,7 mil","videoCount":126,"viewCount":"3,8 mi"}
    r = requests.get(
        "https://www.googleapis.com/youtube/v3/channels",
        params={"part":"snippet,statistics","mine":"true"},
        headers=_headers(request),
        timeout=20,
    )
    if not r.ok:
        raise HTTPException(r.status_code, r.text)
    items = r.json().get("items", [])
    if not items:
        raise HTTPException(404, "Canal não encontrado.")
    x = items[0]
    return {
        "title": x["snippet"]["title"],
        "thumbnail": x["snippet"].get("thumbnails",{}).get("default",{}).get("url"),
        "subscriberCount": x["statistics"].get("subscriberCount","—"),
        "videoCount": x["statistics"].get("videoCount","—"),
        "viewCount": x["statistics"].get("viewCount","—"),
    }


@app.get("/api/videos")
def videos(request: Request):
    token = request.session.get("youtube_access_token")
    if MOCK_YOUTUBE and token == "mock-token":
        return MOCK_VIDEOS
    ch = requests.get(
        "https://www.googleapis.com/youtube/v3/channels",
        params={"part":"contentDetails","mine":"true"},
        headers=_headers(request),
        timeout=20,
    )
    if not ch.ok:
        raise HTTPException(ch.status_code, ch.text)
    items = ch.json().get("items", [])
    if not items:
        return []
    playlist_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    pl = requests.get(
        "https://www.googleapis.com/youtube/v3/playlistItems",
        params={"part":"snippet,contentDetails","playlistId":playlist_id,"maxResults":25},
        headers=_headers(request),
        timeout=20,
    )
    if not pl.ok:
        raise HTTPException(pl.status_code, pl.text)
    out = []
    for item in pl.json().get("items", []):
        sn = item["snippet"]
        out.append({
            "id": item["contentDetails"]["videoId"],
            "title": sn["title"],
            "publishedAt": sn["publishedAt"],
            "duration": "—",
            "views": "—",
            "kind": "video",
            "thumbnail": sn.get("thumbnails",{}).get("medium",{}).get("url"),
        })
    return out


@app.get("/api/lives")
def lives(request: Request):
    token = request.session.get("youtube_access_token")
    if MOCK_YOUTUBE and token == "mock-token":
        return [v for v in MOCK_VIDEOS if v["kind"] == "live"]
    r = requests.get(
        "https://www.googleapis.com/youtube/v3/liveBroadcasts",
        params={"part":"id,snippet,status","mine":"true","broadcastStatus":"all","maxResults":25},
        headers=_headers(request),
        timeout=20,
    )
    if not r.ok:
        raise HTTPException(r.status_code, r.text)
    return [
        {
            "id":x["id"],
            "title":x["snippet"]["title"],
            "publishedAt":x["snippet"].get("publishedAt"),
            "status":x["status"].get("lifeCycleStatus"),
            "kind":"live",
            "thumbnail":x["snippet"].get("thumbnails",{}).get("medium",{}).get("url"),
        }
        for x in r.json().get("items",[])
    ]


def _uploaded_source(video_id: str) -> Path | None:
    existing = [
        p for p in SOURCE_DIR.glob(f"{video_id}.upload.*")
        if p.is_file() and p.suffix.lower() in ALLOWED_SOURCE_EXTENSIONS and p.stat().st_size > 10_000
    ]
    return max(existing, key=lambda p: p.stat().st_mtime) if existing else None


def _safe_source_extension(filename: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_SOURCE_EXTENSIONS:
        raise HTTPException(422, "Formato não suportado. Envie MP4, MOV, M4V, WEBM ou MKV.")
    return ext


def _download_youtube_video(video_id: str) -> Path:
    # Só reutiliza arquivos cuja origem é comprovadamente o YouTube.
    # Arquivos antigos sem marcador (ex.: video_id.mp4) são ignorados porque
    # podem ter sido uploads manuais de versões anteriores.
    existing = [
        p for p in SOURCE_DIR.glob(f"{video_id}.youtube.*")
        if p.is_file()
        and p.suffix.lower() in ALLOWED_SOURCE_EXTENSIONS
        and p.stat().st_size > 10_000
    ]
    if existing:
        return max(existing, key=lambda p: p.stat().st_mtime)

    url = f"https://www.youtube.com/watch?v={video_id}"
    template = str(SOURCE_DIR / f"{video_id}.youtube.%(ext)s")
    opts = {
        "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best",
        "outtmpl": template,
        "merge_output_format": "mp4",
        "quiet": True,
        "noplaylist": True,
        # YouTube passou a exigir resolução de desafios JavaScript em alguns vídeos.
        # É o equivalente, na API Python, ao comando que validamos no terminal:
        #   --js-runtimes node --remote-components ejs:github
        "js_runtimes": {"node": {}},
        "remote_components": {"ejs:github"},
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
            path = Path(ydl.prepare_filename(info))
            mp4 = SOURCE_DIR / f"{video_id}.youtube.mp4"
            if mp4.exists():
                return mp4
            if path.exists():
                return path
    except Exception as exc:
        msg = str(exc)
        anti_bot = "Sign in to confirm" in msg or "not a bot" in msg.lower() or "cookies" in msg.lower()
        if PRODUCTION and anti_bot:
            raise HTTPException(
                409,
                {
                    "code": "SOURCE_UPLOAD_REQUIRED",
                    "message": "O YouTube bloqueou a captura automática deste vídeo no servidor. Envie o arquivo original somente se quiser usar o fallback.",
                    "video_id": video_id,
                },
            )
        raise HTTPException(502, f"Não foi possível obter o vídeo do YouTube: {exc}")
    raise HTTPException(502, "O YouTube não disponibilizou um arquivo de vídeo para processamento.")


def _duration_seconds(path: Path) -> float:
    try:
        result = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "json", str(path)
        ], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
        return float(json.loads(result.stdout)["format"]["duration"])
    except Exception as exc:
        raise HTTPException(500, f"FFmpeg/ffprobe não conseguiu ler o vídeo: {exc}")


def _make_clip(source: Path, job_id: int, start: float, seconds: float, crop_x: float | None = None, output_format: str = "short") -> Path:
    output = CLIP_DIR / f"clip-{job_id}.mp4"
    if output_format == "horizontal":
        vf = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2"
    elif crop_x is None:
        vf = "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2"
    else:
        # Preenche 9:16 e permite ao usuário escolher horizontalmente a região do vídeo.
        x = max(0.0, min(1.0, float(crop_x)))
        vf = f"scale=-2:1920,crop=1080:1920:(iw-1080)*{x}:0"
    cmd = [
        "ffmpeg", "-y", "-ss", str(round(start, 2)), "-i", str(source),
        "-t", str(round(seconds, 2)), "-vf", vf,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-c:a", "aac", "-movflags", "+faststart", str(output)
    ]
    try:
        subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    except subprocess.CalledProcessError as exc:
        raise HTTPException(500, f"FFmpeg não conseguiu criar o corte: {exc.stderr[-800:]}")
    if not output.exists() or output.stat().st_size < 10_000:
        raise HTTPException(500, "O arquivo do corte não foi gerado corretamente.")
    return output


@app.post("/api/editor/source/{video_id}/use-youtube")
def use_youtube_source(video_id: str, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    request.session.pop(f"source_mode:{video_id}", None)
    return {"ok": True, "video_id": video_id, "source_mode": "youtube"}


@app.post("/api/editor/source/{video_id}/upload")
async def upload_editor_source(video_id: str, request: Request, file: UploadFile = File(...)):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if not request.session.get("youtube_access_token"):
        raise HTTPException(401, "Conecte o YouTube.")
    ext = _safe_source_extension(file.filename)
    target = SOURCE_DIR / f"{video_id}.upload{ext}"
    size = 0
    with target.open("wb") as out:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            out.write(chunk)
    await file.close()
    duration = _duration_seconds(target)
    request.session[f"source_mode:{video_id}"] = "upload"
    return {"ok": True, "video_id": video_id, "duration_seconds": round(duration, 2), "source_url": f"/media/sources/{target.name}", "source_mode": "upload"}


@app.get("/api/editor/source/{video_id}")
def prepare_editor_source(video_id: str, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if not request.session.get("youtube_access_token"):
        raise HTTPException(401, "Conecte o YouTube.")

    source_mode = request.session.get(f"source_mode:{video_id}", "youtube")
    if source_mode == "upload":
        source = _uploaded_source(video_id)
        if not source:
            request.session.pop(f"source_mode:{video_id}", None)
            source_mode = "youtube"
            source = _download_youtube_video(video_id)
    else:
        source = _download_youtube_video(video_id)

    total = _duration_seconds(source)
    rel = source.relative_to(MEDIA_DIR).as_posix()
    return {
        "video_id": video_id,
        "duration_seconds": round(total, 2),
        "source_url": f"/media/{rel}",
        "source_mode": source_mode,
    }

@app.post("/api/jobs/guided")
def create_guided_job(body: GuidedJobCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if not request.session.get("youtube_access_token"):
        raise HTTPException(401, "Conecte o YouTube.")
    source_mode = request.session.get(f"source_mode:{body.video_id}", "youtube")
    if source_mode == "upload":
        source = _uploaded_source(body.video_id)
        if not source:
            raise HTTPException(409, "O arquivo enviado não está mais disponível. Envie novamente ou tente a captura pelo YouTube.")
    else:
        source = _download_youtube_video(body.video_id)
    total = _duration_seconds(source)
    start = min(float(body.start_seconds), max(0.0, total - 1))
    end = min(float(body.end_seconds), total)
    if end <= start:
        raise HTTPException(422, "O fim do corte precisa ser maior que o início.")
    if end - start > 180:
        raise HTTPException(422, "Neste MVP, o corte guiado pode ter no máximo 180 segundos.")
    job_id = int(datetime.now(timezone.utc).timestamp()*1000)
    if body.format not in {"short", "horizontal"}:
        raise HTTPException(422, "Formato inválido.")
    _make_clip(source, job_id, start, end-start, body.crop_x if body.format == "short" else None, body.format)
    job = {
        "id": job_id, "source": body.video_id, "type": "Short" if body.format == "short" else "Horizontal",
        "title": "Corte guiado 9:16" if body.format == "short" else "Corte guiado 16:9", "duration": f"{round(end-start)}s",
        "start_seconds": round(start, 1), "end_seconds": round(end, 1),
        "score": None, "status": "Pronto para aprovação",
        "preview_url": f"/media/clips/clip-{job_id}.mp4",
        "settings": body.model_dump(), "source_mode": "guided",
        "crop_x": body.crop_x if body.format == "short" else None,
        "format": body.format,
        "publication": None,
    }
    JOBS.insert(0, job)
    return {"created": [job]}

@app.get("/api/jobs")
def list_jobs(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    return JOBS


@app.post("/api/jobs")
def create_job(body: JobCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if not request.session.get("youtube_access_token"):
        raise HTTPException(401, "Conecte o YouTube para usar a captura automática.")
    if body.min_seconds > body.max_seconds:
        raise HTTPException(422, "Duração mínima não pode ser maior que a máxima.")

    source_mode = request.session.get(f"source_mode:{body.video_id}", "youtube")
    if source_mode == "upload":
        source = _uploaded_source(body.video_id)
        if not source:
            raise HTTPException(409, "O arquivo enviado não está mais disponível. Envie novamente ou tente a captura pelo YouTube.")
    else:
        source = _download_youtube_video(body.video_id)
    total = _duration_seconds(source)
    clip_len = min(body.max_seconds, max(body.min_seconds, int(total / max(body.quantity + 1, 2))))
    clip_len = max(1, min(clip_len, int(total)))
    available = max(0.0, total - clip_len)
    new_jobs = []
    base_id = int(datetime.now(timezone.utc).timestamp()*1000)
    for i in range(body.quantity):
        job_id = base_id + i
        start = available * ((i + 1) / (body.quantity + 1)) if available else 0
        _make_clip(source, job_id, start, clip_len)
        job = {
            "id": job_id,
            "source": body.video_id,
            "type": "Short",
            "title": f"Corte automático #{i+1}",
            "duration": f"{clip_len}s",
            "start_seconds": round(start, 1),
            "end_seconds": round(start + clip_len, 1),
            "score": None,
            "status": "Pronto para aprovação",
            "preview_url": f"/media/clips/clip-{job_id}.mp4",
            "settings": body.model_dump(),
            "source_mode": "youtube_auto",
            "publication": None,
        }
        JOBS.insert(0, job)
        new_jobs.append(job)
    return {"created": new_jobs}


@app.post("/api/jobs/{job_id}/approve")
def approve_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    for job in JOBS:
        if job["id"] == job_id:
            if not job.get("preview_url"):
                raise HTTPException(409, "O corte ainda não possui vídeo para aprovação.")
            job["status"] = "Aprovado para publicação"
            return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.post("/api/jobs/{job_id}/restore-approval")
def restore_approval(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    for job in JOBS:
        if job["id"] == job_id:
            if job.get("publication"):
                raise HTTPException(409, "Este conteúdo já foi enviado ao YouTube.")
            job["status"] = "Pronto para aprovação"
            return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.post("/api/jobs/{job_id}/reject")
def reject_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    for job in JOBS:
        if job["id"] == job_id:
            job["status"] = "Descartado"
            return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.get("/api/publications")
def list_publications(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    ready = []
    history = []
    for job in JOBS:
        status = job.get("status", "")
        if status == "Aprovado para publicação":
            ready.append(job)
        elif status in {"Agendado", "Publicado", "Enviado ao YouTube"}:
            history.append(job)
    return {"ready": ready, "history": history}


@app.post("/api/publications/{job_id}/publish")
def publish_job(job_id: int, body: PublicationCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if not request.session.get("youtube_access_token"):
        raise HTTPException(401, "Conecte o YouTube antes de publicar.")
    job = next((j for j in JOBS if j.get("id") == job_id), None)
    if not job:
        raise HTTPException(404, "Conteúdo não encontrado.")
    if job.get("status") != "Aprovado para publicação":
        raise HTTPException(409, "O corte precisa estar aprovado antes de publicar.")
    if body.privacy_status not in {"public", "unlisted", "private"}:
        raise HTTPException(422, "Privacidade inválida.")

    status = {
        "privacyStatus": "private" if body.publish_at else body.privacy_status,
        "selfDeclaredMadeForKids": bool(body.made_for_kids),
    }
    if body.publish_at:
        try:
            publish_dt = datetime.fromisoformat(body.publish_at.replace("Z", "+00:00"))
            if publish_dt.tzinfo is None:
                publish_dt = publish_dt.replace(tzinfo=timezone.utc)
            if publish_dt <= datetime.now(timezone.utc):
                raise ValueError
            status["publishAt"] = publish_dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        except ValueError:
            raise HTTPException(422, "Escolha uma data futura válida para o agendamento.")

    metadata = {
        "snippet": {
            "title": body.title.strip(),
            "description": body.description.strip(),
            "categoryId": "22",
        },
        "status": status,
    }
    clip_path = _job_clip_path(job)
    result = _youtube_upload(request, clip_path, metadata)
    youtube_id = result.get("id")
    published_status = result.get("status", {}).get("privacyStatus", status["privacyStatus"])
    publication = {
        "youtube_id": youtube_id,
        "youtube_url": f"https://www.youtube.com/watch?v={youtube_id}" if youtube_id else None,
        "title": body.title.strip(),
        "description": body.description.strip(),
        "privacy_status": published_status,
        "publish_at": status.get("publishAt"),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    job["publication"] = publication
    job["status"] = "Agendado" if body.publish_at else "Publicado"
    return job

# Em produção o próprio FastAPI serve o frontend. Assim o beta usa um único domínio HTTPS
# para interface, API e OAuth, sem URLs localhost expostas aos testadores.
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")

