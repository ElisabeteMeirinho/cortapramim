import os
import time
import secrets
import subprocess
import json
import re
import html
import base64
import math
import logging
import hashlib
import hmac
import uuid
import tempfile
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Literal
from urllib.parse import parse_qs, urlsplit
from pathlib import Path

from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware
from starlette.concurrency import run_in_threadpool
from cryptography.fernet import Fernet

from .processing import ProcessingQueue, current_task
from .storage import Media, database
from .retention import StoragePolicy, protected, confirmed
from .video_join import join_videos, MAX_JOIN_FILES, MAX_JOIN_BYTES

load_dotenv()
log = logging.getLogger("uvicorn.error").getChild("cpm.main")

@asynccontextmanager
async def lifespan(app):
    if REQUIRE_PERSISTENCE or STORAGE_ENABLED:
        if not DATABASE_URL:
            raise RuntimeError("DATABASE_URL é obrigatória no modo persistente.")
        await run_in_threadpool(media.verify)
    await run_in_threadpool(_init_db)
    log.info("Serviço CPM iniciado, banco externo: %s, armazenamento de mídia externo: %s", bool(DATABASE_URL), bool(media.bucket))
    processing.stop.clear()
    worker = threading.Thread(target=processing.run, name="cpm-processing", daemon=True)
    worker.start()
    try:
        yield
    finally:
        processing.stop.set()
        processing.wake.set()
        log.info("Serviço CPM recebeu sinal de encerramento")
        await run_in_threadpool(worker.join, 2)


APP_VERSION = "10.26.1"
app = FastAPI(title="Corta Pra Mim API", version=APP_VERSION, lifespan=lifespan)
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
YOUTUBE_CAPTIONS_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
YOUTUBE_SCOPE = (
    "openid email profile "
    "https://www.googleapis.com/auth/youtube.readonly "
    "https://www.googleapis.com/auth/youtube.upload "
    f"{YOUTUBE_CAPTIONS_SCOPE}"
)

MOCK_VIDEOS = [
    {"id":"mockvideo01","title":"LIVE — Construindo nosso setup novo","publishedAt":"2026-08-10T22:15:00Z","duration":"2h 18min","views":"12,8 mil","kind":"live","thumbnail":"https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg"},
    {"id":"mockvideo02","title":"Testamos isso e deu muito errado","publishedAt":"2026-08-08T18:20:00Z","duration":"18min","views":"8,4 mil","kind":"video","thumbnail":"https://i.ytimg.com/vi/ScMzIvxBSi4/hqdefault.jpg"},
    {"id":"mockvideo03","title":"5 coisas que eu faria diferente","publishedAt":"2026-08-05T16:00:00Z","duration":"24min","views":"21,1 mil","kind":"video","thumbnail":"https://i.ytimg.com/vi/ysz5S6PUM-U/hqdefault.jpg"},
]

MEDIA_DIR = Path(os.getenv("CPM_MEDIA_DIR", Path(__file__).resolve().parent.parent / "media")).resolve()
SOURCE_DIR = MEDIA_DIR / "sources"
CLIP_DIR = MEDIA_DIR / "clips"
SOURCE_DIR.mkdir(parents=True, exist_ok=True)
CLIP_DIR.mkdir(parents=True, exist_ok=True)


ALLOWED_SOURCE_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MAX_SOURCE_UPLOAD_BYTES = int(os.getenv("MAX_SOURCE_UPLOAD_MB", "700")) * 1024 * 1024

media = Media(MEDIA_DIR)
DATABASE_URL = os.getenv("DATABASE_URL")
REQUIRE_PERSISTENCE = os.getenv("CPM_REQUIRE_PERSISTENCE", "false").lower() == "true"
SESSION_SECRET = os.getenv("SESSION_SECRET", "dev-only-secret-change-me")
JOB_CONTEXT = Fernet(base64.urlsafe_b64encode(hashlib.sha256(
    ("cpm-processing:" + SESSION_SECRET).encode()
).digest()))

# --- SaaS / segurança / planos ---------------------------------------------
DB_PATH = Path(os.getenv("CPM_DB_PATH", str(Path(__file__).resolve().parent.parent / "cpm.sqlite3")))
MASTER_EMAILS = {e.strip().lower() for e in os.getenv("MASTER_EMAILS", "").split(",") if e.strip()}
TRIAL_VIDEO_LIMIT = 3
PLAN_CATALOG = {
    "trial": {"name": "Teste", "price": 0, "video_limit": 3},
    "creator": {"name": "Creator", "price": None, "video_limit": None},
    "pro": {"name": "Pro", "price": None, "video_limit": None},
    "unlimited": {"name": "Unlimited", "price": 149.90, "video_limit": None},
}

def _db():
    return database(DB_PATH, DATABASE_URL)


STORAGE_ENABLED = os.getenv("CPM_STORAGE_POLICY_ENABLED", "false").lower() == "true"
storage_policy = StoragePolicy(_db, DATABASE_URL, media, STORAGE_ENABLED)

def _media_get(path, owner):
    if not STORAGE_ENABLED:
        return media.get(path)
    info = storage_policy.file_info(owner,path)
    if not info or info["state"] != "ready": return None
    cold = not path.is_file()
    if cold: storage_policy.reserve_download(info["size_bytes"])
    result = media.get(path)
    if cold and result: storage_policy.record_op("B",2)
    return result

def _persist_render_output(path):
    if not STORAGE_ENABLED: return media.save(path)
    task = current_task.get()
    with _db() as con:
        row = con.execute("SELECT owner FROM processing WHERE id=?",(task,)).fetchone()
    if not row: raise HTTPException(409,"Processamento sem reserva de armazenamento.")
    return storage_policy.save(path,row["owner"],task,task)

def _storage_expiry(owner,path):
    info = storage_policy.file_info(owner,path)
    return info["expires"] if info else None

def _init_db():
    if not DATABASE_URL:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _db() as con:
        if DATABASE_URL:
            con.execute("SELECT pg_advisory_xact_lock(677305217)")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id TEXT PRIMARY KEY, google_sub TEXT UNIQUE, email TEXT UNIQUE NOT NULL, name TEXT,
          role TEXT NOT NULL DEFAULT 'user', created_at TEXT NOT NULL, last_login_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS channels(
          channel_id TEXT PRIMARY KEY, owner_user_id TEXT NOT NULL, title TEXT,
          trial_used INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
          FOREIGN KEY(owner_user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS subscriptions(
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL, plan TEXT NOT NULL DEFAULT 'trial',
          access_source TEXT NOT NULL DEFAULT 'self_signup', status TEXT NOT NULL DEFAULT 'trial',
          starts_at TEXT, ends_at TEXT, provider TEXT, provider_subscription_id TEXT,
          current_period_end TEXT, last_payment_status TEXT, updated_at TEXT NOT NULL,
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS contract_acceptances(
          id TEXT PRIMARY KEY, user_id TEXT NOT NULL, plan TEXT NOT NULL, contract_version TEXT NOT NULL,
          accepted_at TEXT NOT NULL, ip_hash TEXT, user_agent TEXT,
          FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS payment_events(
          id TEXT PRIMARY KEY, user_id TEXT, provider TEXT NOT NULL, provider_event_id TEXT UNIQUE,
          event_type TEXT, status TEXT, amount REAL, received_at TEXT NOT NULL, raw_json TEXT
        );
        CREATE TABLE IF NOT EXISTS clips(
          id BIGINT PRIMARY KEY, owner TEXT NOT NULL, data TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS clips_owner ON clips(owner,id);
        CREATE TABLE IF NOT EXISTS sources(
          owner TEXT NOT NULL, video_id TEXT NOT NULL, filename TEXT NOT NULL,
          PRIMARY KEY(owner,video_id)
        );
        CREATE TABLE IF NOT EXISTS analyses(
          owner TEXT NOT NULL, video_id TEXT NOT NULL, data TEXT NOT NULL, updated DOUBLE PRECISION NOT NULL,
          PRIMARY KEY(owner,video_id)
        );
        CREATE TABLE IF NOT EXISTS processing(
          id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL,
          context TEXT, status TEXT NOT NULL, progress INTEGER NOT NULL, stage TEXT NOT NULL,
          created DOUBLE PRECISION NOT NULL, request_key TEXT, result TEXT, error TEXT,
          attempts INTEGER NOT NULL DEFAULT 0,
          UNIQUE(owner,request_key)
        );
        CREATE INDEX IF NOT EXISTS processing_status ON processing(status,created);
        """)
        if STORAGE_ENABLED: storage_policy.init(con)

def _now_iso(): return datetime.now(timezone.utc).isoformat()

def _ensure_user(user: dict) -> dict:
    email=(user.get("email") or "").strip().lower(); sub=str(user.get("sub") or "").strip()
    if not email: raise HTTPException(400,"Conta Google sem e-mail.")
    role="master" if email in MASTER_EMAILS else "user"
    proposed_id = str(uuid.uuid4())
    now = _now_iso()
    with _db() as con:
        row = con.execute(
            """INSERT INTO users(id,google_sub,email,name,role,created_at,last_login_at)
               VALUES(?,?,?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET name=excluded.name,
               google_sub=COALESCE(excluded.google_sub,users.google_sub),role=excluded.role,
               last_login_at=excluded.last_login_at RETURNING id""",
            (proposed_id, sub or None, email, user.get("name"), role, now, now),
        ).fetchone()
        uid = row["id"]
        if uid == proposed_id:
            con.execute("""INSERT INTO subscriptions(id,user_id,plan,access_source,status,starts_at,updated_at)
                           VALUES(?,?,?,?,?,?,?)""", (str(uuid.uuid4()), uid, "trial", "self_signup", "trial", now, now))
    return {**user,"app_user_id":uid,"role":role}

def _app_user(request: Request):
    u=request.session.get("user")
    if not u: raise HTTPException(401,"Faça login.")
    return _ensure_user(u)

def _require_master(request: Request):
    u=_app_user(request)
    if u.get("role")!="master": raise HTTPException(403,"Acesso restrito ao Master.")
    return u

def _subscription(uid: str):
    with _db() as con:
        r=con.execute("SELECT * FROM subscriptions WHERE user_id=? ORDER BY updated_at DESC LIMIT 1",(uid,)).fetchone()
    return dict(r) if r else None

def _effective_access(uid: str):
    sub=_subscription(uid) or {"plan":"trial","status":"trial","access_source":"self_signup"}
    if sub.get("ends_at"):
        try:
            if datetime.fromisoformat(sub["ends_at"].replace("Z","+00:00")) < datetime.now(timezone.utc):
                return {**sub,"plan":"trial","status":"expired"}
        except Exception: pass
    if sub.get("status") in {"payment_failed","past_due","canceled","expired"}:
        return {**sub,"effective_plan":"trial"}
    return {**sub,"effective_plan":sub.get("plan","trial")}

def _trial_used_for_user(uid: str) -> int:
    with _db() as con:
        r=con.execute("SELECT COALESCE(MAX(trial_used),0) n FROM channels WHERE owner_user_id=?",(uid,)).fetchone()
    return int(r["n"] or 0)

def _assert_can_process(request: Request):
    u=_app_user(request)
    # A conta Master administra/testa a plataforma e nunca consome a franquia de teste.
    if u.get("role") == "master":
        return
    access=_effective_access(u["app_user_id"])
    if access.get("effective_plan","trial")!="trial": return
    used=_trial_used_for_user(u["app_user_id"])
    if used >= TRIAL_VIDEO_LIMIT:
        raise HTTPException(402, detail={"code":"PLAN_REQUIRED","message":"Seus 3 vídeos gratuitos já foram utilizados. Escolha um plano para continuar.","trial_used":used,"trial_limit":TRIAL_VIDEO_LIMIT})

def _trial_context(request):
    user = _app_user(request)
    uid = user["app_user_id"]
    if user["role"] == "master" or _effective_access(uid).get("effective_plan") != "trial":
        return None
    channel = request.session.get("channel") or {}
    return str(channel.get("id") or f"user:{uid}"), uid, channel.get("title")


def _consume_trial(con, trial):
    channel, uid, title = trial
    result = con.execute("""INSERT INTO channels(channel_id,owner_user_id,title,trial_used,created_at)
                            VALUES(?,?,?,1,?) ON CONFLICT(channel_id) DO UPDATE SET
                            trial_used=channels.trial_used+1,title=COALESCE(excluded.title,channels.title)
                            WHERE channels.trial_used < ?""",
                         (channel, uid, title, _now_iso(), TRIAL_VIDEO_LIMIT))
    if result.rowcount != 1:
        raise HTTPException(402, "Este canal já utilizou os três vídeos gratuitos.")


class GuidedJobCreate(BaseModel):
    video_id: str
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)
    crop_x: float = Field(ge=0, le=1, default=0.5)
    crop_zoom: float = Field(ge=1, le=2.5, default=1.0)
    approval_mode: str = "manual"
    format: str = "short"
    creator_box: dict | None = None
    focus_sequence: list[dict] = Field(default_factory=list)
    layout_mode: str = "auto"
    overlay_text: str = Field(default="", max_length=140)
    overlay_position: str = "top"
    subtitle_text: str = Field(default="", max_length=250)
    auto_subtitles: list[dict] = Field(default_factory=list, max_length=800)
    brightness: float = Field(default=0, ge=-0.15, le=0.15)
    contrast: float = Field(default=1, ge=0.7, le=1.3)
    saturation: float = Field(default=1, ge=0, le=2)
    volume: float = Field(default=1, ge=0, le=2)
    mute_audio: bool = False
    post_title: str = Field(default="", max_length=100)
    post_description: str = Field(default="", max_length=5000)
    hashtags: str = Field(default="", max_length=500)
    cover_type: Literal["ai", "frame", "none"] = "none"
    target_platforms: list[str] = Field(default_factory=lambda: ["youtube"])

class GuidedPreviewCreate(BaseModel):
    video_id: str
    center_seconds: float = Field(ge=0)
    window_seconds: int = Field(ge=10, le=60, default=30)

class EditorTranscribeCreate(BaseModel):
    video_id: str
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)

class GuidedSuggestionCreate(BaseModel):
    video_id: str
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)
    quantity: int = Field(ge=1, le=5, default=3)

class JobEditCreate(BaseModel):
    subtitle_lines: list[str] = Field(default_factory=list)
    layout_mode: str = "auto"
    crop_x: float | None = Field(default=None, ge=0, le=1)
    crop_zoom: float | None = Field(default=None, ge=1, le=2.5)
    caption_preset: str = "clean"
    safe_zone: str = "all"

class JobCreate(BaseModel):
    video_id: str = ""
    video_url: str | None = None
    format: str = "short"
    min_seconds: int = Field(ge=10, le=1200, default=25)
    max_seconds: int = Field(ge=10, le=1200, default=55)
    quantity: int = Field(ge=1, le=20, default=5)
    focus: str = Field(default="melhores momentos", max_length=150)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    approval_mode: str = "manual"
    create_thumbnail: bool = True
    create_subtitles: bool = False
    cover_type: Literal["ai", "frame", "none"] | None = None
    source_mode: str = "youtube_auto"


class SourceSelection(BaseModel):
    source_mode: str = "youtube"


class PublicationCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    privacy_status: str = "public"
    publish_at: str | None = None
    made_for_kids: bool = False

class ApprovalDraftCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    privacy_status: Literal["public", "unlisted", "private"] = "private"
    made_for_kids: bool = False


class MultiPublicationCreate(PublicationCreate):
    platforms: list[str] = Field(default_factory=lambda: ["youtube"])
    tiktok_privacy: str = "SELF_ONLY"


def _owner_id(request: Request) -> str:
    user = request.session.get("user") or {}
    if isinstance(user, dict):
        return str(user.get("email") or user.get("sub") or user.get("name") or "").strip().lower()
    return str(user).strip().lower()

def _owned_job(request: Request, job_id: int) -> dict | None:
    with _db() as con:
        row = con.execute("SELECT data FROM clips WHERE id=? AND owner=?",
                          (job_id, _owner_id(request))).fetchone()
    return json.loads(row["data"]) if row else None


def _jobs_for(request):
    with _db() as con:
        rows = con.execute("SELECT data FROM clips WHERE owner=? ORDER BY id DESC",
                           (_owner_id(request),)).fetchall()
    jobs = [json.loads(row["data"]) for row in rows]
    if STORAGE_ENABLED:
        for job in jobs:
            info = storage_policy.file_info(_owner_id(request),CLIP_DIR / (job.get("clip_file") or f"clip-{job['id']}.mp4"))
            job["media_available"] = bool(info and info["state"]=="ready")
            job["media_expires_at"] = info["expires"] if info else None
            job["media_protected"] = protected(job)
    return jobs


def _save_job(job, con=None):
    if con is None:
        with _db() as connection:
            _save_job(job, connection)
        return
    con.execute("""INSERT INTO clips(id,owner,data) VALUES(?,?,?)
                   ON CONFLICT(id) DO UPDATE SET data=excluded.data WHERE clips.owner=excluded.owner""",
                (job["id"], job["owner_id"], json.dumps(job)))


def _client_config():
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI") or (f"{RENDER_URL}/auth/youtube/callback" if RENDER_URL else "http://127.0.0.1:8000/auth/youtube/callback")
    if not client_id or not client_secret:
        raise HTTPException(500, "Configure GOOGLE_CLIENT_ID e GOOGLE_CLIENT_SECRET.")
    return client_id, client_secret, redirect_uri


def _oauth_state_secret() -> bytes:
    return os.getenv("SESSION_SECRET", "dev-only-secret-change-me").encode("utf-8")


def _make_google_oauth_state(flow: str) -> str:
    payload = {
        "provider": "google",
        "flow": flow,
        "ts": int(time.time()),
        "nonce": secrets.token_urlsafe(12),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(_oauth_state_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{sig}"


def _read_google_oauth_state(state: str) -> str:
    try:
        encoded, sig = state.rsplit(".", 1)
        expected = hmac.new(_oauth_state_secret(), encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError("assinatura inválida")
        padded = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if payload.get("provider") != "google":
            raise ValueError("provider inválido")
        if abs(int(time.time()) - int(payload.get("ts", 0))) > 900:
            raise ValueError("state expirado")
        flow = str(payload.get("flow") or "")
        if flow not in {"login", "youtube"}:
            raise ValueError("flow inválido")
        return flow
    except Exception as exc:
        print(f"[oauth-google] state inválido: {exc}")
        raise HTTPException(400, "OAuth state inválido. Inicie a conexão com o YouTube novamente pelo Corta Pra Mim.")


def _google_auth_redirect(request: Request, flow: str, scope: str, prompt: str = "select_account"):
    client_id, _, redirect_uri = _client_config()
    state = _make_google_oauth_state(flow)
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
    return {"name":"Corta Pra Mim API","status":"ok","version":APP_VERSION,"environment":"render" if RENDER_URL else "local",
            "persistence":{"database":bool(DATABASE_URL),"media":bool(media.bucket),"required":REQUIRE_PERSISTENCE}}


@app.get("/api/status")
def status(request: Request):
    connected = bool(request.session.get("youtube_access_token"))
    scope_status = _youtube_scope_status(request) if connected else {"known": False, "captions_ready": None}
    return {
        "authenticated": bool(request.session.get("user")),
        "connected": connected,
        "mock": MOCK_YOUTUBE,
        "captions_scope_known": scope_status.get("known", False),
        "captions_scope_ready": scope_status.get("captions_ready"),
    }


@app.get("/api/me")
def me(request: Request):
    user = request.session.get("user")
    if not user:
        raise HTTPException(401, "Faça login com sua Conta Google.")
    app_user = _ensure_user(user)
    uid = app_user["app_user_id"]
    subscription = _effective_access(uid)
    if app_user.get("role") == "master":
        subscription = {**subscription, "display_plan": "Master", "display_status": "Ativo", "display_source": "Administrador"}
    return {**app_user, "subscription": subscription, "trial_used": 0 if app_user.get("role") == "master" else _trial_used_for_user(uid), "trial_limit": TRIAL_VIDEO_LIMIT}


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
    flow = _read_google_oauth_state(state)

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
    previous_email = (request.session.get("user") or {}).get("email")
    if previous_email and previous_email.lower() != (user.get("email") or "").lower():
        request.session.clear()
    request.session["user"] = _ensure_user(user)

    if flow == "youtube":
        request.session.pop("channel", None)
        request.session.pop("youtube_refresh_token", None)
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


def _youtube_scope_status(request: Request) -> dict:
    """Confere apenas se o token atual recebeu o scope necessário para captions.

    Não expõe token nem a lista completa de permissões ao frontend. Se o tokeninfo
    estiver temporariamente indisponível, devolve ``known=False`` e deixa a chamada
    real da API decidir.
    """
    token = request.session.get("youtube_access_token")
    if not token or token == "mock-token":
        return {"known": bool(token), "captions_ready": token == "mock-token"}
    try:
        r = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"access_token": token},
            timeout=12,
        )
        if not r.ok:
            return {"known": False, "captions_ready": None}
        scopes = set(str(r.json().get("scope") or "").split())
        return {
            "known": True,
            "captions_ready": YOUTUBE_CAPTIONS_SCOPE in scopes,
        }
    except requests.RequestException:
        return {"known": False, "captions_ready": None}


def _youtube_reconnect_error(message: str | None = None) -> HTTPException:
    return HTTPException(
        409,
        detail={
            "code": "YOUTUBE_RECONNECT_REQUIRED",
            "message": message or (
                "Sua conexão do YouTube foi criada antes da permissão de legendas. "
                "Reconecte o YouTube uma vez para liberar a leitura oficial das captions."
            ),
        },
    )


def _is_insufficient_scope_response(response: requests.Response) -> bool:
    if response.status_code != 403:
        return False
    text = (response.text or "").lower()
    if "access_token_scope_insufficient" in text or "insufficient authentication scopes" in text:
        return True
    try:
        payload = response.json()
    except Exception:
        return False
    stack = [payload]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                if key in {"reason", "status", "message"} and "scope" in str(value).lower():
                    return True
                stack.append(value)
        elif isinstance(item, list):
            stack.extend(item)
    return False


def _headers(request: Request):
    token = request.session.get("youtube_access_token")
    if not token:
        raise HTTPException(401, "YouTube não conectado.")
    return {"Authorization": f"Bearer {token}"}


def _job_clip_path(job: dict) -> Path:
    preview = job.get("preview_url") or ""
    name = job.get("clip_file") or Path(urlsplit(preview).path).name
    path = _media_get(CLIP_DIR / name,job["owner_id"]) if name else None
    if not path:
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
            timeout=(10, 120),
        )
    if not uploaded.ok:
        raise HTTPException(uploaded.status_code, f"Falha ao enviar o vídeo ao YouTube: {uploaded.text[:1000]}")
    return uploaded.json()



# --- TikTok + Instagram -----------------------------------------------------
def _oauth_callback(base_env: str, path: str) -> str:
    configured = os.getenv(base_env, "").strip()
    if configured:
        return configured
    if RENDER_URL:
        return f"{RENDER_URL}{path}"
    return f"http://127.0.0.1:8000{path}"

def _require_social_config(prefix: str) -> tuple[str, str]:
    client_id = os.getenv(f"{prefix}_CLIENT_KEY") or os.getenv(f"{prefix}_CLIENT_ID") or os.getenv(f"{prefix}_APP_ID")
    secret = os.getenv(f"{prefix}_CLIENT_SECRET") or os.getenv(f"{prefix}_APP_SECRET")
    if not client_id or not secret:
        raise HTTPException(503, f"Configure as credenciais de {prefix.title()} no .env/Render.")
    return client_id, secret

def _social_status(request: Request) -> dict:
    return {
        "tiktok": {"connected": bool(request.session.get("tiktok_access_token")), "username": request.session.get("tiktok_username")},
        "instagram": {"connected": bool(request.session.get("instagram_access_token")), "username": request.session.get("instagram_username")},
    }

@app.get("/api/social/health")
def social_health():
    """Diagnóstico seguro para confirmar que a versão com OAuth social está publicada.
    Nunca retorna secrets/tokens.
    """
    instagram_id = os.getenv("INSTAGRAM_CLIENT_ID") or os.getenv("INSTAGRAM_APP_ID")
    instagram_secret = os.getenv("INSTAGRAM_CLIENT_SECRET") or os.getenv("INSTAGRAM_APP_SECRET")
    tiktok_key = os.getenv("TIKTOK_CLIENT_KEY") or os.getenv("TIKTOK_CLIENT_ID")
    tiktok_secret = os.getenv("TIKTOK_CLIENT_SECRET")
    return {
        "version": "0.18.2-beta",
        "instagram": {
            "configured": bool(instagram_id and instagram_secret),
            "redirect_uri": _oauth_callback("INSTAGRAM_REDIRECT_URI", "/auth/instagram/callback"),
            "routes": ["/auth/instagram", "/auth/instagram/callback"],
        },
        "tiktok": {
            "configured": bool(tiktok_key and tiktok_secret),
            "redirect_uri": _oauth_callback("TIKTOK_REDIRECT_URI", "/auth/tiktok/callback"),
            "routes": ["/auth/tiktok", "/auth/tiktok/callback"],
        },
    }

@app.get("/api/social/status")
def social_status(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    return _social_status(request)

@app.get("/auth/tiktok")
@app.get("/auth/tiktok/", include_in_schema=False)
def tiktok_login(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/auth/google")
    client_key, _ = _require_social_config("TIKTOK")
    redirect_uri = _oauth_callback("TIKTOK_REDIRECT_URI", "/auth/tiktok/callback")
    state = secrets.token_urlsafe(24)
    request.session["tiktok_oauth_state"] = state
    params = {"client_key": client_key, "scope": "user.info.basic,video.publish,video.upload", "response_type": "code", "redirect_uri": redirect_uri, "state": state}
    return RedirectResponse(requests.Request("GET", "https://www.tiktok.com/v2/auth/authorize/", params=params).prepare().url)

@app.get("/auth/tiktok/callback")
@app.get("/auth/tiktok/callback/", include_in_schema=False)
def tiktok_callback(request: Request, code: str = "", state: str = ""):
    if not code or not state or state != request.session.pop("tiktok_oauth_state", None):
        raise HTTPException(400, "Retorno OAuth do TikTok inválido.")
    client_key, secret = _require_social_config("TIKTOK")
    redirect_uri = _oauth_callback("TIKTOK_REDIRECT_URI", "/auth/tiktok/callback")
    r = requests.post("https://open.tiktokapis.com/v2/oauth/token/", data={"client_key":client_key,"client_secret":secret,"code":code,"grant_type":"authorization_code","redirect_uri":redirect_uri}, timeout=30)
    data = r.json() if r.content else {}
    if not r.ok or not data.get("access_token"):
        raise HTTPException(502, f"TikTok não concluiu a conexão: {str(data)[:500]}")
    request.session["tiktok_access_token"] = data["access_token"]
    request.session["tiktok_refresh_token"] = data.get("refresh_token")
    request.session["tiktok_open_id"] = data.get("open_id")
    try:
        me=requests.get("https://open.tiktokapis.com/v2/user/info/",params={"fields":"open_id,display_name,username,avatar_url"},headers={"Authorization":f"Bearer {data['access_token']}"},timeout=20).json().get("data",{}).get("user",{})
        request.session["tiktok_username"] = me.get("username") or me.get("display_name")
    except Exception: pass
    return RedirectResponse(f"{FRONTEND_URL}/index.html?connected=tiktok")

@app.post("/auth/tiktok/disconnect")
def tiktok_disconnect(request: Request):
    for k in ("tiktok_access_token","tiktok_refresh_token","tiktok_open_id","tiktok_username"):
        request.session.pop(k,None)
    return {"ok":True}

@app.get("/api/tiktok/creator-info")
def tiktok_creator_info(request: Request):
    token=request.session.get("tiktok_access_token")
    if not token: raise HTTPException(401,"Conecte o TikTok.")
    r=requests.post("https://open.tiktokapis.com/v2/post/publish/creator_info/query/",headers={"Authorization":f"Bearer {token}","Content-Type":"application/json; charset=UTF-8"},json={},timeout=30)
    data=r.json() if r.content else {}
    if not r.ok or data.get("error",{}).get("code") not in (None,"ok"):
        raise HTTPException(502,f"TikTok recusou creator_info: {str(data)[:600]}")
    return data.get("data",{})

@app.get("/auth/instagram")
@app.get("/auth/instagram/", include_in_schema=False)
def instagram_login(request: Request):
    if not request.session.get("user"):
        return RedirectResponse("/auth/google")
    app_id, _ = _require_social_config("INSTAGRAM")
    redirect_uri=_oauth_callback("INSTAGRAM_REDIRECT_URI","/auth/instagram/callback")
    state=secrets.token_urlsafe(24); request.session["instagram_oauth_state"]=state
    params={"force_reauth":"true","client_id":app_id,"redirect_uri":redirect_uri,"response_type":"code","scope":"instagram_business_basic,instagram_business_content_publish","state":state}
    return RedirectResponse(requests.Request("GET","https://www.instagram.com/oauth/authorize",params=params).prepare().url)

@app.get("/auth/instagram/callback")
@app.get("/auth/instagram/callback/", include_in_schema=False)
def instagram_callback(request: Request, code: str = "", state: str = ""):
    if not code or not state or state != request.session.pop("instagram_oauth_state",None):
        raise HTTPException(400,"Retorno OAuth do Instagram inválido.")
    app_id, secret=_require_social_config("INSTAGRAM")
    redirect_uri=_oauth_callback("INSTAGRAM_REDIRECT_URI","/auth/instagram/callback")
    r=requests.post("https://api.instagram.com/oauth/access_token",data={"client_id":app_id,"client_secret":secret,"grant_type":"authorization_code","redirect_uri":redirect_uri,"code":code},timeout=30)
    data=r.json() if r.content else {}
    if not r.ok or not data.get("access_token"):
        raise HTTPException(502,f"Instagram não concluiu a conexão: {str(data)[:500]}")
    token=data["access_token"]
    # Troca pelo token de longa duração quando disponível.
    lr=requests.get("https://graph.instagram.com/access_token",params={"grant_type":"ig_exchange_token","client_secret":secret,"access_token":token},timeout=30)
    if lr.ok and lr.json().get("access_token"): token=lr.json()["access_token"]
    request.session["instagram_access_token"]=token
    request.session["instagram_user_id"]=str(data.get("user_id") or "")
    try:
        me=requests.get("https://graph.instagram.com/me",params={"fields":"user_id,username,account_type","access_token":token},timeout=20).json()
        request.session["instagram_user_id"]=str(me.get("user_id") or me.get("id") or request.session.get("instagram_user_id") or "")
        request.session["instagram_username"]=me.get("username")
    except Exception: pass
    return RedirectResponse(f"{FRONTEND_URL}/index.html?connected=instagram")

@app.post("/auth/instagram/disconnect")
def instagram_disconnect(request: Request):
    for k in ("instagram_access_token","instagram_user_id","instagram_username"):
        request.session.pop(k,None)
    return {"ok":True}

def _tiktok_publish(request: Request, clip_path: Path, caption: str, privacy: str="SELF_ONLY") -> dict:
    token=request.session.get("tiktok_access_token")
    if not token: raise HTTPException(401,"Conecte o TikTok antes de publicar.")
    creator=requests.post("https://open.tiktokapis.com/v2/post/publish/creator_info/query/",headers={"Authorization":f"Bearer {token}","Content-Type":"application/json; charset=UTF-8"},json={},timeout=30).json()
    options=creator.get("data",{}).get("privacy_level_options") or ["SELF_ONLY"]
    if privacy not in options: privacy="SELF_ONLY" if "SELF_ONLY" in options else options[0]
    size=clip_path.stat().st_size; chunk=10*1024*1024
    if size <= 64*1024*1024: chunk=size; count=1
    else: count=math.ceil(size/chunk)
    payload={"post_info":{"title":caption[:2200],"privacy_level":privacy,"disable_duet":False,"disable_comment":False,"disable_stitch":False},"source_info":{"source":"FILE_UPLOAD","video_size":size,"chunk_size":chunk,"total_chunk_count":count}}
    r=requests.post("https://open.tiktokapis.com/v2/post/publish/video/init/",headers={"Authorization":f"Bearer {token}","Content-Type":"application/json; charset=UTF-8"},json=payload,timeout=40)
    data=r.json() if r.content else {}; err=data.get("error",{})
    if not r.ok or err.get("code") not in (None,"ok"): raise HTTPException(502,f"TikTok recusou a publicação: {str(data)[:700]}")
    upload_url=data.get("data",{}).get("upload_url"); publish_id=data.get("data",{}).get("publish_id")
    if not upload_url: raise HTTPException(502,"TikTok não retornou URL de upload.")
    with clip_path.open("rb") as f:
        start=0
        while start<size:
            blob=f.read(min(chunk,size-start)); end=start+len(blob)-1
            up=requests.put(upload_url,data=blob,headers={"Content-Type":"video/mp4","Content-Length":str(len(blob)),"Content-Range":f"bytes {start}-{end}/{size}"},timeout=180)
            if not up.ok: raise HTTPException(502,f"Falha no upload ao TikTok: {up.text[:500]}")
            start=end+1
    return {"publish_id":publish_id,"privacy_level":privacy,"status":"PROCESSING"}

def _instagram_publish(request: Request, job: dict, caption: str) -> dict:
    token=request.session.get("instagram_access_token"); uid=request.session.get("instagram_user_id")
    if not token or not uid: raise HTTPException(401,"Conecte o Instagram antes de publicar.")
    if not RENDER_URL or SESSION_SECRET == "dev-only-secret-change-me":
        raise HTTPException(409, "A publicação no Instagram precisa de uma URL HTTPS e SESSION_SECRET configurado.")
    filename = _job_clip_path(job).name
    expires = int(time.time()) + 900
    signature = _publication_signature(job["id"], filename, expires)
    video_url = f"{RENDER_URL}/api/publications/media/{job['id']}/{filename}?expires={expires}&signature={signature}"
    r=requests.post(f"https://graph.instagram.com/{uid}/media",data={"media_type":"REELS","video_url":video_url,"caption":caption[:2200],"share_to_feed":"true","access_token":token},timeout=40)
    data=r.json() if r.content else {}
    if not r.ok or not data.get("id"): raise HTTPException(502,f"Instagram recusou o Reel: {str(data)[:700]}")
    creation_id=data["id"]
    # A Meta processa o vídeo de forma assíncrona. Aguarda um período curto antes do media_publish.
    status="IN_PROGRESS"
    for _ in range(12):
        time.sleep(2)
        st=requests.get(f"https://graph.instagram.com/{creation_id}",params={"fields":"status_code,status","access_token":token},timeout=20)
        sd=st.json() if st.content else {}; status=sd.get("status_code") or status
        if status=="FINISHED": break
        if status in {"ERROR","EXPIRED"}: raise HTTPException(502,f"Instagram não processou o Reel: {str(sd)[:500]}")
    if status!="FINISHED": raise HTTPException(504,"Instagram ainda está processando o Reel. Tente publicar novamente em instantes.")
    pub=requests.post(f"https://graph.instagram.com/{uid}/media_publish",data={"creation_id":creation_id,"access_token":token},timeout=40)
    pd=pub.json() if pub.content else {}
    if not pub.ok or not pd.get("id"): raise HTTPException(502,f"Instagram não concluiu a publicação: {str(pd)[:700]}")
    return {"media_id":pd["id"],"status":"PUBLISHED"}

@app.post("/api/meta/deauthorize")
def meta_deauthorize():
    return {"url": f"{FRONTEND_URL}/data-deletion", "confirmation_code": secrets.token_urlsafe(12)}

@app.post("/api/meta/data-deletion")
def meta_data_deletion():
    return {"url": f"{FRONTEND_URL}/data-deletion", "confirmation_code": secrets.token_urlsafe(12)}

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
    request.session["channel"] = {"id": x.get("id"), "title": x["snippet"]["title"]}
    u = _app_user(request)
    with _db() as con:
        con.execute("""INSERT INTO channels(channel_id,owner_user_id,title,trial_used,created_at)
                       VALUES(?,?,?,?,?) ON CONFLICT(channel_id) DO NOTHING""",
                    (x.get("id"), u["app_user_id"], x["snippet"]["title"], 0, _now_iso()))
    return {
        "id": x.get("id"),
        "title": x["snippet"]["title"],
        "thumbnail": x["snippet"].get("thumbnails",{}).get("default",{}).get("url"),
        "subscriberCount": x["statistics"].get("subscriberCount","—"),
        "videoCount": x["statistics"].get("videoCount","—"),
        "viewCount": x["statistics"].get("viewCount","—"),
    }


@app.get("/api/videos")
def videos(request: Request):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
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
    # Archived broadcasts may appear in uploads even when not in the current
    # liveBroadcasts page. Enrich the same batch using one official lookup.
    if out:
        try:
            detail = requests.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "snippet,liveStreamingDetails,contentDetails",
                        "id": ",".join(v["id"] for v in out)},
                headers=_headers(request), timeout=20,
            )
            if detail.ok:
                by_id = {v.get("id"): v for v in detail.json().get("items", [])}
                for item in out:
                    info = by_id.get(item["id"], {})
                    if info.get("liveStreamingDetails") or info.get("snippet", {}).get("liveBroadcastContent") in {"live", "upcoming"}:
                        item["kind"] = "live"
        except requests.RequestException:
            pass  # The upload playlist is still useful if enrichment fails.
    return out


@app.get("/api/lives")
def lives(request: Request):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
    token = request.session.get("youtube_access_token")
    if MOCK_YOUTUBE and token == "mock-token":
        return [v for v in MOCK_VIDEOS if v["kind"] == "live"]
    r = requests.get(
        "https://www.googleapis.com/youtube/v3/liveBroadcasts",
        params={"part":"id,snippet,status","mine":"true","maxResults":50},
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


@app.post("/api/sources/upload")
async def upload_standalone_source(request: Request, file: UploadFile = File(...)):
    return await _save_uploaded_source(request, "local_" + uuid.uuid4().hex, file)


_join_lock = threading.Lock()


@app.post("/api/sources/join")
async def join_standalone_sources(request: Request, files: list[UploadFile] = File(...)):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login para juntar seus vídeos.")
    if not 2 <= len(files) <= MAX_JOIN_FILES:
        raise HTTPException(422, "Selecione de 2 a 5 vídeos.")
    if not _join_lock.acquire(blocking=False):
        raise HTTPException(429, "Já estamos juntando vídeos. Tente novamente em instantes.")
    video_id = "local_" + uuid.uuid4().hex
    target = SOURCE_DIR / f"upload-{uuid.uuid4().hex}.mp4"
    reservation = "upload-"+uuid.uuid4().hex
    original = target
    try:
        await run_in_threadpool(storage_policy.reserve_upload,reservation,_owner_id(request),MAX_JOIN_BYTES)
        with tempfile.TemporaryDirectory(prefix="cpm-join-", dir=SOURCE_DIR) as folder:
            paths = []
            total = 0
            for i, file in enumerate(files):
                path = Path(folder) / f"input-{i}{_safe_source_extension(file.filename)}"
                await _stream_source_upload(file, path)
                total += path.stat().st_size
                if total > MAX_JOIN_BYTES:
                    raise HTTPException(413, "Os vídeos juntos devem ter até 150 MB.")
                paths.append(path)
            result = Path(folder) / "joined.mp4"
            try:
                duration = await run_in_threadpool(join_videos, paths, result)
            except (ValueError, KeyError, TypeError) as exc:
                raise HTTPException(422, str(exc) if isinstance(exc, ValueError) else "Vídeo inválido.") from exc
            except (subprocess.SubprocessError, OSError) as exc:
                raise HTTPException(422, "Não foi possível juntar os vídeos. Verifique os arquivos.") from exc
            result.replace(target)
        target = await run_in_threadpool(storage_policy.save,target,_owner_id(request),reservation,None,True)
        with _db() as con:
            con.execute("INSERT INTO sources(owner,video_id,filename) VALUES(?,?,?)",
                        (_owner_id(request), video_id, target.name))
    except Exception:
        original.unlink(missing_ok=True)
        raise
    finally:
        _join_lock.release()
        await run_in_threadpool(storage_policy.release,reservation)
        for file in files:
            await file.close()
    return {"ok": True, "video_id": video_id, "source_mode": "upload",
            "source_url": f"/media/sources/{target.name}", "duration_seconds": round(duration, 2),
            "filename": "Vídeos unidos.mp4", "expires_at": _storage_expiry(_owner_id(request),target)}


async def _save_uploaded_source(request, video_id, file):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login para enviar seu vídeo.")
    ext = _safe_source_extension(file.filename)
    target = SOURCE_DIR / f"upload-{uuid.uuid4().hex}{ext}"
    reservation = "upload-"+uuid.uuid4().hex
    original = target
    try:
        await run_in_threadpool(storage_policy.reserve_upload,reservation,_owner_id(request),min(file.size if file.size is not None else MAX_SOURCE_UPLOAD_BYTES,MAX_SOURCE_UPLOAD_BYTES))
        await _stream_source_upload(file, target)
        duration = await run_in_threadpool(_duration_seconds, target)
        target = await run_in_threadpool(storage_policy.save,target,_owner_id(request),reservation,None,True)
        with _db() as con:
            con.execute("""INSERT INTO sources(owner,video_id,filename) VALUES(?,?,?)
                           ON CONFLICT(owner,video_id) DO UPDATE SET filename=excluded.filename""",
                        (_owner_id(request), video_id, target.name))
    except Exception:
        original.unlink(missing_ok=True)
        raise
    finally:
        await file.close()
        await run_in_threadpool(storage_policy.release,reservation)
    return {"ok": True, "video_id": video_id, "source_mode": "upload",
            "source_url": f"/media/sources/{target.name}", "duration_seconds": round(duration, 2),
            "filename": file.filename, "expires_at": _storage_expiry(_owner_id(request),target)}


async def _stream_source_upload(file: UploadFile, target: Path):
    size = 0
    try:
        with target.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_SOURCE_UPLOAD_BYTES:
                    raise HTTPException(413, f"Arquivo maior que o limite de {MAX_SOURCE_UPLOAD_BYTES // (1024*1024)} MB.")
                out.write(chunk)
        if size < 10000:
            raise HTTPException(422, "O arquivo de vídeo está vazio ou incompleto.")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        await file.close()


def _source_path(request, video_id):
    with _db() as con:
        row = con.execute("SELECT filename FROM sources WHERE owner=? AND video_id=?",
                          (_owner_id(request), video_id)).fetchone()
    if row:
        return SOURCE_DIR / row["filename"]
    if re.fullmatch(r"local_[a-f0-9]{32}", video_id):
        owner_file = SOURCE_DIR / f"{video_id}.owner"
        if owner_file.is_file() and owner_file.read_text() == hashlib.sha256(_owner_id(request).encode()).hexdigest():
            return next(SOURCE_DIR.glob(f"{video_id}.upload.*"), None)
    return None


def _uploaded_source(request, video_id):
    path = _source_path(request, video_id)
    return _media_get(path,_owner_id(request)) if path else None


def _require_source(request, video_id):
    source = _uploaded_source(request, video_id)
    if not source:
        raise HTTPException(409, detail={
            "code": "SOURCE_UPLOAD_REQUIRED",
            "message": "Envie o MP4 ou MOV original para processar este vídeo.",
        })
    return source


def _safe_source_extension(filename: str | None) -> str:
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_SOURCE_EXTENSIONS:
        raise HTTPException(422, "Formato não suportado. Envie MP4, MOV, M4V, WEBM ou MKV.")
    return ext


def _youtube_metadata(video_id, request):
    video_id = _youtube_video_id(video_id)
    params = {"part": "snippet,contentDetails", "id": video_id}
    endpoint = "https://www.googleapis.com/youtube/v3/videos"
    token = request.session.get("youtube_access_token")
    if MOCK_YOUTUBE and token == "mock-token":
        item = next((v for v in MOCK_VIDEOS if v["id"] == video_id), None)
        if not item:
            raise HTTPException(404, "Vídeo de demonstração indisponível.")
        return {"title": item["title"], "duration_seconds": None, "owned_channel": True, "thumbnail": item["thumbnail"]}
    response = None
    if token and token != "mock-token":
        response = requests.get(endpoint, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=15)
        if response.status_code == 401 and (token := _refresh_youtube_token(request)):
            response = requests.get(endpoint, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=15)
    if not token:
        raise HTTPException(401, "Conecte seu canal do YouTube antes de selecionar um vídeo.")
    if response is None or response.status_code == 401:
        raise HTTPException(401, "Reconecte seu canal do YouTube.")
    if not response.ok:
        raise HTTPException(502, "Não foi possível consultar o vídeo no YouTube. Tente novamente.")
    items = response.json().get("items", [])
    if not items:
        raise HTTPException(404, "Vídeo indisponível no canal conectado.")
    video = items[0]
    snippet = video.get("snippet", {})
    duration = video.get("contentDetails", {}).get("duration", "")
    match = re.fullmatch(r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", duration)
    seconds = sum(int(value or 0) * factor for value, factor in zip(match.groups(), (86400, 3600, 60, 1))) if match else None
    channel_id = (request.session.get("channel") or {}).get("id")
    if not channel_id and token and token != "mock-token":
        channels = requests.get("https://www.googleapis.com/youtube/v3/channels",
                                params={"mine": "true", "part": "id"},
                                headers={"Authorization": f"Bearer {token}"}, timeout=15)
        if channels.ok:
            ids = {item.get("id") for item in channels.json().get("items", [])}
            if snippet.get("channelId") in ids:
                channel_id = snippet["channelId"]
    # The video lookup can succeed for public videos from other channels.
    owned = bool(channel_id and snippet.get("channelId") == channel_id)
    if not owned:
        raise HTTPException(403, "Selecione apenas vídeos e lives do canal conectado.")
    return {"title": snippet.get("title"), "duration_seconds": seconds, "owned_channel": owned,
            "thumbnail": snippet.get("thumbnails", {}).get("high", {}).get("url")}


def _run_ffmpeg(command, *, timeout, cwd=None):
    threads = str(max(1, min(4, int(os.getenv("FFMPEG_THREADS", "1")))))
    command = [command[0], "-nostdin", "-hide_banner", "-loglevel", "error",
               "-filter_threads", threads, "-filter_complex_threads", threads, "-threads", threads,
               *command[1:-1], "-threads", threads, command[-1]]
    try:
        return subprocess.run(command, cwd=cwd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout, check=True)
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "O FFmpeg atingiu o tempo limite. Tente um trecho menor.") from exc
    except subprocess.CalledProcessError as exc:
        print(f"[ffmpeg] {exc.stderr[-1000:]}")
        raise HTTPException(422, "O FFmpeg não conseguiu processar o arquivo ou intervalo selecionado.") from exc


def _duration_seconds(path: Path) -> float:
    try:
        result = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
            "-of", "json", str(path)
        ], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True, timeout=15)
        info = json.loads(result.stdout)
        duration = float(info["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0 or not any(
            stream["codec_type"] == "video" for stream in info.get("streams", [])
        ):
            raise ValueError("no playable video")
        return duration
    except (subprocess.SubprocessError, ValueError, KeyError) as exc:
        raise HTTPException(422, "Não consegui ler um vídeo válido neste arquivo.") from exc


def _clock(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:06.3f}"


def _vtt_time_seconds(value: str) -> float:
    value = (value or "").strip().replace(",", ".")
    parts = value.split(":")
    try:
        if len(parts) == 3:
            h, m, sec = parts
            return float(h) * 3600 + float(m) * 60 + float(sec)
        if len(parts) == 2:
            m, sec = parts
            return float(m) * 60 + float(sec)
    except ValueError:
        pass
    return 0.0


def _clean_vtt_caption_line(raw: str) -> str:
    """Remove marcações técnicas do WebVTT/YouTube sem alterar a fala."""
    raw = html.unescape(str(raw or ""))
    raw = re.sub(r"<\d{2}:\d{2}:\d{2}\.\d{3}>", "", raw)
    raw = re.sub(r"<[^>]+>", "", raw)
    # O YouTube usa >> para indicar troca de falante; isso não deve ser queimado no vídeo.
    raw = re.sub(r"(?:^|\s)>>\s*", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def _collapse_vtt_caption_lines(raw_lines: list[str]) -> str:
    """Auto-legendas do YouTube costumam repetir/crescer a mesma frase dentro do cue."""
    cleaned: list[str] = []
    for raw in raw_lines:
        text = _clean_vtt_caption_line(raw)
        if not text:
            continue
        if cleaned and text == cleaned[-1]:
            continue
        # Em captions rolantes, a linha seguinte frequentemente contém a anterior inteira.
        if cleaned and cleaned[-1].lower() in text.lower():
            cleaned[-1] = text
            continue
        if cleaned and text.lower() in cleaned[-1].lower():
            continue
        cleaned.append(text)
    # Evita "frase / frase / frase" no mesmo cue. Mantém blocos distintos quando existirem.
    return " ".join(cleaned).strip()


def _parse_vtt_subtitles(path: Path) -> list[dict]:
    """Lê WebVTT do YouTube, limpa entidades/>> e reduz repetições das auto-legendas."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    result: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "-->" not in line:
            i += 1
            continue
        left, right = line.split("-->", 1)
        start = _vtt_time_seconds(left.strip().split()[0])
        end = _vtt_time_seconds(right.strip().split()[0])
        i += 1
        raw_lines: list[str] = []
        while i < len(lines) and lines[i].strip():
            raw_lines.append(lines[i].strip())
            i += 1
        text = _collapse_vtt_caption_lines(raw_lines)
        text = re.sub(r"\s+", " ", text).strip()
        if text and end > start:
            if result and start <= result[-1]["end"] + 0.35:
                prev = result[-1]["text"]
                # Cues consecutivos idênticos são apenas repetição da auto-legenda.
                if text == prev:
                    result[-1]["end"] = max(result[-1]["end"], end)
                    i += 1
                    continue
            result.append({"start": start, "end": end, "text": text[:220]})
        i += 1
    return result


def _youtube_captions_api(request: Request, video_id: str) -> list[dict]:
    """Baixa uma faixa de legenda pela YouTube Data API para vídeos do canal conectado.

    Evita depender do scraping do youtube.com no Render, onde datacenters podem receber
    429/403. Requer o scope youtube.force-ssl e permissão do usuário sobre o vídeo.
    """
    token = request.session.get("youtube_access_token")
    if not token or token == "mock-token":
        return []

    scope_status = _youtube_scope_status(request)
    if scope_status.get("known") and scope_status.get("captions_ready") is False:
        raise _youtube_reconnect_error()

    def api_get(url: str, *, params: dict | None = None):
        nonlocal token
        r = requests.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=30)
        if r.status_code == 401:
            refreshed = _refresh_youtube_token(request)
            if refreshed:
                token = refreshed
                r = requests.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=30)
        return r

    try:
        listed = api_get(
            "https://www.googleapis.com/youtube/v3/captions",
            params={"part": "snippet", "videoId": video_id},
        )
        if not listed.ok:
            print(f"[captions-api] list {video_id}: HTTP {listed.status_code} {listed.text[:500]}")
            if _is_insufficient_scope_response(listed):
                raise _youtube_reconnect_error()
            return []
        items = listed.json().get("items") or []
        if not items:
            print(f"[captions-api] Nenhuma faixa disponível para {video_id}.")
            return []

        def rank(item: dict):
            sn = item.get("snippet") or {}
            lang = str(sn.get("language") or "").lower()
            lang_rank = 0 if lang in {"pt-br", "pt"} else (1 if lang.startswith("pt") else (2 if lang.startswith("en") else 3))
            # Preferimos uma faixa publicável/normal; ASR continua aceito como fallback.
            asr_rank = 1 if str(sn.get("trackKind") or "").upper() == "ASR" else 0
            return (lang_rank, asr_rank)

        for item in sorted(items, key=rank)[:3]:
            caption_id = item.get("id")
            if not caption_id:
                continue
            downloaded = api_get(
                f"https://www.googleapis.com/youtube/v3/captions/{caption_id}",
                params={"tfmt": "vtt"},
            )
            if not downloaded.ok:
                print(f"[captions-api] download {caption_id}: HTTP {downloaded.status_code} {downloaded.text[:500]}")
                if _is_insufficient_scope_response(downloaded):
                    raise _youtube_reconnect_error()
                continue
            if len(downloaded.content) > 5_000_000:
                continue
            with tempfile.NamedTemporaryFile(suffix=".vtt") as temp:
                temp.write(downloaded.content)
                temp.flush()
                parsed = _parse_vtt_subtitles(Path(temp.name))
            if parsed:
                print(f"[captions-api] Legenda oficial obtida para {video_id}: {len(parsed)} segmentos.")
                return parsed
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[captions-api] Falha para {video_id}: {exc}")
    return []


def _openai_transcribe_interval(
    source: Path,
    start: float = 0.0,
    duration: float | None = None,
    model_override: str | None = None,
    strict: bool = False,
) -> list[dict]:
    """Transcreve um intervalo. strict=True expõe falhas ao endpoint interativo do editor."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        if strict:
            raise HTTPException(503, "OPENAI_API_KEY não está configurada no Render.")
        return []
    if not source.exists():
        if strict:
            raise HTTPException(404, "O arquivo de vídeo não está disponível para transcrição.")
        return []

    stamp = hashlib.sha1(
        f"{source}:{start}:{duration}:{source.stat().st_mtime_ns}".encode()
    ).hexdigest()[:14]
    audio_path = SOURCE_DIR / f"transcribe-{stamp}.mp3"
    cmd = ["ffmpeg", "-y"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(source)]
    if duration is not None and duration > 0:
        cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(audio_path)]

    try:
        proc = _run_ffmpeg(cmd, timeout=120)
        if proc.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size < 1000:
            detail = (proc.stderr or proc.stdout or "FFmpeg não gerou o áudio.")[-900:]
            print(f"[transcribe] FFmpeg falhou: {detail}")
            if strict:
                raise HTTPException(500, "Não consegui extrair o áudio do trecho com FFmpeg: " + detail)
            return []

        model = model_override or "whisper-1"
        if audio_path.stat().st_size > 25 * 1024 * 1024:
            if strict:
                raise HTTPException(413, "O áudio preparado excede o limite de 25 MB da API OpenAI.")
            return []

        with audio_path.open("rb") as fh:
            files = {"file": (audio_path.name, fh, "audio/mpeg")}
            data = {
                "model": model,
                "response_format": "verbose_json",
                "timestamp_granularities[]": "segment",
            }
            language = os.getenv("TRANSCRIBE_LANGUAGE", "").strip()
            if language:
                data["language"] = language
            r = requests.post(
                "https://api.openai.com/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files=files,
                data=data,
                timeout=(10, 120),
            )
        if not r.ok:
            try:
                error_payload = r.json().get("error", {})
                detail = str(error_payload.get("message") or r.text[:700])
            except Exception:
                detail = r.text[:700]
            print(f"[transcribe] OpenAI HTTP {r.status_code}: {detail}")
            if strict:
                raise HTTPException(
                    502,
                    f"A API da OpenAI recusou a transcrição (HTTP {r.status_code}): {detail[:600]}"
                )
            return []

        payload = r.json()
        segments = payload.get("segments") or []
        out = []
        for seg in segments:
            try:
                a, b = float(seg.get("start", 0)), float(seg.get("end", 0))
            except (TypeError, ValueError):
                continue
            text = re.sub(r"\s+", " ", str(seg.get("text") or "")).strip()
            if text and b > a:
                out.append({"start": a, "end": b, "text": text[:220]})
        if not out and strict:
            transcript_text = str(payload.get("text") or "").strip()
            if transcript_text:
                raise HTTPException(502, "A OpenAI devolveu texto, mas não os timestamps dos segmentos.")
            raise HTTPException(422, "A OpenAI não identificou fala audível nesse trecho. Escolha um intervalo com voz e tente novamente.")
        if out:
            print(f"[transcribe] Trecho transcrito pela OpenAI: {len(out)} segmentos.")
        return out
    except HTTPException:
        raise
    except requests.Timeout:
        if strict:
            raise HTTPException(504, "A API da OpenAI demorou demais para responder à transcrição.")
        print("[transcribe] Timeout na API da OpenAI.")
        return []
    except Exception as exc:
        print(f"[transcribe] Falha: {exc}")
        if strict:
            raise HTTPException(502, f"Falha ao gerar legendas: {str(exc)[:500]}")
        return []
    finally:
        try:
            audio_path.unlink(missing_ok=True)
        except OSError:
            pass



def _subtitles_for_interval(subtitles: list[dict], start: float, end: float) -> list[dict]:
    selected = []
    for item in subtitles or []:
        try:
            a = float(item.get("start", 0))
            b = float(item.get("end", 0))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(a) or not math.isfinite(b) or b <= a or b <= start or a >= end:
            continue
        selected.append({"start": max(start, a), "end": min(end, b), "text": str(item.get("text") or "").strip()})
    return selected


def _absolute_clip_subtitles(subtitles: list[dict] | None, original_start: float, clip_seconds: float) -> list[dict]:
    """Converte timestamps relativos ao corte em timestamps absolutos do vídeo original."""
    result = []
    for item in subtitles or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start", 0))
            end = float(item.get("end", 0))
        except (TypeError, ValueError):
            continue
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        start = max(0.0, start)
        end = min(float(clip_seconds), end)
        if not text or end <= start:
            continue
        result.append({
            "start": round(float(original_start) + start, 3),
            "end": round(float(original_start) + end, 3),
            "text": text[:220],
        })
    return result


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours}:{minutes:02d}:{secs:05.2f}"


def _wrap_caption_text(text: str, max_chars: int = 30, max_lines: int = 2) -> str:
    """Quebra legenda em linhas curtas para permanecer centralizada dentro do 9:16."""
    words = re.sub(r"\s+", " ", str(text or "")).strip().split()
    if not words:
        return ""
    lines: list[str] = []
    current: list[str] = []
    for word in words:
        candidate = " ".join(current + [word])
        if not current or len(candidate) <= max_chars:
            current.append(word)
            continue
        lines.append(" ".join(current))
        current = [word]
        if len(lines) >= max_lines - 1:
            break
    if current and len(lines) < max_lines:
        used = sum(len(line.split()) for line in lines)
        remaining = words[used:]
        last: list[str] = []
        for word in remaining:
            candidate = " ".join(last + [word])
            if last and len(candidate) > max_chars:
                break
            last.append(word)
        if last:
            lines.append(" ".join(last))
    return r"\N".join(lines[:max_lines])


def _write_ass_subtitles(job_id: int, subtitles: list[dict] | None, clip_start: float, clip_seconds: float, caption_preset: str = "clean", safe_zone: str = "all", overlay_text: str = "", overlay_position: str = "top") -> Path | None:
    if not subtitles and not str(overlay_text or "").strip():
        return None
    events = []
    clip_end = clip_start + clip_seconds
    for item in subtitles or []:
        abs_start = _seconds(item.get("start"))
        abs_end = _seconds(item.get("end"))
        text = str(item.get("text") or "").strip()
        if not text or abs_end <= abs_start:
            continue
        # O Gemini devolve timestamps absolutos do vídeo. Aqui convertemos para o tempo do Short.
        if abs_end <= clip_start or abs_start >= clip_end:
            continue
        rel_start = max(0.0, abs_start - clip_start)
        rel_end = min(clip_seconds, abs_end - clip_start)
        if rel_end <= rel_start:
            continue
        clean = text.replace("\n", " ").replace("\r", " ").replace("{", "(").replace("}", ")")
        clean = _wrap_caption_text(clean, 34, 2)
        events.append(f"Dialogue: 0,{_ass_time(rel_start)},{_ass_time(rel_end)},Default,,0,0,0,,{clean}")
    title = re.sub(r"\s+", " ", str(overlay_text or "")).strip()
    if title:
        title = re.sub(r"[{}\\\\]", "", title).replace(",", "，")
        title = _wrap_caption_text(title, 26, 2)
        align = {"top": r"\an8", "center": r"\an5", "bottom": r"\an2"}.get(overlay_position, r"\an8")
        title_tag = "{" + align + r"\fs68\bord3\shad1" + "}"
        events.append("Dialogue: 1," + _ass_time(0) + "," + _ass_time(clip_seconds) + ",Default,,0,0,0,," + title_tag + title)
    if not events:
        return None
    path = CLIP_DIR / f"clip-{job_id}.ass"
    presets={
        "clean": (48, "&H00FFFFFF", "&H00000000", 2, 250),
        "creator": (54, "&H00FFFFFF", "&H00202020", 3, 300),
        "gaming": (56, "&H0000FF88", "&H00000000", 3, 330),
        "impact": (62, "&H00FFFFFF", "&H00000000", 4, 360),
    }
    fontsize,primary,outline,outline_w,margin_v=presets.get(caption_preset,presets["clean"])
    # Zona conservadora que evita controles/legendas das três plataformas verticais.
    if safe_zone == "all": margin_v=max(margin_v,330)
    ass = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Default,Arial,{fontsize},{primary},&H000000FF,{outline},&H78000000,-1,0,0,0,100,100,0,0,3,{outline_w},0,2,110,110,{margin_v},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
""" + "\n".join(events) + "\n"
    path.write_text(ass, encoding="utf-8-sig")
    return path


def _make_clip(
    source: Path, job_id: int, start: float, seconds: float,
    crop_x: float | None = None, output_format: str = "short", crop_zoom: float = 1.0,
    subtitles: list[dict] | None = None, focus_sequence: list[dict] | None = None,
    creator_crop_x: float | None = None, creator_box: dict | None = None,
    layout_mode: str = "auto", caption_preset: str = "clean", safe_zone: str = "all",
    overlay_text: str = "", overlay_position: str = "top",
    brightness: float = 0, contrast: float = 1, saturation: float = 1,
    volume: float = 1, mute_audio: bool = False,
) -> Path:
    output = CLIP_DIR / f"clip-{job_id}.mp4"
    temporary = CLIP_DIR / f".render-{job_id}.mp4"
    hd = os.getenv("CPM_OUTPUT_1080P", "").lower() == "true"
    short_width, short_height = (1080, 1920) if hd else (720, 1280)
    width, height = {
        "horizontal": (short_height, short_width), "square": (short_width, short_width),
        "portrait": (short_width, short_width * 5 // 4), "short": (short_width, short_height),
    }[output_format]
    zoom_w, zoom_h = (2 * math.ceil(size * crop_zoom / 2) for size in (width, height))
    ass_path = _write_ass_subtitles(job_id, subtitles, start, seconds, caption_preset, safe_zone, overlay_text, overlay_position)
    action_x = max(0.08, min(0.92, float(crop_x if crop_x is not None else 0.5)))
    action_x = (action_x - 0.08) / 0.84
    crop_zoom = max(1.0, min(2.5, float(crop_zoom or 1.0)))
    brightness = max(-0.15, min(0.15, float(brightness)))
    contrast = max(0.7, min(1.3, float(contrast)))
    saturation = max(0.0, min(2.0, float(saturation)))
    volume = max(0.0, min(2.0, float(volume)))
    grade = f"eq=brightness={brightness:.4f}:contrast={contrast:.4f}:saturation={saturation:.4f}"

    if output_format == "horizontal":
        base = f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2"
    elif output_format in {"square", "portrait"}:
        base = (f"scale={zoom_w}:{zoom_h}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                f"crop={width}:{height}:(iw-{width})*{action_x:.4f}:(ih-{height})/2")
    else:
        gameplay_segments = []
        creator_segments = []
        for item in (focus_sequence or []):
            if not isinstance(item, dict):
                continue
            try:
                a = max(0.0, float(item.get("start", 0)))
                b = min(float(seconds), float(item.get("end", seconds)))
            except (TypeError, ValueError):
                continue
            if b <= a:
                continue
            focus = str(item.get("focus") or "").lower()
            if any(k in focus for k in ("creator", "youtuber", "face", "reaction", "streamer")):
                creator_segments.append((a, b))
            elif any(k in focus for k in ("game", "action", "jogo", "gameplay")):
                try:
                    pos = max(0.08, min(0.92, float(item.get("crop_x", action_x))))
                except (TypeError, ValueError):
                    pos = action_x
                gameplay_segments.append((a, b, pos))
        expr = f"{action_x:.4f}"
        for a, b, pos in reversed(gameplay_segments):
            expr = f"if(between(t\\,{a:.3f}\\,{b:.3f})\\,{pos:.4f}\\,{expr})"
        base = (f"scale={zoom_w}:{zoom_h}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                f"crop={width}:{height}:(iw-{width})*({expr}):(ih-{height})/2")

    base = f"fps=fps=30:round=near,setsar=1,{base}"
    force_pip = layout_mode == "gameplay_creator"
    show_pip = output_format == "short" and (force_pip or bool(creator_segments))
    if show_pip:
        box = creator_box if isinstance(creator_box, dict) else {}
        try:
            bx = max(0.0, min(0.95, float(box.get("x", 0.70))))
            by = max(0.0, min(0.90, float(box.get("y", 0.02))))
            bw = max(0.12, min(0.50, float(box.get("w", 0.28))))
            bh = max(0.12, min(0.55, float(box.get("h", 0.34))))
        except (TypeError, ValueError):
            bx, by, bw, bh = 0.70, 0.02, 0.28, 0.34
        if bx + bw > 1: bx = max(0.0, 1 - bw)
        if by + bh > 1: by = max(0.0, 1 - bh)
        enable = "1" if force_pip else "+".join([f"between(t\\,{a:.3f}\\,{b:.3f})" for a, b in creator_segments]) or "0"
        fc = (
            f"[0:v]split=2[base][face];"
            f"[base]{base}[bg];"
            f"[face]crop=iw*{bw:.4f}:ih*{bh:.4f}:iw*{bx:.4f}:ih*{by:.4f},scale={width * 2 // 5}:-2[pip];"
            f"[bg][pip]overlay=W-w-{width // 30}:{height // 27}:enable={enable},{grade}[graded]"
        )
        out_label = "graded"
        if ass_path:
            fc += f";[graded]ass={ass_path.name}[vout]"
            out_label = "vout"
        cmd = ["ffmpeg", "-y", "-ss", str(round(start, 2)), "-i", str(source), "-t", str(round(seconds, 2)),
               "-filter_complex", fc, "-map", f"[{out_label}]", "-map", "0:a?", "-c:v", "libx264",
               "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(output)]
    else:
        vf = f"{base},{grade}"
        if ass_path:
            vf = f"{vf},ass={ass_path.name}"
        cmd = ["ffmpeg", "-y", "-ss", str(round(start, 2)), "-i", str(source), "-t", str(round(seconds, 2)),
               "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-movflags", "+faststart", str(output)]

    cmd.pop()
    if mute_audio or volume <= 0:
        cmd.append("-an")
    else:
        cmd.extend(["-af", f"volume={volume:.3f}"])
    cmd.append(str(temporary))

    try:
        _run_ffmpeg(cmd, cwd=str(CLIP_DIR), timeout=min(1200, max(60, int(seconds * 4))))
        if not temporary.is_file() or temporary.stat().st_size < 1000:
            raise HTTPException(422, "O arquivo do corte não foi gerado corretamente.")
        temporary.replace(output)
        _persist_render_output(output)
    finally:
        temporary.unlink(missing_ok=True)
        if ass_path:
            ass_path.unlink(missing_ok=True)
    return output


@app.post("/api/editor/source/{video_id}/use-youtube")
def use_youtube_source(video_id: str, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    video_id = _youtube_video_id(video_id)
    _youtube_metadata(video_id, request)
    request.session[f"source_mode:{video_id}"] = "youtube"
    return {"ok": True, "video_id": video_id, "source_mode": "youtube"}


@app.post("/api/editor/source/{video_id}/upload")
async def upload_editor_source(video_id: str, request: Request, file: UploadFile = File(...)):
    video_id = _youtube_video_id(video_id)
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
    await run_in_threadpool(_youtube_metadata, video_id, request)
    source = await _save_uploaded_source(request, video_id, file)
    request.session.pop(f"source_mode:{video_id}", None)
    return source


@app.get("/api/editor/source/{video_id}")
def prepare_editor_source(video_id: str, request: Request):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
    metadata = None
    if not video_id.startswith("local_"):
        video_id = _youtube_video_id(video_id)
        metadata = _youtube_metadata(video_id, request)
    source = None if request.session.get(f"source_mode:{video_id}") == "youtube" else _uploaded_source(request, video_id)
    if source:
        return {"video_id": video_id, "duration_seconds": round(_duration_seconds(source), 2),
                "source_url": f"/media/sources/{source.name}", "source_mode": "upload"}
    if video_id.startswith("local_"):
        _require_source(request, video_id)
    video_id = _youtube_video_id(video_id)
    return {**metadata, "video_id": video_id,
            "source_url": None, "embed_url": f"https://www.youtube.com/embed/{video_id}",
            "source_mode": "youtube_link"}


def transcribe_editor_clip(body, request):
    if not 0 < body.end_seconds - body.start_seconds <= 600:
        raise HTTPException(422, "Selecione um intervalo de até 10 minutos para as legendas.")
    source = _require_source(request, body.video_id)
    duration = min(_duration_seconds(source), body.end_seconds) - body.start_seconds
    if duration <= 0:
        raise HTTPException(422, "O intervalo escolhido está fora da duração do vídeo.")
    processing.progress(35, "Gerando legendas sincronizadas")
    segments = _openai_transcribe_interval(source, body.start_seconds, duration, model_override="whisper-1", strict=True)
    return {"segments": _subtitles_for_interval(segments, 0, duration),
            "duration_seconds": round(duration, 3), "model": "whisper-1"}


def create_guided_preview(body, request):
    source = _require_source(request, _youtube_video_id(body.video_id) if not body.video_id.startswith("local_") else body.video_id)
    start = max(0.0, float(body.center_seconds) - body.window_seconds / 2)
    end = min(start + body.window_seconds, _duration_seconds(source))
    if start >= end:
        raise HTTPException(422, "A janela está fora do vídeo.")
    return {"preview_url": f"/media/sources/{source.name}", "start_seconds": round(start, 2), "end_seconds": round(end, 2), "preview_offset": 0}


def create_guided_job(body: GuidedJobCreate, request: Request):
    if body.format not in {"short", "horizontal", "square", "portrait"}:
        raise HTTPException(422, "Formato inválido.")
    source = _require_source(request, body.video_id)
    start = body.start_seconds
    end = min(body.end_seconds, _duration_seconds(source))
    max_seconds = 180 if body.format == "short" else 600
    if not 0 < end - start <= max_seconds:
        raise HTTPException(422, f"Selecione um intervalo válido de até {max_seconds} segundos.")
    abs_subs = _absolute_clip_subtitles(body.auto_subtitles, start, end-start)
    if not abs_subs and body.subtitle_text.strip():
        abs_subs = [{"start": start, "end": end, "text": body.subtitle_text.strip()}]
    job_id = _clip_id(0)
    processing.progress(45, "Renderizando corte manual")
    clip = _make_clip(
        source, job_id, start, end-start, body.crop_x if body.format != "horizontal" else None,
        body.format, crop_zoom=body.crop_zoom, subtitles=abs_subs, focus_sequence=body.focus_sequence,
        creator_box=body.creator_box, layout_mode=body.layout_mode,
        overlay_text=body.overlay_text, overlay_position=body.overlay_position,
        brightness=body.brightness, contrast=body.contrast, saturation=body.saturation,
        volume=body.volume, mute_audio=body.mute_audio,
    )
    elapsed = max(1, round(end-start))
    duration_label = f"{elapsed//60}min {elapsed%60:02d}s" if elapsed >= 60 else f"{elapsed}s"
    format_label = {"short": "9:16", "horizontal": "16:9", "square": "1:1", "portrait": "4:5"}.get(body.format, "9:16")
    job = {
        "id": job_id, "owner_id": _owner_id(request), "source": body.video_id, "type": "Video" if body.format == "horizontal" else "Short",
        "title": f"Corte manual {format_label}", "duration": duration_label,
        "start_seconds": start, "end_seconds": end,
        "score": None, "status": "Pronto para aprovação",
        "preview_url": f"/media/clips/clip-{job_id}.mp4",
        "settings": body.model_dump(), "source_mode": "guided_upload", "source_file": source.name,
        "crop_x": body.crop_x if body.format == "short" else None,
        "crop_zoom": body.crop_zoom if body.format != "horizontal" else 1.0,
        "creator_box": body.creator_box if body.format == "short" else None,
        "focus_sequence": body.focus_sequence if body.format == "short" else [],
        "layout_mode": body.layout_mode if body.format == "short" else "auto",
        "subtitles": abs_subs,
        "subtitles_burned": bool(abs_subs),
        "format": body.format, "publication": None,
        "overlay_text": body.overlay_text, "overlay_position": body.overlay_position,
        "subtitle_text": body.subtitle_text,
        "brightness": body.brightness, "contrast": body.contrast, "saturation": body.saturation,
        "volume": body.volume, "mute_audio": body.mute_audio,
        "post_title": body.post_title.strip(), "post_description": body.post_description.strip(),
        "hashtags": body.hashtags.strip(),
        "target_platforms": [p for p in dict.fromkeys(body.target_platforms) if p in {"youtube","instagram","tiktok"}] or ["youtube"],
    }
    _attach_cover(job, clip, body.cover_type)
    return {"created": [job]}


def _youtube_video_id(value: str) -> str:
    text = (value or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
        return text
    raise HTTPException(422, "Links diretos foram descontinuados. Selecione um vídeo do seu canal conectado.")


def _youtube_public_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"

def _resolve_job_video(body: JobCreate) -> tuple[str, str]:
    if body.video_url:
        raise HTTPException(422, "Links diretos foram descontinuados. Use a biblioteca do seu canal.")
    video_id = _youtube_video_id(body.video_id)
    return video_id, _youtube_public_url(video_id)

def _seconds(value):
    if isinstance(value, (int, float)): return float(value)
    text = str(value or "0").strip()
    if text.replace(".", "", 1).isdigit(): return float(text)
    try:
        nums = [float(x) for x in text.split(":")]
        if len(nums) == 3: return nums[0]*3600 + nums[1]*60 + nums[2]
        if len(nums) == 2: return nums[0]*60 + nums[1]
    except ValueError: pass
    return 0.0

def _extract_json(text: str):
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"): text = text[4:].strip()
    try: return json.loads(text)
    except Exception:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start: return json.loads(text[start:end+1])
        raise HTTPException(502, "A IA respondeu em um formato inesperado.")


def _openai_response_text(data: dict) -> str:
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    texts = []
    for item in data.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict) and content.get("type") in {"output_text", "text"}:
                text = content.get("text")
                if isinstance(text, str):
                    texts.append(text)
    return "\n".join(texts).strip()


def _openai_post(payload: dict, timeout: int = 180) -> dict:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise HTTPException(503, "Configure OPENAI_API_KEY para ativar a IA da OpenAI no Corta Pra Mim.")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    last = None
    for attempt, delay in enumerate((1, 3, 7), start=1):
        try:
            r = requests.post("https://api.openai.com/v1/responses", headers=headers, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            last = f"Falha de conexão com a OpenAI: {exc}"
            if attempt < 3:
                time.sleep(delay)
                continue
            raise HTTPException(502, last)
        if r.ok:
            return r.json()
        try:
            err = r.json().get("error", {})
            message = err.get("message") or r.text[:700]
            code = err.get("code") or err.get("type") or ""
        except Exception:
            message, code = r.text[:700], ""
        low = f"{message} {code}".lower()
        if r.status_code == 429 or "quota" in low or "billing" in low or "insufficient_quota" in low:
            raise HTTPException(429, "A OpenAI ficou sem crédito/cota para esta análise. Confira Uso e Cobrança na plataforma da OpenAI.")
        if r.status_code in {500, 502, 503, 504} and attempt < 3:
            last = message
            time.sleep(delay)
            continue
        raise HTTPException(502 if r.status_code >= 500 else r.status_code, f"OpenAI: {message}")
    raise HTTPException(502, f"OpenAI: {last or 'falha inesperada'}")


def _caption_transcript_lines(subtitles: list[dict]) -> list[str]:
    lines = []
    last_text = None
    for item in subtitles or []:
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text or text == last_text:
            continue
        start = float(item.get("start") or 0)
        end = float(item.get("end") or start)
        lines.append(f"[{_clock(start)}-{_clock(end)}] {text}")
        last_text = text
    return lines


def _chunk_transcript(lines: list[str], max_chars: int = 120000) -> list[str]:
    chunks, current, size = [], [], 0
    for line in lines:
        extra = len(line) + 1
        if current and size + extra > max_chars:
            chunks.append("\n".join(current))
            current, size = [], 0
        current.append(line)
        size += extra
    if current:
        chunks.append("\n".join(current))
    return chunks


def _text_candidates(body: JobCreate, subtitles: list[dict]) -> list[dict]:
    lines = _caption_transcript_lines(subtitles)
    if not lines:
        return []
    chunks = _chunk_transcript(lines, max_chars=45_000)

    target = min(20, max(body.quantity * 3, 8))
    keywords = ", ".join(word[:100] for word in body.keywords) if body.keywords else "nenhuma obrigatória"
    all_candidates = []
    per_chunk = min(20, max(4, math.ceil(target / len(chunks)) + 3))
    for idx, transcript in enumerate(chunks):
        prompt = (
            f"Você é o primeiro filtro editorial do Corta Pra Mim. Analise esta PARTE de uma transcrição com timestamps de um vídeo/live e escolha até {per_chunk} candidatos realmente fortes.\n"
            f"Objetivo do usuário: {body.focus}. Palavras-chave: {keywords}. Formato: {body.format}. Duração de cada candidato: {body.min_seconds} a {body.max_seconds} segundos.\n"
            "Priorize acontecimento real, reação forte, humor, surpresa, discussão, informação marcante, mudança de situação ou jogada. Penalize abertura, espera, silêncio, pedidos de like, leitura de chat sem contexto e fala genérica. O corte precisa funcionar sozinho e ter começo, acontecimento e fechamento.\n"
            f"Você está na parte {idx+1} de {len(chunks)}. Use SOMENTE timestamps existentes na transcrição.\n"
            'Retorne SOMENTE JSON válido: {"highlights":[{"start":"HH:MM:SS","end":"HH:MM:SS","score":90,"title":"título curto","reason":"por que vale o corte","caption":"resumo curto"}]}.\n\n'
            "TRANSCRIÇÃO:\n" + transcript
        )
        response_text = _editorial_response(prompt)
        try:
            parsed = _extract_json(response_text)
        except Exception:
            continue
        items = parsed.get("highlights") if isinstance(parsed, dict) else None
        for h in items if isinstance(items, list) else []:
            if not isinstance(h, dict):
                continue
            a, b = _seconds(h.get("start")), _seconds(h.get("end"))
            try:
                score = max(0, min(100, int(h.get("score") or 0)))
            except (TypeError, ValueError, OverflowError):
                score = 0
            if not math.isfinite(a) or not math.isfinite(b) or b <= a:
                continue
            dur = b-a
            if dur < max(6, body.min_seconds-3) or dur > body.max_seconds+5:
                continue
            all_candidates.append({
                "start": a, "end": b,
                "score": score,
                "title": str(h.get("title") or "Candidato editorial")[:100],
                "reason": str(h.get("reason") or "")[:500],
                "caption": str(h.get("caption") or "")[:1000],
            })
    all_candidates.sort(key=lambda h: h["score"], reverse=True)
    return all_candidates


def _editorial_response(prompt):
    openai_key = os.getenv("OPENAI_API_KEY")
    gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    providers = ["openai", "gemini"]
    if os.getenv("AI_PROVIDER", "").lower() == "gemini":
        providers.reverse()
    failures = []
    for provider in providers:
        try:
            if provider == "openai" and openai_key:
                configured = os.getenv("OPENAI_TEXT_MODEL", "gpt-4.1-mini")
                for model in dict.fromkeys((configured, "gpt-4.1-mini")):
                    try:
                        data = _openai_post({"model": model, "input": prompt,
                                             "text": {"format": {"type": "json_object"}},
                                             "max_output_tokens": 4000}, timeout=100)
                        return _openai_response_text(data)
                    except HTTPException as exc:
                        if exc.status_code not in {400, 404, 422} or model == "gpt-4.1-mini":
                            raise
            if provider == "gemini" and gemini_key:
                model = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
                if not re.fullmatch(r"[A-Za-z0-9._-]+", model):
                    raise HTTPException(503, "Modelo Gemini inválido.")
                response = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": gemini_key},
                    json={"contents": [{"parts": [{"text": prompt}]}],
                          "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 4000}},
                    timeout=(10, 100))
                response.raise_for_status()
                return "".join(part.get("text", "") for part in response.json()["candidates"][0]["content"]["parts"]
                               if not part.get("thought"))
        except (HTTPException, requests.RequestException, KeyError, IndexError, ValueError) as exc:
            if isinstance(exc, HTTPException):
                failures.append(f"{provider}: {exc.detail}")
            elif isinstance(exc, requests.HTTPError):
                failures.append(f"{provider}: HTTP {exc.response.status_code}")
            else:
                failures.append(f"{provider}: resposta indisponível")
    if failures:
        raise HTTPException(502, "A análise editorial falhou. " + " · ".join(failures))
    raise HTTPException(503, "Configure OPENAI_API_KEY ou GEMINI_API_KEY para análise editorial.")


def edit_job(job_id: int, body: JobEditCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401,"Faça login.")
    job=_owned_job(request,job_id)
    if not job: raise HTTPException(404,"Corte não encontrado.")
    if job.get("format", "short") != "short":
        raise HTTPException(422, "Editor de aprovação disponível para cortes no formato 9:16.")
    if job.get("publication") or job.get("status") == "Descartado" or (STORAGE_ENABLED and protected(job)):
        raise HTTPException(409, "Este corte não pode mais ser editado.")
    lines=[re.sub(r"\s+"," ",str(x)).strip()[:160] for x in body.subtitle_lines if str(x).strip()]
    subs=list(job.get("subtitles") or [])
    if lines:
        if subs:
            for i,item in enumerate(subs):
                if i < len(lines): item["text"]=lines[i]
            subs=subs[:max(len(lines),1)]
        else:
            total=max(1.0,float(job.get("end_seconds",0))-float(job.get("start_seconds",0)))
            step=total/len(lines)
            base=float(job.get("start_seconds",0))
            subs=[{"start":base+i*step,"end":base+min(total,(i+1)*step),"text":line} for i,line in enumerate(lines)]
    elif body.subtitle_lines == []:
        subs=[]
    job["subtitles"]=subs; job["subtitles_burned"]=bool(subs)
    if body.crop_x is not None: job["crop_x"]=body.crop_x
    if body.crop_zoom is not None: job["crop_zoom"]=body.crop_zoom
    if body.layout_mode in {"auto","gameplay","gameplay_creator"}: job["layout_mode"]=body.layout_mode
    if body.caption_preset in {"clean","creator","gaming","impact"}: job["caption_preset"]=body.caption_preset
    if body.safe_zone in {"all","youtube","instagram","tiktok"}: job["safe_zone"]=body.safe_zone
    start=float(job.get("start_seconds",0)); end=float(job.get("end_seconds",start+1)); duration=max(1.0,end-start)
    video_id=str(job.get("source") or "")
    section = _media_get(SOURCE_DIR / job["source_file"],_owner_id(request)) if job.get("source_file") else _require_source(request, video_id)
    if not section:
        raise HTTPException(409, "O arquivo original deste corte expirou.")
    focus = [] if job.get("layout_mode") == "gameplay" else job.get("focus_sequence", [])
    variant_id = _clip_id(0)
    _make_clip(section, variant_id, start, duration, crop_x=job.get("crop_x", 0.5),
               output_format="short", crop_zoom=job.get("crop_zoom", 1.0), subtitles=subs, focus_sequence=focus,
               creator_crop_x=job.get("creator_crop_x"), creator_box=job.get("creator_box"),
               layout_mode=job.get("layout_mode", "auto"), caption_preset=job.get("caption_preset", "clean"),
               safe_zone=job.get("safe_zone", "all"), overlay_text=job.get("overlay_text", ""),
               overlay_position=job.get("overlay_position", "top"), brightness=job.get("brightness", 0),
               contrast=job.get("contrast", 1), saturation=job.get("saturation", 1),
               volume=job.get("volume", 1), mute_audio=job.get("mute_audio", False))
    job["clip_file"] = f"clip-{variant_id}.mp4"
    job["preview_url"]=f"/media/clips/{job_id}/{job['clip_file']}"
    return job

@app.get("/api/jobs")
def list_jobs(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    return _jobs_for(request)


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    job = _owned_job(request, job_id)
    if not job:
        raise HTTPException(404, "Corte não encontrado.")
    clip_path = _job_clip_path(job)
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "-", str(job.get("title") or "corte")).strip("-")[:60] or "corte"
    return FileResponse(path=str(clip_path), media_type="video/mp4", filename=f"corta-pra-mim-{safe_title}.mp4")




def _clip_id(index):
    # Leave five bits for the clip index and remain within JS safe integers.
    return (int(current_task.get()[:12], 16) << 5) + index


def _attach_cover(job, clip, kind):
    job["cover_type"] = kind
    if kind == "none":
        return
    output = CLIP_DIR / f"cover-{job['id']}.jpg"
    try:
        if kind == "frame":
            _run_ffmpeg(["ffmpeg", "-y", "-ss", str(min(1.0, _duration_seconds(clip) / 2)), "-i", str(clip), "-frames:v", "1", str(output)], timeout=30)
        else:
            key = os.getenv("OPENAI_API_KEY")
            if not key:
                raise RuntimeError("Configure OPENAI_API_KEY para capas com IA.")
            response = requests.post("https://api.openai.com/v1/images/generations",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-1"),
                      "size": "1024x1536" if job["format"] in {"short", "portrait"} else "1536x1024" if job["format"] == "horizontal" else "1024x1024",
                      "quality": "low", "output_format": "jpeg",
                      "prompt": "Crie uma capa editorial em português, legível e fiel ao contexto, sem inventar pessoas ou eventos. "
                                f"Título: {job['title'][:100]}. Contexto: {job.get('caption', '')[:500]}."},
                timeout=(10, 120))
            response.raise_for_status()
            image = base64.b64decode(response.json()["data"][0]["b64_json"], validate=True)
            if not image.startswith(b"\xff\xd8") or len(image) > 8_000_000:
                raise ValueError("Formato ou tamanho de capa inválido.")
            output.write_bytes(image)
        _persist_render_output(output)
        job["cover_url"] = f"/media/clips/{output.name}"
    except Exception as exc:
        log.warning("Falha na capa do corte %s (%s)", job["id"], type(exc).__name__)
        output.unlink(missing_ok=True)
        job["cover_warning"] = "A capa solicitada falhou. O corte está disponível para revisão."


def _has_audio(source):
    result = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                             "stream=index", "-of", "csv=p=0", str(source)],
                            capture_output=True, text=True, timeout=15, check=True)
    return bool(result.stdout.strip())


def _transcript_for_upload(source, duration):
    if not _has_audio(source):
        return []
    if not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "Configure OPENAI_API_KEY para transcrever o áudio do arquivo enviado.")
    if duration > int(os.getenv("CPM_MAX_AI_MINUTES", "240")) * 60:
        raise HTTPException(422, "Vídeo longo demais para análise automática. Divida o original em partes menores.")
    transcript = []
    for offset in range(0, math.ceil(duration), 240):
        segments = _openai_transcribe_interval(source, offset, min(240, duration-offset))
        transcript.extend({**segment, "start": segment["start"]+offset, "end": segment["end"]+offset}
                          for segment in segments)
        processing.progress(10 + int(30 * min(duration, offset+240)/duration), "Transcrevendo o áudio para análise")
    return transcript


def _visual_windows(body, duration, lower=0.0):
    """Bounded, valid candidate windows. No model can invent an out-of-range timestamp."""
    span = duration - lower
    if span < body.min_seconds:
        return []
    length = min(span, body.max_seconds, max(body.min_seconds, min(35, (body.min_seconds + body.max_seconds) / 2, span/body.quantity)))
    # At most six windows (18 images) per analysis, even for very long streams.
    count = min(6, max(1, math.ceil((span-length) / max(1, length/2)) + 1))
    return [{"id": i+1, "start": lower + (span-length)*i/max(1, count-1),
             "end": min(duration, lower + (span-length)*i/max(1, count-1)+length)}
            for i in range(count)]


def _visual_highlights(body, source, subtitles, duration, lower=0.0):
    windows = _visual_windows(body, duration, lower)
    if not windows:
        raise HTTPException(422, "O vídeo é mais curto que a duração mínima do corte. Reduza a duração mínima.")
    if not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "Configure OPENAI_API_KEY para analisar imagens do vídeo.")
    processing.progress(46, "Analisando imagens do vídeo para encontrar momentos interessantes")
    prompt = (
        "Você é editor de vídeos do Corta Pra Mim. Avalie as janelas candidatas pelas imagens amostradas "
        "em ordem temporal e pelas falas disponíveis. Não é o vídeo completo: não invente ações, falas ou resultados. "
        "Priorize mudanças visuais, jogadas, momentos de humor, surpresa ou cenas representativas. "
        "Se não houver grandes acontecimentos, escolha a melhor janela disponível como sugestão para revisão, "
        "sem afirmar que é viral. Escolha somente IDs de janelas fornecidas, sem sobreposição. "
        f"Objetivo: {body.focus}. Palavras-chave: {', '.join(w[:100] for w in body.keywords)}. "
        f"Escolha pelo menos uma e até {body.quantity} janelas. Retorne JSON com highlights, contendo id numérico, score (0-100), "
        "title, reason e caption em português. Descreva apenas o que as amostras sustentam."
    )
    content = [{"type": "input_text", "text": prompt}]
    considered = {}
    with tempfile.TemporaryDirectory(prefix="cpm-frames-") as temp:
        frame = Path(temp) / "sample.jpg"
        for window in windows:
            a, b = window["start"], window["end"]
            samples = []
            for fraction in (0.12, 0.5, 0.88):
                timestamp = a+(b-a)*fraction
                frame.unlink(missing_ok=True)
                try:
                    _run_ffmpeg(["ffmpeg", "-y", "-ss", f"{timestamp:.3f}", "-i", str(source),
                                 "-an", "-vf", "scale=512:512:force_original_aspect_ratio=decrease",
                                 "-frames:v", "1", "-q:v", "5", str(frame)], timeout=10)
                    data = frame.read_bytes()
                    if data.startswith(b"\xff\xd8") and len(data) <= 500_000:
                        samples.extend([
                            {"type": "input_text", "text": f"Imagem em {timestamp:.2f}s"},
                            {"type": "input_image", "image_url": "data:image/jpeg;base64,"+base64.b64encode(data).decode("ascii"),
                             "detail": "low"},
                        ])
                except (HTTPException, OSError):
                    log.warning("Não foi possível extrair uma imagem para análise editorial")
            if not samples:
                continue
            considered[window["id"]] = window
            words = " ".join(str(item.get("text", "")) for item in subtitles
                             if item["start"] < b and item["end"] > a)[:1500]
            content.append({"type": "input_text", "text": f"Janela {window['id']}: {a:.2f}–{b:.2f}s. Falas: {words or 'indisponíveis'}"})
            content.extend(samples)
    if not considered:
        raise HTTPException(422, "Não consegui extrair imagens do vídeo para a análise visual.")
    processing.progress(51, "A IA está escolhendo os melhores intervalos das imagens amostradas")
    # Use the existing vision-capable model, independently of the configured text-only provider.
    # Constrain the provider to valid candidate IDs, using strict structured output.
    fields = {"id": {"type": "integer", "enum": list(considered)},
              "score": {"type": "integer"}, "title": {"type": "string"},
              "reason": {"type": "string"}, "caption": {"type": "string"}}
    schema = {"type": "object", "properties": {"highlights": {"type": "array", "minItems": 1,
              "maxItems": min(body.quantity, len(considered)), "items": {
                  "type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}}},
              "required": ["highlights"], "additionalProperties": False}
    data = _openai_post({"model": os.getenv("OPENAI_VISION_MODEL", "gpt-4.1-mini"),
                         "input": [{"role": "user", "content": content}],
                         "text": {"format": {"type": "json_schema", "name": "cpm_visual_selection",
                                             "schema": schema, "strict": True}},
                         "max_output_tokens": 1800, "store": False}, timeout=100)
    if data.get("status") == "incomplete":
        raise HTTPException(502, "A análise visual retornou uma resposta incompleta. Tente novamente.")
    if any(part.get("type") == "refusal" for message in data.get("output", []) if isinstance(message, dict)
           for part in message.get("content", []) if isinstance(part, dict)):
        raise HTTPException(422, "A IA não pôde analisar estas imagens. Use o editor manual.")
    try:
        parsed = _extract_json(_openai_response_text(data))
        items = parsed.get("highlights", []) if isinstance(parsed, dict) else []
    except (ValueError, HTTPException):
        items = []
    selected = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        chosen = item.get("id")
        if isinstance(chosen, str) and re.fullmatch(r"[1-6]", chosen):
            chosen = int(chosen)
        if type(chosen) != int or chosen not in considered:
            continue
        window = considered[chosen]
        # Score is a model opinion, not a performance prediction.
        try:
            score = max(0, min(100, int(item.get("score", 0))))
        except (ValueError, TypeError, OverflowError):
            score = 0
        selected.append({"start": window["start"], "end": window["end"], "score": score,
                         "title": str(item.get("title") or "Sugestão visual")[:100],
                         "reason": ("Análise visual por amostragem: " + str(item.get("reason") or "sugestão para revisar"))[:500],
                         "caption": str(item.get("caption") or "")[:1000], "analysis_method": "visual_samples"})
    result = []
    for item in sorted(selected, key=lambda h: h["score"], reverse=True):
        if any(item["start"] < other["end"] and item["end"] > other["start"] for other in result):
            continue
        result.append(item)
        if len(result) >= body.quantity:
            break
    if not result:
        log.warning("Resposta visual sem ID válido: janelas=%s itens=%s status=%s", len(considered), len(items) if isinstance(items, list) else 0, data.get("status"))
        raise HTTPException(422, "A IA não selecionou uma janela visual válida. Tente outro intervalo ou corte manual.")
    return result


def _editorial_highlights(body, subtitles, duration, source=None, lower=0.0):
    if body.min_seconds > duration-lower:
        raise HTTPException(422, "O intervalo é mais curto que a duração mínima do corte. Reduza a duração mínima.")
    if source and "gameplay" in body.focus.lower() and os.getenv("OPENAI_API_KEY"):
        return _visual_highlights(body, source, subtitles, duration, lower)
    starts = sorted({item["start"] for item in subtitles if lower <= item["start"] < duration})
    ends = sorted({item["end"] for item in subtitles if lower < item["end"] <= duration})
    selected = []
    candidates = _text_candidates(body, subtitles) if starts and ends else []
    for item in candidates:
        a, b = item["start"], item["end"]
        if not math.isfinite(a) or not math.isfinite(b) or not lower <= a < b <= duration + 1:
            continue
        start = min(starts, key=lambda value: abs(value-a))
        end = min(ends, key=lambda value: abs(value-b))
        # Prefer phrase boundaries. If snapping alone invalidates the duration,
        # retain the model's nearby, valid boundaries rather than rejecting it.
        if abs(start-a) > 3 or abs(end-b) > 3:
            continue
        if not body.min_seconds <= end-start <= body.max_seconds:
            start, end = a, min(b, duration)
            if not body.min_seconds <= end-start <= body.max_seconds:
                continue
        if any(start < other["end"] and end > other["start"] for other in selected):
            continue
        selected.append({**item, "start": start, "end": end, "analysis_method": "transcript"})
        if len(selected) == body.quantity:
            break
    if selected:
        return selected
    if source:
        log.info("Nenhum candidato textual válido; iniciando análise visual por amostragem")
        return _visual_highlights(body, source, subtitles, duration, lower)
    raise HTTPException(409, detail={"code": "SOURCE_UPLOAD_REQUIRED", "message": "Nenhum trecho válido nas legendas. Envie o arquivo original para análise visual."})


def create_job(body, request):
    _assert_can_process(request)
    if (body.min_seconds > body.max_seconds or body.format not in {"short", "horizontal"}
            or body.format == "short" and body.max_seconds > 180):
        raise HTTPException(422, "Confira o formato e as durações mínima e máxima.")
    video_id, youtube_url = ((body.video_id, None) if body.video_id.startswith("local_") else _resolve_job_video(body))
    source = _uploaded_source(request, video_id)
    duration = _duration_seconds(source) if source else None
    meta = {}
    subtitles = []
    caption_warning = None
    if youtube_url:
        processing.progress(8, "Consultando o YouTube")
        meta = _youtube_metadata(video_id, request)
        try:
            # Captions identify editorial moments. Their timestamps are only reused when
            # the uploaded original matches the video's runtime closely.
            official_duration = meta.get("duration_seconds")
            if meta.get("owned_channel") and (source is None or official_duration and abs(official_duration-duration) <= 2):
                subtitles = _youtube_captions_api(request, video_id)
        except (HTTPException, requests.RequestException) as exc:
            if isinstance(exc, HTTPException) and isinstance(exc.detail, dict):
                caption_warning = exc.detail.get("message")
    if not source and not subtitles:
        _require_source(request, video_id)

    signature = [body.min_seconds, body.max_seconds, body.quantity, body.format, body.focus, body.keywords, "editorial-v3"]
    with _db() as con:
        cached = con.execute("SELECT data FROM analyses WHERE owner=? AND video_id=? AND updated>?",
                             (_owner_id(request), video_id, time.time()-7*86400)).fetchone()
    saved = json.loads(cached["data"]) if cached else None
    name = source.name if source else None
    if (saved and saved["signature"] == signature
            and (saved.get("source_file") == name or
                 source and not saved.get("source_file") and abs(saved["duration"]-duration) <= 2)
            and (not source or all(item["end"] <= duration for item in saved["highlights"]))):
        highlights = saved["highlights"]
    else:
        if source and not subtitles:
            subtitles = _transcript_for_upload(source, duration)
        duration = duration or meta.get("duration_seconds") or max(item["end"] for item in subtitles)
        if duration > int(os.getenv("CPM_MAX_AI_MINUTES", "240")) * 60:
            raise HTTPException(422, "Vídeo longo demais para análise automática. Divida o original em partes menores.")
        processing.progress(43, "Selecionando trechos com começo, contexto e conclusão")
        highlights = _editorial_highlights(body, subtitles, duration, source)
        with _db() as con:
            con.execute("""INSERT INTO analyses(owner,video_id,data,updated) VALUES(?,?,?,?)
                           ON CONFLICT(owner,video_id) DO UPDATE SET data=excluded.data,updated=excluded.updated""",
                        (_owner_id(request), video_id, json.dumps({"signature": signature,
                         "highlights": highlights, "duration": duration, "source_file": name}), time.time()))
    if not source:
        raise HTTPException(409, detail={"code": "SOURCE_UPLOAD_REQUIRED", "ai_analyzed": True,
            "message": "A IA encontrou trechos nas legendas oficiais. Envie o arquivo original para renderizar os cortes."})

    jobs = []
    cover_type = body.cover_type or ("ai" if body.create_thumbnail else "none")
    try:
        for index, highlight in enumerate(highlights):
            job_id = _clip_id(index)
            start, end = highlight["start"], highlight["end"]
            processing.progress(55 + int(42*index/len(highlights)), f"Renderizando corte {index+1} de {len(highlights)}")
            clip_subtitles = []
            if body.create_subtitles:
                clip_subtitles = _subtitles_for_interval(subtitles, start, end)
                if not clip_subtitles:
                    try:
                        timed = _openai_transcribe_interval(source, start, end-start, strict=True) if _has_audio(source) else []
                    except HTTPException as exc:
                        if highlight.get("analysis_method") != "visual_samples":
                            raise
                        # The visual suggestion must remain usable even if speech is absent
                        # or the optional subtitle service fails.
                        log.warning("Legenda opcional indisponível no corte visual: HTTP %s", exc.status_code)
                        timed = []
                    clip_subtitles = _absolute_clip_subtitles(timed, start, end-start)
            clip = _make_clip(source, job_id, start, end-start, output_format=body.format, subtitles=clip_subtitles)
            elapsed = round(end-start)
            job = {"id": job_id, "owner_id": _owner_id(request), "source": video_id, "source_url": youtube_url,
                   "title": highlight["title"], "type": "Video" if body.format == "horizontal" else "Short",
                   "duration": f"{elapsed//60}min {elapsed%60:02d}s" if elapsed >= 60 else f"{elapsed}s",
                   "start_seconds": start, "end_seconds": end, "score": highlight["score"],
                   "ai_reason": highlight["reason"], "caption": highlight["caption"], "status": "Pronto para aprovação",
                   "analysis_method": highlight.get("analysis_method", "transcript"),
                   "preview_url": f"/media/clips/clip-{job_id}.mp4", "settings": body.model_dump(),
                   "format": body.format, "source_mode": "upload", "source_file": source.name,
                   "layout_mode": "auto", "crop_x": 0.5, "subtitles": clip_subtitles,
                   "subtitles_burned": bool(clip_subtitles), "publication": None}
            if body.create_subtitles and not clip_subtitles:
                job["subtitle_warning"] = "Não foi possível gerar legendas neste corte. Revise o vídeo original."
            _attach_cover(job, clip, cover_type)
            jobs.append(job)
    except Exception:
        for index in range(len(jobs)+1):
            for name in (f"clip-{_clip_id(index)}.mp4", f"cover-{_clip_id(index)}.jpg"):
                try:
                    if not STORAGE_ENABLED: media.delete(CLIP_DIR / name)
                except Exception:
                    pass
        raise
    return {"created": jobs, "caption_warning": caption_warning}


def guided_preview_suggestions(body, request):
    if not 10 <= body.end_seconds-body.start_seconds <= 60:
        raise HTTPException(422, "Selecione uma janela de 10 a 60 segundos.")
    result = transcribe_editor_clip(body, request)
    transcript = [{**item, "start": item["start"]+body.start_seconds, "end": item["end"]+body.start_seconds}
                  for item in result["segments"]]
    settings = JobCreate(min_seconds=10, max_seconds=max(10, round(result["duration_seconds"])), quantity=body.quantity)
    return {"suggestions": _editorial_highlights(settings, transcript, body.end_seconds)}


def _execute_processing(kind, payload, session):
    request = SimpleNamespace(session=session)
    if kind == "edit":
        result = {"updated": edit_job(payload["job_id"], JobEditCreate(**payload["body"]), request)}
    else:
        model, handler = {
            "automatic": (JobCreate, create_job), "guided": (GuidedJobCreate, create_guided_job),
            "transcribe": (EditorTranscribeCreate, transcribe_editor_clip),
            "suggestions": (GuidedSuggestionCreate, guided_preview_suggestions),
        }[kind]
        result = handler(model(**payload), request)
    processing.progress(98, "Salvando resultado")
    trial = _trial_context(request) if kind == "automatic" else None
    with _db() as con:
        if trial:
            _consume_trial(con, trial)
        for job in result.get("created", []):
            _save_job(job, con)
        if "updated" in result:
            existing = con.execute("SELECT data FROM clips WHERE id=? AND owner=?" +
                                   (" FOR UPDATE" if DATABASE_URL else ""),
                                   (result["updated"]["id"], _owner_id(request))).fetchone()
            current = json.loads(existing["data"])
            for field in ("status", "publication", "publications"):
                if field in current:
                    result["updated"][field] = current[field]
            _save_job(result["updated"], con)
        processing.finish(con, result)


def _sweep_media():
    with _db() as con:
        con.execute("DELETE FROM analyses WHERE updated<?", (time.time()-7*86400,))
        con.execute("DELETE FROM processing WHERE status IN ('done','failed') AND created<?",
                    (time.time()-14*86400,))
    if STORAGE_ENABLED: storage_policy.cleanup()
    media.sweep(
        int(os.getenv("MEDIA_LOCAL_TTL_SECONDS", "604800")),
        int(os.getenv("MEDIA_CACHE_TTL_SECONDS", "21600")),
        set(),
    )


def _storage_admission(con,task,owner,kind,payload):
    body = payload.get("body",payload)
    if kind == "automatic":
        size = int(body.get("quantity",3))* (int(body.get("max_seconds",60))*1_500_000+8_000_000)
    elif kind in {"edit","guided"}:
        size = int(max(1, float(body.get("end_seconds",60))-float(body.get("start_seconds",0))))*1_500_000+8_000_000
    else: size = 0
    storage_policy.reserve(con,task,owner,size,task_id=task)

processing = ProcessingQueue(_db, DATABASE_URL, DB_PATH.with_suffix(".worker.lock"),
    lambda context: JOB_CONTEXT.encrypt(json.dumps(context).encode()).decode(),
    lambda context: json.loads(JOB_CONTEXT.decrypt(context.encode())),
    _execute_processing, _sweep_media, _storage_admission if STORAGE_ENABLED else None)


def _enqueue(request, kind, payload):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
    request_key = request.headers.get("Idempotency-Key")
    if request_key and not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", request_key):
        raise HTTPException(422, "Identificador de envio inválido.")
    keys = ("user", "channel")
    if kind == "automatic":
        keys += ("youtube_access_token", "youtube_refresh_token", "youtube_token_scope", "youtube_scope")
    context = {key: request.session[key] for key in keys if key in request.session}
    return processing.enqueue(_owner_id(request), kind, payload, context, request_key)


@app.get("/api/processing/{task_id}")
def processing_status(task_id: str, request: Request):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
    return processing.status(_owner_id(request), task_id)


@app.post("/api/jobs", status_code=202)
def queue_automatic(body: JobCreate, request: Request):
    if body.video_url:
        raise HTTPException(422, "Links diretos foram descontinuados. Use a biblioteca do seu canal.")
    if body.quantity > min(20, max(1, int(os.getenv("CPM_MAX_AUTO_CUTS", "5")))):
        raise HTTPException(422, "Nesta beta, reduza a quantidade de cortes automáticos por solicitação.")
    if not body.video_id.startswith("local_"):
        _youtube_video_id(body.video_id)
    return _enqueue(request, "automatic", body.model_dump())


@app.post("/api/jobs/guided", status_code=202)
def queue_guided(body: GuidedJobCreate, request: Request):
    return _enqueue(request, "guided", body.model_dump())


@app.patch("/api/jobs/{job_id}/edit", status_code=202)
def queue_edit(job_id: int, body: JobEditCreate, request: Request):
    return _enqueue(request, "edit", {"job_id": job_id, "body": body.model_dump()})


@app.post("/api/editor/transcribe", status_code=202)
def queue_transcription(body: EditorTranscribeCreate, request: Request):
    return _enqueue(request, "transcribe", body.model_dump())


@app.post("/api/editor/preview/suggestions", status_code=202)
def queue_suggestions(body: GuidedSuggestionCreate, request: Request):
    return _enqueue(request, "suggestions", body.model_dump())


@app.post("/api/editor/preview")
def preview_endpoint(body: GuidedPreviewCreate, request: Request):
    if not _owner_id(request):
        raise HTTPException(401, "Faça login.")
    return create_guided_preview(body, request)


@app.patch("/api/jobs/{job_id}/approval-draft")
def save_approval_draft(job_id: int, body: ApprovalDraftCreate, request: Request):
    owner = _owner_id(request)
    if not owner:
        raise HTTPException(401, "Faça login.")
    if not body.title.strip():
        raise HTTPException(422, "Digite um título.")
    with _db() as con:
        if not DATABASE_URL:
            con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT data FROM clips WHERE id=? AND owner=?" +
                          (" FOR UPDATE" if DATABASE_URL else ""), (job_id, owner)).fetchone()
        if not row:
            raise HTTPException(404, "Corte não encontrado.")
        job = json.loads(row["data"])
        if job.get("publication") or job.get("status") != "Pronto para aprovação":
            raise HTTPException(409, "Este corte não está aguardando aprovação.")
        draft = body.model_dump()
        draft["title"] = body.title.strip()
        job["approval_draft"] = draft
        _save_job(job, con)
    return job


@app.post("/api/jobs/{job_id}/approve")
def approve_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    job = _owned_job(request, job_id)
    if job:
        if job.get("publication") or job.get("status") == "Descartado" or (STORAGE_ENABLED and protected(job)):
            raise HTTPException(409, "Este corte não está disponível para aprovação.")
        _job_clip_path(job)
        job["status"] = "Aprovado para publicação"
        _save_job(job)
        return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.post("/api/jobs/{job_id}/restore-approval")
def restore_approval(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    job = _owned_job(request, job_id)
    if job:
        if job.get("publication") or (STORAGE_ENABLED and protected(job)):
            raise HTTPException(409, "Este conteúdo já foi publicado ou aguarda confirmação.")
        job["status"] = "Pronto para aprovação"
        _save_job(job)
        return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.post("/api/jobs/{job_id}/reject")
def reject_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    job = _owned_job(request, job_id)
    if job:
        if job.get("publication") or (STORAGE_ENABLED and protected(job)):
            raise HTTPException(409, "Este conteúdo já foi publicado ou aguarda confirmação.")
        job["status"] = "Descartado"
        _save_job(job)
        return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.get("/api/publications")
def list_publications(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    ready = []
    history = []
    for job in _jobs_for(request):
        status = job.get("status", "")
        if status == "Aprovado para publicação":
            ready.append(job)
        elif status in {"Agendado", "Publicado", "Enviado ao YouTube", "Publicação parcial", "Publicando"}:
            history.append(job)
    return {"ready": ready, "history": history}


def _publication_signature(job_id, filename, expires):
    value = f"instagram:{job_id}:{filename}:{expires}".encode()
    return hmac.new(SESSION_SECRET.encode(), value, hashlib.sha256).hexdigest()


@app.get("/api/publications/media/{job_id}/{filename}")
@app.head("/api/publications/media/{job_id}/{filename}")
def publication_media(job_id: int, filename: str, expires: int, signature: str):
    if (not re.fullmatch(r"clip-\d+\.mp4", filename) or
            not 0 < expires - time.time() <= 900 or
            not hmac.compare_digest(signature, _publication_signature(job_id, filename, expires))):
        raise HTTPException(404, "Arquivo não encontrado.")
    with _db() as con:
        row=con.execute("SELECT owner,data FROM clips WHERE id=?",(job_id,)).fetchone()
    if not row or (json.loads(row["data"]).get("clip_file") or f"clip-{job_id}.mp4") != filename:
        raise HTTPException(404,"Arquivo não encontrado.")
    path = _media_get(CLIP_DIR / filename,row["owner"])
    if not path:
        raise HTTPException(404, "Arquivo não encontrado.")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"})


@app.post("/api/publications/{job_id}/publish")
def publish_job(job_id: int, body: PublicationCreate, request: Request):
    if not _owner_id(request): raise HTTPException(401,"Faça login.")
    with storage_policy.lease(_owner_id(request),f"publish-{job_id}"):
        return _publish_job(job_id,body,request)

def _publish_job(job_id,body,request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if not request.session.get("youtube_access_token"):
        raise HTTPException(401, "Conecte o YouTube antes de publicar.")
    job = _owned_job(request, job_id)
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
    if STORAGE_ENABLED:
        job["status"]="Publicando"
        _save_job(job)
    result = _youtube_upload(request, clip_path, metadata)
    youtube_id = result.get("id")
    published_status = result.get("status", {}).get("privacyStatus", status["privacyStatus"])
    publication = {
        "youtube_id": youtube_id,
        "upload_status": result.get("status",{}).get("uploadStatus"),
        "youtube_url": f"https://www.youtube.com/watch?v={youtube_id}" if youtube_id else None,
        "title": body.title.strip(),
        "description": body.description.strip(),
        "privacy_status": published_status,
        "publish_at": status.get("publishAt"),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    }
    job["publication"] = publication
    job["status"] = "Agendado" if body.publish_at else "Publicado"
    _save_job(job)
    return job


@app.post("/api/publications/{job_id}/refresh-status")
def refresh_publication_status(job_id: int, request: Request):
    job=_owned_job(request,job_id)
    if not job: raise HTTPException(404,"Conteúdo não encontrado.")
    with storage_policy.lease(_owner_id(request),f"publish-{job_id}"):
        job=_owned_job(request,job_id)
        pub=job.get("publication") or {}
        results=job.get("publications") or {}
        yid=pub.get("youtube_id") or (results.get("youtube") or {}).get("id")
        if not yid: raise HTTPException(409,"Sem publicação no YouTube para conferir.")
        token=request.session.get("youtube_access_token")
        if not token: raise HTTPException(401,"Reconecte o YouTube.")
        response=requests.get("https://www.googleapis.com/youtube/v3/videos",params={"part":"status","id":yid},headers={"Authorization":"Bearer "+token},timeout=15)
        if not response.ok: raise HTTPException(502,"Não foi possível confirmar a situação no YouTube.")
        items=response.json().get("items",[])
        if not items: raise HTTPException(409,"Publicação não confirmada.")
        status=items[0].get("status",{})
        if status.get("uploadStatus")=="processed":
            pub["upload_status"]="processed"
            if results.get("youtube"):
                results["youtube"]["status"]="processed"
                pub["platforms"]=results
            if not pub.get("publish_at") or status.get("privacyStatus")=="public":
                pub["publish_at"]=None
                job["status"]="Publicado"
            job["publication"]=pub
            if results: job["publications"]=results
            _save_job(job)
    return job

@app.post("/api/publications/{job_id}/multi-publish")
def multi_publish_job(job_id: int, body: MultiPublicationCreate, request: Request):
    if not _owner_id(request): raise HTTPException(401,"Faça login.")
    with storage_policy.lease(_owner_id(request),f"publish-{job_id}"):
        return _multi_publish_job(job_id,body,request)

def _multi_publish_job(job_id,body,request):
    if not request.session.get("user"): raise HTTPException(401,"Faça login.")
    job=_owned_job(request,job_id)
    if not job: raise HTTPException(404,"Conteúdo não encontrado.")
    if job.get("status") != "Aprovado para publicação": raise HTTPException(409,"O corte precisa estar aprovado antes de publicar.")
    platforms=list(dict.fromkeys([p.lower() for p in body.platforms if p.lower() in {"youtube","instagram","tiktok"}]))
    if not platforms: raise HTTPException(422,"Selecione ao menos uma plataforma.")
    if body.publish_at and any(p != "youtube" for p in platforms): raise HTTPException(422,"Nesta beta, o agendamento automático está disponível apenas para YouTube. Instagram e TikTok publicam imediatamente.")
    results={}; clip_path=_job_clip_path(job); caption=(body.description.strip() or body.title.strip())
    def persist_attempt(platform):
        if STORAGE_ENABLED:
            job["status"]="Publicando"
            job["selected_publication_platforms"]=platforms
            results[platform]={"ok":False,"status":"STARTED"}
            job["publications"]=results
            _save_job(job)
    def persist_result():
        if STORAGE_ENABLED:
            job["publications"]=results
            _save_job(job)
    if "youtube" in platforms:
        persist_attempt("youtube")
        if not request.session.get("youtube_access_token"): results["youtube"]={"ok":False,"error":"YouTube não conectado"}
        else:
            try:
                status={"privacyStatus":"private" if body.publish_at else body.privacy_status,"selfDeclaredMadeForKids":bool(body.made_for_kids)}
                if body.publish_at:
                    dt=datetime.fromisoformat(body.publish_at.replace("Z","+00:00")); status["publishAt"]=dt.astimezone(timezone.utc).isoformat().replace("+00:00","Z")
                y=_youtube_upload(request,clip_path,{"snippet":{"title":body.title.strip(),"description":body.description.strip(),"categoryId":"22"},"status":status})
                results["youtube"]={"ok":True,"status":y.get("status",{}).get("uploadStatus"),"id":y.get("id"),"url":f"https://www.youtube.com/watch?v={y.get('id')}" if y.get("id") else None}
            except HTTPException as e: results["youtube"]={"ok":False,"status":"UNKNOWN" if STORAGE_ENABLED else "FAILED","error":str(e.detail)}
    persist_result()
    if "instagram" in platforms:
        persist_attempt("instagram")
        try: results["instagram"]={"ok":True,**_instagram_publish(request,job,caption)}
        except HTTPException as e: results["instagram"]={"ok":False,"status":"UNKNOWN" if STORAGE_ENABLED else "FAILED","error":str(e.detail)}
    persist_result()
    if "tiktok" in platforms:
        persist_attempt("tiktok")
        try: results["tiktok"]={"ok":True,**_tiktok_publish(request,clip_path,caption,body.tiktok_privacy)}
        except HTTPException as e: results["tiktok"]={"ok":False,"status":"UNKNOWN" if STORAGE_ENABLED else "FAILED","error":str(e.detail)}
    persist_result()
    job["selected_publication_platforms"]=platforms
    job["publications"]=results
    successful=[k for k,v in results.items() if v.get("ok")]
    if successful:
        job["status"]="Agendado" if body.publish_at else ("Publicação parcial" if STORAGE_ENABLED and len(successful)!=len(platforms) else "Publicado")
        job["publication"]={"platforms":results,"title":body.title.strip(),"description":body.description.strip(),"publish_at":body.publish_at,"uploaded_at":datetime.now(timezone.utc).isoformat()}
    elif STORAGE_ENABLED:
        job["status"]="Publicação parcial" if protected(job) else "Aprovado para publicação"
    _save_job(job)
    return {"job":job,"results":results}

# Em produção o próprio FastAPI serve o frontend. Assim o beta usa um único domínio HTTPS
# para interface, API e OAuth, sem URLs localhost expostas aos testadores.
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

@app.get("/terms", include_in_schema=False)
def terms_page():
    return FileResponse(FRONTEND_DIR / "terms.html", media_type="text/html")

@app.get("/privacy", include_in_schema=False)
def privacy_page():
    return FileResponse(FRONTEND_DIR / "privacy.html", media_type="text/html")

@app.get("/data-deletion", include_in_schema=False)
def data_deletion_page():
    return FileResponse(FRONTEND_DIR / "data-deletion.html", media_type="text/html")


# --- Conta, cobrança e administração ---------------------------------------
@app.get("/api/account/billing")
def billing_account(request: Request):
    u=_app_user(request); uid=u["app_user_id"]
    with _db() as con:
        payments=[dict(x) for x in con.execute("SELECT event_type,status,amount,received_at FROM payment_events WHERE user_id=? ORDER BY received_at DESC LIMIT 20",(uid,)).fetchall()]
        contracts=[dict(x) for x in con.execute("SELECT plan,contract_version,accepted_at FROM contract_acceptances WHERE user_id=? ORDER BY accepted_at DESC",(uid,)).fetchall()]
    return {"subscription":_effective_access(uid),"trial":{"used":_trial_used_for_user(uid),"limit":TRIAL_VIDEO_LIMIT},"payments":payments,"contracts":contracts,"plans":PLAN_CATALOG}

class ContractAccept(BaseModel):
    plan: str
    contract_version: str = "2026-09-v1"
    accepted: bool

@app.post("/api/account/contract/accept")
def accept_contract(body: ContractAccept, request: Request):
    u=_app_user(request)
    if not body.accepted: raise HTTPException(422,"É necessário aceitar o contrato para contratar um plano.")
    if body.plan not in {"creator","pro","unlimited"}: raise HTTPException(422,"Plano inválido.")
    ip=(request.client.host if request.client else "")
    salt=os.getenv("SESSION_SECRET","change-me")
    ip_hash=hashlib.sha256((salt+ip).encode()).hexdigest() if ip else None
    with _db() as con:
        con.execute("INSERT INTO contract_acceptances(id,user_id,plan,contract_version,accepted_at,ip_hash,user_agent) VALUES(?,?,?,?,?,?,?)",(str(uuid.uuid4()),u["app_user_id"],body.plan,body.contract_version,_now_iso(),ip_hash,(request.headers.get("user-agent") or "")[:500]))
    return {"ok":True,"plan":body.plan,"contract_version":body.contract_version}

@app.get("/api/admin/users")
def admin_users(request: Request):
    _require_master(request)
    with _db() as con:
        rows=con.execute("""SELECT u.id,u.email,u.name,u.role,u.created_at,u.last_login_at,s.plan,s.status,s.access_source,s.ends_at,s.last_payment_status FROM users u LEFT JOIN subscriptions s ON s.id=(SELECT id FROM subscriptions WHERE user_id=u.id ORDER BY updated_at DESC LIMIT 1) ORDER BY u.created_at DESC""").fetchall()
    result=[]
    for r in rows:
        item=dict(r)
        if item.get("role") == "master":
            item.update({"display_plan":"Master","display_status":"Ativo","display_source":"Administrador"})
        result.append(item)
    return result

class AdminAccess(BaseModel):
    plan: str
    access_source: str = "admin_comp"
    ends_at: str | None = None
    status: str = "active"

@app.post("/api/admin/users/{user_id}/access")
def admin_set_access(user_id: str, body: AdminAccess, request: Request):
    _require_master(request)
    if body.plan not in PLAN_CATALOG: raise HTTPException(422,"Plano inválido.")
    if body.access_source in {"admin_comp","partner"} and not body.ends_at: raise HTTPException(422,"Cortesia/parceria precisa de data final.")
    with _db() as con:
        if not con.execute("SELECT 1 FROM users WHERE id=?",(user_id,)).fetchone(): raise HTTPException(404,"Usuário não encontrado.")
        con.execute("INSERT INTO subscriptions(id,user_id,plan,access_source,status,starts_at,ends_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",(str(uuid.uuid4()),user_id,body.plan,body.access_source,body.status,_now_iso(),body.ends_at,_now_iso()))
    return {"ok":True}

@app.get("/api/admin/summary")
def admin_summary(request: Request):
    _require_master(request)
    with _db() as con:
        users=con.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        failed=con.execute("SELECT COUNT(*) n FROM subscriptions WHERE status IN ('payment_failed','past_due')").fetchone()["n"]
        comps=con.execute("SELECT COUNT(*) n FROM subscriptions WHERE access_source IN ('admin_comp','partner') AND status='active'").fetchone()["n"]
    return {"users":users,"payment_attention":failed,"complimentary":comps}

@app.post("/api/payments/mercadopago/webhook")
async def mercado_pago_webhook(request: Request):
    # Estrutura segura: não recebe/guarda PAN/CVV. A validação de assinatura do webhook
    # deve ser habilitada junto com MERCADOPAGO_WEBHOOK_SECRET antes de produção.
    if not os.getenv("MERCADOPAGO_WEBHOOK_SECRET"):
        raise HTTPException(503, "Webhook Mercado Pago ainda não habilitado: configure e valide a assinatura antes da produção.")
    # TODO v0.19.1: validar x-signature exatamente conforme a documentação vigente do Mercado Pago.
    # Por segurança, não processamos eventos financeiros enquanto essa validação não estiver implementada.
    raise HTTPException(501, "Validação de assinatura do Mercado Pago pendente; evento não processado.")
    payload=await request.json()
    event_id=str(payload.get("id") or payload.get("data",{}).get("id") or uuid.uuid4())
    with _db() as con:
        con.execute("INSERT INTO payment_events(id,provider,provider_event_id,event_type,status,received_at,raw_json) VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",(str(uuid.uuid4()),"mercado_pago",event_id,str(payload.get("type") or payload.get("action") or "unknown"),"received",_now_iso(),json.dumps(payload)[:20000]))
    return {"ok":True}

@app.get("/media/{media_path:path}")
def protected_media(media_path: str, request: Request):
    if not request.session.get("user"): raise HTTPException(401,"Faça login.")
    target = None
    clip = re.fullmatch(r"clips/(?:(\d+)/)?(clip|cover)-(\d+)\.(mp4|jpg)", media_path)
    if clip:
        owner_clip_id, kind, file_id, suffix = clip.groups()
        filename = f"{kind}-{file_id}.{suffix}"
        job = _owned_job(request, int(owner_clip_id or file_id))
        allowed = job and (job.get("cover_url") == f"/media/clips/{filename}" if kind == "cover"
                           else (job.get("clip_file") or f"clip-{job['id']}.mp4") == filename)
        if allowed:
            target = _media_get(CLIP_DIR / filename,_owner_id(request))
    source = re.fullmatch(r"sources/(upload-[a-f0-9]{32}\.[a-z0-9]+)", media_path)
    if source:
        filename = source.group(1)
        with _db() as con:
            allowed = con.execute("SELECT 1 FROM sources WHERE owner=? AND filename=?",
                                  (_owner_id(request), filename)).fetchone()
        if allowed:
            target = _media_get(SOURCE_DIR / filename,_owner_id(request))
    legacy = re.fullmatch(r"sources/(local_[a-f0-9]{32})\.upload\.[a-z0-9]+", media_path)
    if legacy:
        resolved = _source_path(request, legacy.group(1))
        if resolved and resolved.name == Path(media_path).name:
            target = _media_get(resolved,_owner_id(request))
    if not target:
        raise HTTPException(404, "Arquivo não encontrado ou expirado.")
    return FileResponse(str(target))

@app.get("/api/storage/files")
def storage_files(request: Request):
    owner=_owner_id(request)
    if not owner: raise HTTPException(401,"Faça login.")
    if not STORAGE_ENABLED: return {"enabled":False,"files":[]}
    with storage_policy.locked() as con:
        paths=storage_policy._protected_paths(storage_policy._jobs(con,owner))
        rows=[dict(r) for r in con.execute("SELECT path,size_bytes,expires,state FROM storage_files WHERE owner=? ORDER BY expires",(owner,)).fetchall()]
    return {"enabled":True,"files":[{**r,"protected":r["path"] in paths} for r in rows]}

@app.get("/api/storage/download/{kind}/{filename}")
def storage_download(kind: str,filename: str,request: Request):
    owner=_owner_id(request)
    if not owner: raise HTTPException(401,"Faça login.")
    if not STORAGE_ENABLED or kind not in {"sources","clips"} or not re.fullmatch(r"[a-zA-Z0-9_.-]+",filename) or filename in {".",".."}:
        raise HTTPException(404,"Arquivo não encontrado.")
    path=_media_get(MEDIA_DIR/kind/filename,owner)
    if not path: raise HTTPException(404,"Arquivo não encontrado.")
    return FileResponse(path,filename=filename)

class StorageDelete(BaseModel):
    path: str

@app.post("/api/storage/files/delete")
def storage_delete(body: StorageDelete,request: Request):
    owner=_owner_id(request)
    if not owner: raise HTTPException(401,"Faça login.")
    if not STORAGE_ENABLED or not re.fullmatch(r"(sources|clips)/[a-zA-Z0-9_.-]+",body.path) or Path(body.path).name in {".",".."}: raise HTTPException(422,"Arquivo inválido.")
    return storage_policy.cleanup(body.path,owner)

@app.get("/api/admin/storage")
def admin_storage(request: Request):
    _require_master(request)
    return storage_policy.summary()

@app.post("/api/admin/storage/settings")
def admin_storage_settings(body: dict,request: Request):
    _require_master(request)
    if not STORAGE_ENABLED: raise HTTPException(409,"Política desativada.")
    try: return storage_policy.update(body)
    except ValueError as e: raise HTTPException(422,str(e))

@app.post("/api/admin/storage/cleanup")
def admin_storage_cleanup(request: Request):
    _require_master(request)
    return storage_policy.cleanup()

@app.post("/api/internal/storage/cleanup")
def external_storage_cleanup(request: Request):
    secret=os.getenv("CPM_STORAGE_CLEANUP_SECRET","")
    if not secret or not hmac.compare_digest(request.headers.get("Authorization",""),"Bearer "+secret):
        raise HTTPException(404,"Não encontrado.")
    return storage_policy.cleanup()

if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")


