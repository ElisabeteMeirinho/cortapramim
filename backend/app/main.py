import os
import time
import secrets
import subprocess
import sys
import json
import re
import html
import base64
import math
import hashlib
import hmac
import sqlite3
import uuid
from pathlib import Path

import yt_dlp
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

load_dotenv()

app = FastAPI(title="Corta Pra Mim API", version="0.19.3-beta")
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
    {"id":"v1","title":"LIVE — Construindo nosso setup novo","publishedAt":"2026-08-10T22:15:00Z","duration":"2h 18min","views":"12,8 mil","kind":"live","thumbnail":"https://i.ytimg.com/vi/aqz-KE-bpKQ/hqdefault.jpg"},
    {"id":"v2","title":"Testamos isso e deu muito errado","publishedAt":"2026-08-08T18:20:00Z","duration":"18min","views":"8,4 mil","kind":"video","thumbnail":"https://i.ytimg.com/vi/ScMzIvxBSi4/hqdefault.jpg"},
    {"id":"v3","title":"5 coisas que eu faria diferente","publishedAt":"2026-08-05T16:00:00Z","duration":"24min","views":"21,1 mil","kind":"video","thumbnail":"https://i.ytimg.com/vi/ysz5S6PUM-U/hqdefault.jpg"},
]

MEDIA_DIR = Path(__file__).resolve().parent.parent / "media"
SOURCE_DIR = MEDIA_DIR / "sources"
CLIP_DIR = MEDIA_DIR / "clips"
SOURCE_DIR.mkdir(parents=True, exist_ok=True)
CLIP_DIR.mkdir(parents=True, exist_ok=True)


ALLOWED_SOURCE_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
MAX_SOURCE_UPLOAD_BYTES = int(os.getenv("MAX_SOURCE_UPLOAD_MB", "700")) * 1024 * 1024

JOBS = []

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
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con

def _init_db():
    with _db() as con:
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
        """)

_init_db()

def _now_iso(): return datetime.now(timezone.utc).isoformat()

def _ensure_user(user: dict) -> dict:
    email=(user.get("email") or "").strip().lower(); sub=str(user.get("sub") or "").strip()
    if not email: raise HTTPException(400,"Conta Google sem e-mail.")
    role="master" if email in MASTER_EMAILS else "user"
    with _db() as con:
        row=con.execute("SELECT * FROM users WHERE email=?",(email,)).fetchone()
        if row:
            con.execute("UPDATE users SET name=?,google_sub=COALESCE(NULLIF(?,''),google_sub),role=?,last_login_at=? WHERE id=?",(user.get("name"),sub,role,_now_iso(),row["id"]))
            uid=row["id"]
        else:
            uid=str(uuid.uuid4()); now=_now_iso()
            con.execute("INSERT INTO users(id,google_sub,email,name,role,created_at,last_login_at) VALUES(?,?,?,?,?,?,?)",(uid,sub or None,email,user.get("name"),role,now,now))
            con.execute("INSERT INTO subscriptions(id,user_id,plan,access_source,status,starts_at,updated_at) VALUES(?,?,?,?,?,?,?)",(str(uuid.uuid4()),uid,"trial","self_signup","trial",now,now))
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

def _consume_trial(request: Request, video_id: str):
    u=_app_user(request)
    if u.get("role") == "master":
        return
    access=_effective_access(u["app_user_id"])
    if access.get("effective_plan","trial")!="trial": return
    # Sem channel_id ainda, usamos um identificador do canal conectado quando disponível.
    channel=request.session.get("channel") or {}
    cid=str(channel.get("id") or channel.get("channel_id") or f"user:{u['app_user_id']}")
    title=channel.get("title")
    with _db() as con:
        existing=con.execute("SELECT * FROM channels WHERE channel_id=?",(cid,)).fetchone()
        if existing and existing["owner_user_id"] != u["app_user_id"] and int(existing["trial_used"] or 0)>=TRIAL_VIDEO_LIMIT:
            raise HTTPException(402, detail={"code":"CHANNEL_TRIAL_USED","message":"Este canal do YouTube já utilizou os 3 vídeos gratuitos.","trial_limit":TRIAL_VIDEO_LIMIT})
        if not existing:
            con.execute("INSERT INTO channels(channel_id,owner_user_id,title,trial_used,created_at) VALUES(?,?,?,?,?)",(cid,u["app_user_id"],title,1,_now_iso()))
        else:
            con.execute("UPDATE channels SET trial_used=trial_used+1,title=COALESCE(?,title) WHERE channel_id=?",(title,cid))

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
    focus: str = "melhores momentos"
    keywords: list[str] = Field(default_factory=list)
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

class MultiPublicationCreate(PublicationCreate):
    platforms: list[str] = Field(default_factory=lambda: ["youtube"])
    tiktok_privacy: str = "SELF_ONLY"


def _owner_id(request: Request) -> str:
    user = request.session.get("user") or {}
    if isinstance(user, dict):
        return str(user.get("email") or user.get("sub") or user.get("name") or "").strip().lower()
    return str(user).strip().lower()

def _owned_job(request: Request, job_id: int) -> dict | None:
    owner = _owner_id(request)
    return next((j for j in JOBS if j.get("id") == job_id and j.get("owner_id") == owner), None)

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
    return {"name":"Corta Pra Mim API","status":"ok","version":"0.19.1-beta","environment":"render" if RENDER_URL else "local"}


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
    request.session["user"] = _ensure_user(user)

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
    if not RENDER_URL: raise HTTPException(409,"Para publicar no Instagram, teste pelo Render: a Meta precisa buscar o MP4 por uma URL HTTPS pública.")
    video_url=f"{RENDER_URL}/media/clips/clip-{job['id']}.mp4"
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
    return {"media_id":pd["id"],"status":"PUBLISHED","video_url":video_url}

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
        existing = con.execute("SELECT * FROM channels WHERE channel_id=?", (x.get("id"),)).fetchone()
        if not existing:
            con.execute("INSERT INTO channels(channel_id,owner_user_id,title,trial_used,created_at) VALUES(?,?,?,?,?)", (x.get("id"),u["app_user_id"],x["snippet"]["title"],0,_now_iso()))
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


def _local_video_id(request: Request, video_id: str) -> bool:
    """Local upload identifiers are scoped to their creator."""
    return bool(re.fullmatch(r"local_[a-f0-9]{32}", video_id)) and (SOURCE_DIR / f"{video_id}.owner").exists() and (SOURCE_DIR / f"{video_id}.owner").read_text() == hashlib.sha256(_owner_id(request).encode()).hexdigest()


@app.post("/api/sources/upload")
async def upload_standalone_source(request: Request, file: UploadFile = File(...)):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login para enviar seu vídeo.")
    ext = _safe_source_extension(file.filename)
    video_id = "local_" + uuid.uuid4().hex
    target = SOURCE_DIR / f"{video_id}.upload{ext}"
    try:
        await _stream_source_upload(file, target)
        duration = _duration_seconds(target)
        if duration <= 0:
            raise HTTPException(422, "Não foi possível ler a duração deste vídeo.")
        (SOURCE_DIR / f"{video_id}.owner").write_text(hashlib.sha256(_owner_id(request).encode()).hexdigest())
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return {"video_id": video_id, "source_mode": "upload", "duration_seconds": round(duration, 2), "filename": file.filename}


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



def _youtube_metadata(video_id: str) -> dict:
    """Lê metadados sem baixar o arquivo de mídia.

    Usado pelo editor guiado para permitir escolher timestamps em vídeos/lives
    longos sem iniciar downloads de dezenas de GB.
    """
    url = f"https://www.youtube.com/watch?v={video_id}"
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "js_runtimes": {"node": {}},
        "remote_components": {"ejs:github"},
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        raise HTTPException(502, f"Não consegui ler os metadados do vídeo sem baixar o arquivo: {exc}")

    duration = float(info.get("duration") or 0)
    if duration <= 0:
        raise HTTPException(502, "O YouTube não informou a duração deste vídeo.")
    return {
        "duration_seconds": duration,
        "title": str(info.get("title") or "Vídeo do YouTube"),
        "thumbnail": info.get("thumbnail"),
        "embed_url": f"https://www.youtube.com/embed/{video_id}",
    }

def _duration_seconds(path: Path) -> float:
    try:
        result = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "json", str(path)
        ], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
        return float(json.loads(result.stdout)["format"]["duration"])
    except Exception as exc:
        raise HTTPException(500, f"FFmpeg/ffprobe não conseguiu ler o vídeo: {exc}")



def _clock(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:06.3f}"


def _pot_provider_url() -> str:
    return (os.getenv("POT_PROVIDER_URL") or "http://127.0.0.1:4416").rstrip("/")


def _pot_yt_args(client: str = "mweb") -> list[str]:
    """Argumentos yt-dlp para PO Token Provider (bgutil HTTP).

    O plugin Python precisa estar instalado e o servidor bgutil precisa estar
    rodando (por padrão em http://127.0.0.1:4416).
    """
    return [
        "--extractor-args", f"youtube:player_client={client}",
        "--extractor-args", f"youtubepot-bgutilhttp:base_url={_pot_provider_url()}",
    ]


def _probe_youtube_client_formats(video_id: str, client: str = "mweb") -> tuple[list[str], str]:
    """Consulta formatos usando o cliente recomendado com PO Token Provider."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--force-ipv4",
        "--js-runtimes", "node",
        "--remote-components", "ejs:github",
        "--skip-download",
        "-J",
    ] + _pot_yt_args(client) + [url]

    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
            timeout=120,
        )
    except Exception as exc:
        return [], str(exc)

    diagnostic = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return [], diagnostic or "Falha ao consultar formatos com PO Token Provider."

    try:
        info = json.loads(proc.stdout)
    except Exception:
        return [], diagnostic or "Resposta de formatos inválida."

    formats = info.get("formats") or []

    def is_video(f):
        return bool(
            f.get("format_id")
            and f.get("vcodec") not in (None, "none")
            and str(f.get("ext") or "").lower() not in {"mhtml", "jpg", "jpeg", "png", "webp"}
        )

    def height_of(f):
        try:
            return int(f.get("height") or 0)
        except Exception:
            return 0

    def bitrate(f):
        try:
            return float(f.get("tbr") or 0)
        except Exception:
            return 0.0

    video_formats = [f for f in formats if is_video(f)]
    if not video_formats:
        return [], diagnostic or "O YouTube não retornou streams de vídeo mesmo com PO Token."

    candidates: list[str] = []

    # Para vídeos/lives longos, HLS costuma ser mais adequado para baixar
    # apenas uma janela de tempo. Depois tentamos progressivo e A/V separados.
    hls = [
        f for f in video_formats
        if "m3u8" in str(f.get("protocol") or "").lower()
        and (height_of(f) == 0 or height_of(f) <= 720)
    ]
    hls.sort(key=lambda f: (min(height_of(f), 720), bitrate(f)), reverse=True)
    for f in hls[:5]:
        candidates.append(str(f["format_id"]))

    combined = [
        f for f in video_formats
        if f.get("acodec") not in (None, "none")
        and (height_of(f) == 0 or height_of(f) <= 720)
    ]
    combined.sort(key=lambda f: (min(height_of(f), 720), bitrate(f)), reverse=True)
    for f in combined[:5]:
        candidates.append(str(f["format_id"]))

    videos = [
        f for f in video_formats
        if f.get("acodec") in (None, "none")
        and (height_of(f) == 0 or height_of(f) <= 720)
        and "m3u8" not in str(f.get("protocol") or "").lower()
    ]
    audios = [
        f for f in formats
        if f.get("format_id")
        and f.get("acodec") not in (None, "none")
        and f.get("vcodec") in (None, "none")
    ]
    videos.sort(key=lambda f: (min(height_of(f), 720), bitrate(f)), reverse=True)
    audios.sort(key=bitrate, reverse=True)
    if videos and audios:
        candidates.append(f"{videos[0]['format_id']}+{audios[0]['format_id']}")
        if len(videos) > 1:
            candidates.append(f"{videos[1]['format_id']}+{audios[0]['format_id']}")

    return list(dict.fromkeys(candidates)), diagnostic


def _probe_youtube_info_with_pot(video_id: str, client: str = "mweb", use_pot: bool = True, expanded_formats: bool = False) -> tuple[dict | None, str]:
    """Obtém o JSON completo de formatos.

    mweb usa o PO Token Provider. web_safari é usado como fallback de HLS porque
    atualmente seus manifests HLS podem ser entregues sem PO Token GVS.
    """
    url = f"https://www.youtube.com/watch?v={video_id}"
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist",
        "--force-ipv4",
        "--js-runtimes", "node",
        "--remote-components", "ejs:github",
        "--skip-download",
        "-J",
    ]
    if use_pot:
        cmd += _pot_yt_args(client)
    else:
        cmd += ["--extractor-args", f"youtube:player_client={client}"]
    # Em vídeos longos/pós-live o YouTube pode devolver apenas URLs HTTPS planas.
    # O modo dashy do próprio yt-dlp converte esses formatos em representações
    # DASH fragmentadas; incomplete inclui formatos de live/pós-live que seriam
    # omitidos na extração normal. Isso nos permite selecionar só a janela.
    if expanded_formats:
        cmd += ["--extractor-args", "youtube:formats=dashy,incomplete"]
    cmd += [url]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
            timeout=120,
        )
    except Exception as exc:
        return None, str(exc)
    diagnostic = (proc.stderr or "").strip()
    if proc.returncode != 0:
        return None, diagnostic or "Falha ao consultar o YouTube com PO Token Provider."
    try:
        return json.loads(proc.stdout), diagnostic
    except Exception:
        return None, diagnostic or "O yt-dlp retornou um JSON de formatos inválido."


def _hls_http_headers(fmt: dict, info: dict | None = None) -> dict[str, str]:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/152 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        "Connection": "keep-alive",
    }
    for source in ((info or {}).get("http_headers") or {}, fmt.get("http_headers") or {}):
        for k, v in source.items():
            if v is not None:
                headers[str(k)] = str(v)
    return headers


def _hls_attr(line: str, key: str) -> str | None:
    m = re.search(rf'(?:^|,){re.escape(key)}=("[^"]*"|[^,]*)', line)
    if not m:
        return None
    value = m.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value


def _http_get_retry(session: requests.Session, url: str, headers: dict[str, str], *, timeout: int = 30) -> requests.Response:
    last = None
    for attempt in range(3):
        try:
            r = session.get(url, headers=headers, timeout=timeout, allow_redirects=True)
            if r.ok:
                return r
            last = f"HTTP {r.status_code}"
            if r.status_code not in (403, 408, 429, 500, 502, 503, 504):
                break
        except requests.RequestException as exc:
            last = str(exc)
        time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Falha HTTP ao baixar segmento ({last or 'sem resposta'}).")


def _resolve_hls_media_playlist(session: requests.Session, manifest_url: str, headers: dict[str, str]) -> tuple[str, str]:
    """Retorna URL/texto de uma media playlist. Se receber master, segue a melhor variante."""
    from urllib.parse import urljoin
    current = manifest_url
    for _ in range(3):
        r = _http_get_retry(session, current, headers, timeout=35)
        text = r.text
        if "#EXTM3U" not in text:
            raise RuntimeError("O endereço HLS não retornou uma playlist M3U8 válida.")
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        variants = []
        for i, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines):
                uri = lines[i + 1]
                if uri.startswith("#"):
                    continue
                bw = _hls_attr(line.split(":", 1)[-1], "BANDWIDTH")
                res = _hls_attr(line.split(":", 1)[-1], "RESOLUTION") or ""
                try:
                    bandwidth = int(bw or 0)
                except ValueError:
                    bandwidth = 0
                height = 0
                if "x" in res:
                    try: height = int(res.lower().split("x",1)[1])
                    except ValueError: pass
                variants.append((height <= 720 if height else True, min(height or 720,720), bandwidth, urljoin(current, uri)))
        if not variants:
            return current, text
        preferred = [v for v in variants if v[0]] or variants
        preferred.sort(key=lambda v:(v[1],v[2]), reverse=True)
        current = preferred[0][3]
    raise RuntimeError("A playlist HLS possui níveis demais e não chegou a uma media playlist.")


def _parse_hls_segments(media_url: str, text: str) -> tuple[list[dict], dict | None]:
    """Parse mínimo para playlists VOD/event. Retorna segmentos com início/duração e EXT-X-MAP."""
    from urllib.parse import urljoin
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    if any(x.startswith("#EXT-X-KEY") and "METHOD=NONE" not in x for x in lines):
        raise RuntimeError("Esta playlist HLS usa criptografia de segmentos não suportada neste modo.")
    init_map = None
    segments = []
    pending_duration = None
    pending_range = None
    clock = 0.0
    last_range_end_by_uri: dict[str, int] = {}
    for line in lines:
        if line.startswith("#EXT-X-MAP:"):
            attrs = line.split(":",1)[1]
            uri = _hls_attr(attrs,"URI")
            br = _hls_attr(attrs,"BYTERANGE")
            init_map = {"url": urljoin(media_url, uri)} if uri else None
            if init_map is not None and br:
                init_map["byterange"] = br
            continue
        if line.startswith("#EXTINF:"):
            raw = line.split(":",1)[1].split(",",1)[0]
            try: pending_duration = float(raw)
            except ValueError: pending_duration = 0.0
            continue
        if line.startswith("#EXT-X-BYTERANGE:"):
            pending_range = line.split(":",1)[1].strip()
            continue
        if line.startswith("#"):
            continue
        if pending_duration is None:
            continue
        uri = urljoin(media_url, line)
        entry = {"url": uri, "start": clock, "duration": pending_duration, "end": clock + pending_duration}
        if pending_range:
            # n[@o]; quando @o não vem, inicia imediatamente após o range anterior da mesma URI.
            size_s, _, off_s = pending_range.partition("@")
            try:
                size = int(size_s)
                offset = int(off_s) if off_s else last_range_end_by_uri.get(uri, 0)
                entry["range"] = (offset, offset + size - 1)
                last_range_end_by_uri[uri] = offset + size
            except ValueError:
                pass
        segments.append(entry)
        clock += pending_duration
        pending_duration = None
        pending_range = None
    return segments, init_map


def _download_hls_window(fmt: dict, info: dict, start: float, end: float, target: Path) -> tuple[Path, float]:
    """Baixa via requests apenas os segmentos HLS que cobrem [start,end].

    O FFmpeg nunca recebe a URL assinada do googlevideo: ele só verá o arquivo local.
    """
    manifest_url = str(fmt.get("url") or "")
    if not manifest_url:
        raise RuntimeError("Formato HLS sem URL de manifesto.")
    headers = _hls_http_headers(fmt, info)
    session = requests.Session()
    media_url, text = _resolve_hls_media_playlist(session, manifest_url, headers)
    segments, init_map = _parse_hls_segments(media_url, text)
    if not segments:
        raise RuntimeError("A playlist HLS não contém segmentos de mídia.")

    # Seleciona somente a janela necessária. Um segmento anterior ajuda decodificadores
    # quando o primeiro fragmento escolhido depende de um keyframe imediatamente anterior.
    chosen_idx = [i for i,s in enumerate(segments) if s["end"] > start and s["start"] < end]
    if not chosen_idx:
        total = segments[-1]["end"]
        raise RuntimeError(f"O intervalo {start:.1f}s–{end:.1f}s não existe nesta playlist (duração HLS {total:.1f}s).")
    first = max(0, chosen_idx[0] - 1)
    last = min(len(segments)-1, chosen_idx[-1] + 1)
    selected = segments[first:last+1]
    local_offset = max(0.0, start - selected[0]["start"])

    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    if tmp.exists():
        tmp.unlink()
    try:
        with tmp.open("wb") as out:
            if init_map:
                h = dict(headers)
                br = init_map.get("byterange")
                if br:
                    size_s, _, off_s = str(br).partition("@")
                    try:
                        size = int(size_s); off = int(off_s or 0)
                        h["Range"] = f"bytes={off}-{off+size-1}"
                    except ValueError:
                        pass
                r = _http_get_retry(session, init_map["url"], h)
                out.write(r.content)
            for seg in selected:
                h = dict(headers)
                if seg.get("range"):
                    a,b = seg["range"]
                    h["Range"] = f"bytes={a}-{b}"
                r = _http_get_retry(session, seg["url"], h)
                out.write(r.content)
        tmp.replace(target)
    except Exception:
        try: tmp.unlink()
        except OSError: pass
        raise
    if not target.exists() or target.stat().st_size < 10_000:
        raise RuntimeError("Os segmentos HLS foram obtidos, mas o arquivo temporário ficou vazio/incompleto.")
    return target, local_offset


def _hls_format_candidates(info: dict) -> tuple[list[dict], list[dict], list[dict]]:
    formats = [f for f in (info.get("formats") or []) if f.get("format_id") and f.get("url") and "m3u8" in str(f.get("protocol") or "").lower()]
    def h(f):
        try: return int(f.get("height") or 0)
        except Exception: return 0
    def br(f):
        try: return float(f.get("tbr") or f.get("abr") or 0)
        except Exception: return 0.0
    combined = [f for f in formats if f.get("vcodec") not in (None,"none") and f.get("acodec") not in (None,"none") and (h(f)==0 or h(f)<=720)]
    video = [f for f in formats if f.get("vcodec") not in (None,"none") and f.get("acodec") in (None,"none") and (h(f)==0 or h(f)<=720)]
    audio = [f for f in formats if f.get("vcodec") in (None,"none") and f.get("acodec") not in (None,"none")]
    combined.sort(key=lambda f:(min(h(f) or 720,720),br(f)), reverse=True)
    video.sort(key=lambda f:(min(h(f) or 720,720),br(f)), reverse=True)
    audio.sort(key=br, reverse=True)
    return combined, video, audio




def _fragment_format_candidates(info: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """Retorna formatos fragmentados (DASH ou equivalentes) que o yt-dlp já expôs.

    Diferente do HLS, esses formatos podem vir com ``fragments`` + ``fragment_base_url``.
    Isso nos permite baixar só os fragmentos da janela sem entregar uma URL remota ao FFmpeg.
    """
    formats = []
    for f in (info.get("formats") or []):
        frags = f.get("fragments")
        if not f.get("format_id") or not isinstance(frags, list) or not frags:
            continue
        formats.append(f)

    def h(f):
        try: return int(f.get("height") or 0)
        except Exception: return 0
    def br(f):
        try: return float(f.get("tbr") or f.get("abr") or 0)
        except Exception: return 0.0

    combined = [f for f in formats if f.get("vcodec") not in (None,"none") and f.get("acodec") not in (None,"none") and (h(f)==0 or h(f)<=720)]
    video = [f for f in formats if f.get("vcodec") not in (None,"none") and f.get("acodec") in (None,"none") and (h(f)==0 or h(f)<=720)]
    audio = [f for f in formats if f.get("vcodec") in (None,"none") and f.get("acodec") not in (None,"none")]
    combined.sort(key=lambda f:(min(h(f) or 720,720),br(f)), reverse=True)
    video.sort(key=lambda f:(min(h(f) or 720,720),br(f)), reverse=True)
    audio.sort(key=br, reverse=True)
    return combined, video, audio


def _fragment_url(fmt: dict, frag: dict) -> str:
    from urllib.parse import urljoin
    if frag.get("url"):
        return str(frag["url"])
    base = str(fmt.get("fragment_base_url") or fmt.get("url") or "")
    path = str(frag.get("path") or "")
    return urljoin(base, path) if base and path else ""


def _download_fragment_window(fmt: dict, info: dict, start: float, end: float, target: Path) -> tuple[Path, float]:
    """Baixa apenas os fragments DASH/dashy que cobrem a janela pedida.

    Corrige o caso dos formatos ``dashy`` do YouTube em que os fragments existem,
    mas vários não trazem ``duration``. Antes, cada fragmento sem duração era
    tratado como init enquanto a timeline ainda estava vazia, fazendo a função
    concluir incorretamente que não havia mídia utilizável.
    """
    fragments = fmt.get("fragments")
    if not isinstance(fragments, list) or not fragments:
        raise RuntimeError("Formato não possui lista concreta de fragmentos.")

    resolved = []
    for pos, frag in enumerate(fragments):
        if not isinstance(frag, dict):
            continue
        url = _fragment_url(fmt, frag)
        if not url:
            continue
        item = dict(frag)
        item["resolved_url"] = url
        item["_pos"] = pos
        resolved.append(item)

    if not resolved:
        raise RuntimeError(
            f"A lista possui {len(fragments)} fragments, mas nenhum trouxe URL/path resolvível "
            f"(fragment_base_url={'sim' if fmt.get('fragment_base_url') else 'não'})."
        )

    known_durations = []
    for frag in resolved:
        try:
            d = float(frag.get("duration") or 0)
        except Exception:
            d = 0.0
        if d > 0:
            known_durations.append(d)

    default_duration = 0.0
    if known_durations:
        vals = sorted(known_durations)
        default_duration = vals[len(vals)//2]
    else:
        # ``dashy`` pode expor todos os fragments sem duration. Nesse caso usamos
        # a duração total conhecida para mapear a janela de forma conservadora.
        total_duration = float(info.get("duration") or fmt.get("duration") or 0)
        if total_duration > 0:
            default_duration = total_duration / max(1, len(resolved))

    if default_duration <= 0:
        raise RuntimeError(
            f"Há {len(resolved)} fragments resolvíveis, mas nenhum informa duration e o vídeo não trouxe duração total."
        )

    # Só tratamos um fragmento como init quando há um sinal forte disso: ele vem
    # antes do primeiro fragmento com duração conhecida. Quando *todos* estão sem
    # duration (caso comum do dashy), nenhum é descartado como init.
    init_frags = []
    media_frags = list(resolved)
    if known_durations:
        first_media = None
        for i, frag in enumerate(resolved):
            try:
                if float(frag.get("duration") or 0) > 0:
                    first_media = i
                    break
            except Exception:
                pass
        if first_media and first_media > 0:
            init_frags = resolved[:first_media]
            media_frags = resolved[first_media:]

    timeline = []
    clock = 0.0
    for frag in media_frags:
        try:
            dur = float(frag.get("duration") or 0)
        except Exception:
            dur = 0.0
        if dur <= 0:
            dur = default_duration
        if dur <= 0:
            continue
        timeline.append({**frag, "start": clock, "end": clock + dur, "duration": dur})
        clock += dur

    if not timeline:
        raise RuntimeError(
            f"Nenhum fragmento de mídia utilizável foi encontrado após resolver {len(resolved)} fragments."
        )

    idx = [i for i, x in enumerate(timeline) if x["end"] > start and x["start"] < end]
    if not idx:
        raise RuntimeError(
            f"A janela {start:.1f}s–{end:.1f}s não foi localizada nos fragments "
            f"(timeline estimada {timeline[-1]['end']:.1f}s, fragments={len(timeline)}, duração padrão={default_duration:.3f}s)."
        )

    first = max(0, idx[0] - 1)
    last = min(len(timeline) - 1, idx[-1] + 1)
    selected = timeline[first:last + 1]
    offset = max(0.0, start - selected[0]["start"])

    headers = _hls_http_headers(fmt, info)
    session = requests.Session()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".part")
    if tmp.exists():
        tmp.unlink()

    def apply_range(headers: dict[str, str], frag: dict) -> None:
        br = frag.get("range") or frag.get("byterange")
        if isinstance(br, (list, tuple)) and len(br) == 2:
            headers["Range"] = f"bytes={int(br[0])}-{int(br[1])}"
        elif isinstance(br, dict):
            a = br.get("start")
            b = br.get("end")
            if a is not None and b is not None:
                headers["Range"] = f"bytes={int(a)}-{int(b)}"
        elif isinstance(br, str):
            m = re.match(r"^(?:bytes=)?(\d+)-(\d+)$", br.strip())
            if m:
                headers["Range"] = f"bytes={m.group(1)}-{m.group(2)}"

    try:
        with tmp.open("wb") as out:
            # Se houver init explícito, ele precisa vir antes da janela selecionada.
            for frag in init_frags + selected:
                h = dict(headers)
                if frag.get("http_headers"):
                    h.update({str(k): str(v) for k, v in frag["http_headers"].items() if v is not None})
                apply_range(h, frag)
                r = _http_get_retry(session, frag["resolved_url"], h, timeout=35)
                out.write(r.content)
        tmp.replace(target)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise

    if not target.exists() or target.stat().st_size < 10_000:
        raise RuntimeError("Os fragments foram baixados, mas o arquivo temporário ficou vazio/incompleto.")
    return target, offset



def _http_range_proxy_candidates(info: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """Escolhe URLs HTTPS normais para o fallback de proxy local por byte-range.

    O formato ``dashy`` do yt-dlp fatia um arquivo HTTPS progressivo em blocos de
    bytes de 10 MiB. Esses blocos NÃO correspondem a timestamps; concatenar apenas
    os blocos do meio produz um MP4/WebM inválido. Para cortes temporais usamos a
    URL HTTPS original por trás do dashy e deixamos o FFmpeg fazer seek contra um
    proxy localhost. O proxy converte os Range requests do FFmpeg em pequenas
    requisições ao GoogleVideo, evitando baixar o vídeo inteiro.
    """
    formats = []
    for f in (info.get("formats") or []):
        if not f.get("format_id") or not f.get("url"):
            continue
        proto = str(f.get("protocol") or "").lower()
        if proto not in {"http", "https"}:
            continue
        ext = str(f.get("ext") or "").lower()
        if ext in {"mhtml", "jpg", "jpeg", "png", "webp"}:
            continue
        formats.append(f)

    def h(f):
        try: return int(f.get("height") or 0)
        except Exception: return 0
    def br(f):
        try: return float(f.get("tbr") or f.get("abr") or 0)
        except Exception: return 0.0
    def vcodec_rank(f):
        c = str(f.get("vcodec") or "").lower()
        # H.264 costuma ser mais leve/compatível para o FFmpeg local; depois VP9/AV1.
        if c.startswith(("avc", "h264")): return 3
        if c.startswith(("vp9", "vp0")): return 2
        if c.startswith(("av01", "av1")): return 1
        return 0
    def a_rank(f):
        c = str(f.get("acodec") or "").lower()
        ext = str(f.get("ext") or "").lower()
        return (2 if ext in {"m4a", "mp4"} else 1, 2 if c.startswith(("mp4a", "aac")) else 1)

    combined = [f for f in formats if f.get("vcodec") not in (None,"none") and f.get("acodec") not in (None,"none") and (h(f)==0 or h(f)<=720)]
    video = [f for f in formats if f.get("vcodec") not in (None,"none") and f.get("acodec") in (None,"none") and (h(f)==0 or h(f)<=720)]
    audio = [f for f in formats if f.get("vcodec") in (None,"none") and f.get("acodec") not in (None,"none")]
    combined.sort(key=lambda f:(vcodec_rank(f), min(h(f) or 720,720), br(f)), reverse=True)
    video.sort(key=lambda f:(vcodec_rank(f), min(h(f) or 720,720), br(f)), reverse=True)
    audio.sort(key=lambda f:(a_rank(f), br(f)), reverse=True)
    return combined, video, audio


def _render_section_via_range_proxy(video_fmt: dict, info: dict, output: Path, start: float, duration: float, audio_fmt: dict | None = None) -> Path:
    """Faz seek remoto sem dar a URL GoogleVideo diretamente ao FFmpeg.

    Um HTTP server temporário em 127.0.0.1 encaminha somente byte-ranges pedidos
    pelo FFmpeg. Assim o FFmpeg consegue ler o cabeçalho/índice do MP4/WebM e buscar
    os bytes do timestamp desejado, mas nunca recebe a URL assinada e nunca precisa
    baixar as horas inteiras da live.
    """
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

    MAX_PROXY_CHUNK = 12 * 1024 * 1024

    def entry(fmt: dict):
        size = 0
        try:
            size = int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)
        except Exception:
            size = 0
        return {
            "url": str(fmt.get("url") or ""),
            "headers": _hls_http_headers(fmt, info),
            "size": size,
            "content_type": "audio/mp4" if fmt.get("vcodec") in (None,"none") else "video/mp4",
        }

    routes = {"/video": entry(video_fmt)}
    if audio_fmt is not None:
        routes["/audio"] = entry(audio_fmt)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *_args):
            return

        def do_HEAD(self):
            item = routes.get(self.path.split("?",1)[0])
            if not item:
                self.send_error(404); return
            self.send_response(200)
            self.send_header("Accept-Ranges", "bytes")
            if item["size"] > 0:
                self.send_header("Content-Length", str(item["size"]))
            self.send_header("Content-Type", item["content_type"])
            self.end_headers()

        def do_GET(self):
            route = self.path.split("?",1)[0]
            item = routes.get(route)
            if not item:
                self.send_error(404); return
            raw_range = self.headers.get("Range") or ""
            m = re.match(r"bytes=(\d+)-(\d*)", raw_range)
            if m:
                begin = int(m.group(1)); requested_end = int(m.group(2)) if m.group(2) else None
            else:
                begin = 0; requested_end = None
            total = int(item["size"] or 0)
            if total and begin >= total:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.end_headers(); return
            end = requested_end if requested_end is not None else begin + MAX_PROXY_CHUNK - 1
            end = min(end, begin + MAX_PROXY_CHUNK - 1)
            if total:
                end = min(end, total - 1)
            if end < begin:
                end = begin

            parts = urlsplit(item["url"])
            q = dict(parse_qsl(parts.query, keep_blank_values=True))
            # GoogleVideo aceita byte range também no query param. Isso é mais
            # consistente que depender de como cada CDN interpreta o header Range.
            q["range"] = f"{begin}-{end}"
            upstream = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), parts.fragment))
            hdr = dict(item["headers"]); hdr.pop("Range", None)
            resp = None
            last_error = None
            for attempt in range(3):
                try:
                    resp = requests.get(upstream, headers=hdr, timeout=35, allow_redirects=True, stream=True)
                    if resp.status_code in (200, 206):
                        break
                    last_error = f"HTTP {resp.status_code}"
                    resp.close(); resp = None
                except requests.RequestException as exc:
                    last_error = str(exc); resp = None
                time.sleep(0.6 * (attempt + 1))
            if resp is None:
                self.send_error(502, f"Falha no upstream: {last_error or 'sem resposta'}"); return

            expected = end - begin + 1
            upstream_len = resp.headers.get("Content-Length")
            try: content_len = int(upstream_len) if upstream_len else expected
            except Exception: content_len = expected
            # Nunca deixe uma resposta 200 sem range fazer o proxy despejar o arquivo todo.
            content_len = min(content_len, expected)
            self.send_response(206)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", resp.headers.get("Content-Type") or item["content_type"])
            self.send_header("Content-Range", f"bytes {begin}-{begin + content_len - 1}/{total if total else '*'}")
            self.send_header("Content-Length", str(content_len))
            self.send_header("Connection", "close")
            self.end_headers()
            remaining = content_len
            try:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk or remaining <= 0:
                        continue
                    piece = chunk[:remaining]
                    self.wfile.write(piece)
                    remaining -= len(piece)
                    if remaining <= 0:
                        break
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                resp.close()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    video_url = f"http://127.0.0.1:{port}/video"
    audio_url = f"http://127.0.0.1:{port}/audio" if audio_fmt is not None else None
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        if audio_url:
            cmd = [
                "ffmpeg","-y","-rw_timeout","30000000","-ss",f"{max(0,start):.3f}","-i",video_url,
                "-rw_timeout","30000000","-ss",f"{max(0,start):.3f}","-i",audio_url,
                "-t",f"{duration:.3f}","-map","0:v:0","-map","1:a:0",
                "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-shortest","-movflags","+faststart",str(output)
            ]
        else:
            cmd = [
                "ffmpeg","-y","-rw_timeout","30000000","-ss",f"{max(0,start):.3f}","-i",video_url,
                "-t",f"{duration:.3f}","-map","0:v:0","-map","0:a?",
                "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-movflags","+faststart",str(output)
            ]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=max(180, int(duration * 8)))
        if proc.returncode != 0 or not output.exists() or output.stat().st_size < 10_000:
            detail = (proc.stderr or proc.stdout or "Erro desconhecido do FFmpeg")[-1800:]
            raise RuntimeError(f"FFmpeg via proxy local não conseguiu montar o trecho: {detail}")
        return output
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)

def _probe_fallback_clients(video_id: str) -> list[tuple[str,dict]]:
    """Consulta clientes adicionais que podem expor DASH/HLS mesmo quando mweb não expõe HLS.

    Nenhum desses fallbacks baixa o arquivo completo; servem apenas para descobrir manifests/fragments.
    """
    found=[]
    for client in ("web_safari", "tv", "android_vr", "web_embedded"):
        info, _ = _probe_youtube_info_with_pot(video_id, client, False)
        if info:
            found.append((client,info))
    return found

def _render_local_section(input_video: Path, output: Path, offset: float, duration: float, input_audio: Path | None = None, audio_offset: float = 0.0) -> Path:
    """Gera o pequeno MP4 local exato. Entradas são arquivos locais, nunca URLs remotas."""
    output.parent.mkdir(parents=True, exist_ok=True)
    if input_audio is None:
        cmd = [
            "ffmpeg","-y","-ss",f"{max(0,offset):.3f}","-i",str(input_video),
            "-t",f"{duration:.3f}","-map","0:v:0","-map","0:a?",
            "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-movflags","+faststart",str(output)
        ]
    else:
        cmd = [
            "ffmpeg","-y","-ss",f"{max(0,offset):.3f}","-i",str(input_video),
            "-ss",f"{max(0,audio_offset):.3f}","-i",str(input_audio),
            "-t",f"{duration:.3f}","-map","0:v:0","-map","1:a:0",
            "-c:v","libx264","-preset","veryfast","-crf","23","-c:a","aac","-shortest","-movflags","+faststart",str(output)
        ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if proc.returncode != 0 or not output.exists() or output.stat().st_size < 10_000:
        detail=(proc.stderr or proc.stdout or "Erro desconhecido do FFmpeg")[-1400:]
        raise RuntimeError(f"FFmpeg não conseguiu montar o trecho local: {detail}")
    return output


def _download_youtube_section(video_id: str, start: float, end: float, section_id: int) -> Path:
    """v10.14.4 — seleção de trecho sem download completo.

    Ordem: HLS por segmentos -> DASH/fragmentos nativos -> clientes alternativos.
    Em nenhum caminho o FFmpeg recebe URL remota do GoogleVideo.
    """
    if end <= start:
        raise HTTPException(422, "Intervalo de corte inválido.")
    prefix=f"{video_id}.section.{section_id}"
    for old in SOURCE_DIR.glob(f"{prefix}.*"):
        try: old.unlink()
        except OSError: pass

    primary,diag=_probe_youtube_info_with_pot(video_id,"mweb",True)
    if not primary:
        detail=(diag or "Falha ao consultar formatos.")[-1400:]
        if any(x in detail.lower() for x in ("connection refused","actively refused","failed to establish","bgutil","pot provider","4416")):
            raise HTTPException(503,"O PO Token Provider não está disponível. Inicie o servidor bgutil na porta 4416 e tente novamente. Detalhe técnico: "+detail)
        raise HTTPException(502,"Não consegui consultar os streams do YouTube com PO Token. Detalhe técnico: "+detail)

    duration=max(1.0,float(end-start))
    attempts=[]
    sources=[("mweb+PO",primary)]
    # Primeiro tenta os formatos normais. Em seguida pede ao extractor do yt-dlp
    # representações "dashy"/"incomplete". Esse é o fallback importante para
    # vídeos longos em que o JSON normal traz somente URLs HTTPS sem fragments.
    sources.extend(_probe_fallback_clients(video_id))
    expanded_clients = (("mweb+PO+dashy", "mweb", True), ("web+dashy", "web", False), ("tv+dashy", "tv", False))
    for label, client, use_pot in expanded_clients:
        info, extra_diag = _probe_youtube_info_with_pot(video_id, client, use_pot, expanded_formats=True)
        if info:
            sources.append((label, info))
        elif extra_diag:
            attempts_hint = extra_diag[-300:]

    def try_hls(source_name,info):
        combined,videos,audios=_hls_format_candidates(info)
        for fmt in combined[:3]:
            raw=SOURCE_DIR/f"{prefix}.hlsmux.{fmt.get('format_id')}.bin"; out=SOURCE_DIR/f"{prefix}.mp4"
            try:
                raw,off=_download_hls_window(fmt,info,start,end,raw)
                return _render_local_section(raw,out,off,duration)
            except Exception as exc:
                attempts.append(f"[{source_name} HLS {fmt.get('format_id')}] {exc}")
            finally:
                try: raw.unlink()
                except OSError: pass
        for vf in videos[:3]:
            for af in audios[:2]:
                rv=SOURCE_DIR/f"{prefix}.hlsv.{vf.get('format_id')}.bin"; ra=SOURCE_DIR/f"{prefix}.hlsa.{af.get('format_id')}.bin"; out=SOURCE_DIR/f"{prefix}.mp4"
                try:
                    rv,vo=_download_hls_window(vf,info,start,end,rv)
                    ra,ao=_download_hls_window(af,info,start,end,ra)
                    return _render_local_section(rv,out,vo,duration,ra,ao)
                except Exception as exc:
                    attempts.append(f"[{source_name} HLS {vf.get('format_id')}+{af.get('format_id')}] {exc}")
                finally:
                    for x in (rv,ra):
                        try: x.unlink()
                        except OSError: pass
        return None

    def try_fragments(source_name,info):
        combined,videos,audios=_fragment_format_candidates(info)

        def is_dashy_byte_chunks(fmt):
            frags = fmt.get("fragments") or []
            if not frags:
                return False
            # O build_fragments do YouTube/yt-dlp para formats=dashy gera blocos
            # de 10 MiB com ?range=... e sem duration. Eles são byte chunks do
            # arquivo progressivo, não media segments por timestamp.
            has_duration = any(isinstance(x,dict) and x.get("duration") not in (None,0) for x in frags)
            sample_urls = [str((x or {}).get("url") or "") for x in frags[:3] if isinstance(x,dict)]
            return (not has_duration) and any("range=" in u for u in sample_urls)

        combined = [f for f in combined if not is_dashy_byte_chunks(f)]
        videos = [f for f in videos if not is_dashy_byte_chunks(f)]
        audios = [f for f in audios if not is_dashy_byte_chunks(f)]
        for fmt in combined[:3]:
            raw=SOURCE_DIR/f"{prefix}.fragmux.{fmt.get('format_id')}.bin"; out=SOURCE_DIR/f"{prefix}.mp4"
            try:
                raw,off=_download_fragment_window(fmt,info,start,end,raw)
                return _render_local_section(raw,out,off,duration)
            except Exception as exc:
                attempts.append(f"[{source_name} fragments {fmt.get('format_id')}] {exc}")
            finally:
                try: raw.unlink()
                except OSError: pass
        for vf in videos[:3]:
            for af in audios[:2]:
                rv=SOURCE_DIR/f"{prefix}.fragv.{vf.get('format_id')}.bin"; ra=SOURCE_DIR/f"{prefix}.fraga.{af.get('format_id')}.bin"; out=SOURCE_DIR/f"{prefix}.mp4"
                try:
                    rv,vo=_download_fragment_window(vf,info,start,end,rv)
                    ra,ao=_download_fragment_window(af,info,start,end,ra)
                    return _render_local_section(rv,out,vo,duration,ra,ao)
                except Exception as exc:
                    attempts.append(f"[{source_name} fragments {vf.get('format_id')}+{af.get('format_id')}] {exc}")
                finally:
                    for x in (rv,ra):
                        try: x.unlink()
                        except OSError: pass
        return None

    # Fallback principal para HTTPS/dashy: proxy local por byte-range.
    # Importante: os fragments criados por formats=dashy são blocos de 10 MiB
    # do arquivo progressivo, não pedaços temporais. Por isso o proxy vem antes
    # do concatenador de fragments: ele permite ao FFmpeg fazer seek correto no
    # container sem abrir a URL GoogleVideo diretamente.
    for name, info in sources:
        combined_http, videos_http, audios_http = _http_range_proxy_candidates(info)
        for fmt in combined_http[:2]:
            out = SOURCE_DIR / f"{prefix}.mp4"
            try:
                got = _render_section_via_range_proxy(fmt, info, out, start, duration)
                if got: return got
            except Exception as exc:
                attempts.append(f"[{name} range-proxy {fmt.get('format_id')}] {exc}")
                try: out.unlink()
                except OSError: pass
        for vf in videos_http[:3]:
            for af in audios_http[:2]:
                out = SOURCE_DIR / f"{prefix}.mp4"
                try:
                    got = _render_section_via_range_proxy(vf, info, out, start, duration, af)
                    if got: return got
                except Exception as exc:
                    attempts.append(f"[{name} range-proxy {vf.get('format_id')}+{af.get('format_id')}] {exc}")
                    try: out.unlink()
                    except OSError: pass

    for name,info in sources:
        got=try_hls(name,info)
        if got: return got
        got=try_fragments(name,info)
        if got: return got

    summaries=[]
    for name,info in sources:
        hc,hv,ha=_hls_format_candidates(info); fc,fv,fa=_fragment_format_candidates(info)
        summaries.append(f"{name}: HLS={len(hc)}/{len(hv)}/{len(ha)}, fragments={len(fc)}/{len(fv)}/{len(fa)}")
    last=(attempts[-1] if attempts else "; ".join(summaries))[-1200:]
    raise HTTPException(502,
        "O PO Token funcionou, mas não consegui concluir o corte nem pelo proxy local de byte-range nem pelos fallbacks segmentados. "
        "Tentei proxy local HTTPS, HLS, DASH nativo e formatos dashy/incomplete, sem baixar o vídeo completo. "
        f"Diagnóstico: {'; '.join(summaries)}. Última tentativa: {last}")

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

        for item in sorted(items, key=rank):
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
            temp = SOURCE_DIR / f"{video_id}.captions.api.vtt"
            temp.write_bytes(downloaded.content)
            parsed = _parse_vtt_subtitles(temp)
            if parsed:
                print(f"[captions-api] Legenda oficial obtida para {video_id}: {len(parsed)} segmentos.")
                return parsed
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[captions-api] Falha para {video_id}: {exc}")
    return []


def _youtube_auto_subtitles(video_id: str, request: Request | None = None) -> list[dict]:
    """Obtém legendas sem baixar o vídeo inteiro.

    Em produção, quando há sessão YouTube, tenta primeiro a API oficial. O yt-dlp fica
    como fallback para desenvolvimento/local e para casos em que a API não disponibiliza
    a faixa. Assim um 429/403 do youtube.com não mascara uma legenda acessível ao dono.
    """
    prefix = SOURCE_DIR / f"{video_id}.captions"

    def parsed_cached() -> list[dict]:
        candidates = sorted(SOURCE_DIR.glob(f"{video_id}.captions*.vtt"))
        for lang in ("pt-BR", "pt", "en"):
            for candidate in candidates:
                if f".{lang}." in candidate.name or candidate.name.endswith(f".{lang}.vtt"):
                    parsed = _parse_vtt_subtitles(candidate)
                    if parsed:
                        return parsed
        for candidate in candidates:
            parsed = _parse_vtt_subtitles(candidate)
            if parsed:
                return parsed
        return []

    cached = parsed_cached()
    if cached:
        return cached

    if request is not None:
        official = _youtube_captions_api(request, video_id)
        if official:
            return official
        # Em datacenter (Render), insistir em scraping de captions após a API oficial
        # falhar costuma terminar em 429/403 do youtube.com. Em produção preferimos
        # devolver "sem faixa" e seguir para Gemini + transcrição dos trechos finais.
        allow_cloud_scraping = os.getenv("YT_DLP_CAPTIONS_FALLBACK", "false").lower() == "true"
        if PRODUCTION and not allow_cloud_scraping:
            print(f"[captions] API oficial sem faixa para {video_id}; yt-dlp captions ignorado no Render.")
            return []

    url = f"https://www.youtube.com/watch?v={video_id}"
    common = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist", "--force-ipv4",
        "--js-runtimes", "node",
        "--remote-components", "ejs:github",
        "--skip-download",
        "--write-subs", "--write-auto-subs",
        "--sub-langs", "pt-BR,pt,en,all,-live_chat",
        "--sub-format", "vtt",
        "-o", str(prefix) + ".%(ext)s",
    ]
    attempts = [
        ["--extractor-args", "youtube:player_client=web"],
        ["--extractor-args", "youtube:player_client=android"],
        ["--extractor-args", "youtube:player_client=mweb"],
    ]
    if os.getenv("POT_PROVIDER_URL"):
        attempts.append(_pot_yt_args("mweb"))

    diagnostics = []
    for extra in attempts:
        try:
            proc = subprocess.run(
                common + extra + [url],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                check=False, timeout=180,
            )
            if proc.stderr:
                diagnostics.append(proc.stderr[-1200:])
        except Exception as exc:
            diagnostics.append(str(exc))
        parsed = parsed_cached()
        if parsed:
            return parsed

    if diagnostics:
        print(f"[captions] Falha ao obter legendas de {video_id}: {diagnostics[-1]}")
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
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=240)
        if proc.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size < 1000:
            detail = (proc.stderr or proc.stdout or "FFmpeg não gerou o áudio.")[-900:]
            print(f"[transcribe] FFmpeg falhou: {detail}")
            if strict:
                raise HTTPException(500, "Não consegui extrair o áudio do trecho com FFmpeg: " + detail)
            return []

        model = (model_override or os.getenv("OPENAI_TRANSCRIBE_MODEL", "whisper-1")).strip() or "whisper-1"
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
                timeout=300,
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



def _download_youtube_audio_for_transcription(video_id: str) -> Path | None:
    """Obtém uma cópia de áudio leve para descoberta editorial pela OpenAI.

    Só é usada quando a API oficial de captions não entrega texto. Mantemos o arquivo
    em cache durante a vida da instância para que um retry não consulte o YouTube de novo.
    """
    cached = [x for x in SOURCE_DIR.glob(f"{video_id}.discovery-audio.*") if x.is_file() and x.stat().st_size > 10_000]
    if cached:
        return cached[0]
    url = _youtube_public_url(video_id)
    output = str(SOURCE_DIR / f"{video_id}.discovery-audio.%(ext)s")
    common = [
        sys.executable, "-m", "yt_dlp", "--no-playlist", "--force-ipv4",
        "--js-runtimes", "node", "--remote-components", "ejs:github",
        "-f", "bestaudio[abr<=96]/bestaudio/best[height<=360]",
        "--extract-audio", "--audio-format", "mp3", "--audio-quality", "7",
        "-o", output,
    ]
    attempts = []
    if os.getenv("POT_PROVIDER_URL"):
        attempts.append(_pot_yt_args("mweb"))
    attempts += [
        ["--extractor-args", "youtube:player_client=web_safari"],
        ["--extractor-args", "youtube:player_client=android"],
        ["--extractor-args", "youtube:player_client=web"],
    ]
    diagnostics=[]
    for extra in attempts:
        try:
            proc=subprocess.run(common+extra+[url], capture_output=True, text=True,
                encoding="utf-8", errors="replace", check=False, timeout=900)
            if proc.stderr: diagnostics.append(proc.stderr[-1200:])
        except Exception as exc:
            diagnostics.append(str(exc))
        cached=[x for x in SOURCE_DIR.glob(f"{video_id}.discovery-audio.*") if x.is_file() and x.stat().st_size > 10_000]
        if cached:
            print(f"[transcribe-discovery] Áudio obtido para {video_id}: {cached[0].name}")
            return cached[0]
    if diagnostics:
        print(f"[transcribe-discovery] Não consegui obter áudio de {video_id}: {diagnostics[-1]}")
    return None


def _openai_transcribe_discovery(video_id: str) -> list[dict]:
    """Transcreve o vídeo em blocos para permitir descoberta sem captions do YouTube."""
    source=_download_youtube_audio_for_transcription(video_id)
    if not source:
        return []
    total=_duration_seconds(source)
    if total <= 0:
        return []
    chunk_seconds=max(300, min(1200, int(os.getenv("OPENAI_DISCOVERY_CHUNK_SECONDS", "900"))))
    result=[]
    offset=0.0
    while offset < total:
        duration=min(float(chunk_seconds), total-offset)
        chunk=_openai_transcribe_interval(source, offset, duration)
        for x in chunk:
            result.append({"start": offset+float(x["start"]), "end": offset+float(x["end"]), "text": x["text"]})
        offset += duration
    if result:
        print(f"[transcribe-discovery] OpenAI transcreveu {video_id}: {len(result)} segmentos em {math.ceil(total/chunk_seconds)} bloco(s).")
    return result

def _subtitles_for_interval(subtitles: list[dict], start: float, end: float) -> list[dict]:
    selected = []
    for item in subtitles or []:
        try:
            a = float(item.get("start", 0))
            b = float(item.get("end", 0))
        except (TypeError, ValueError):
            continue
        if b <= start or a >= end:
            continue
        selected.append({"start": a, "end": b, "text": str(item.get("text") or "").strip()})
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


def _relative_subtitles(subtitles: list[dict] | None, original_start: float) -> list[dict]:
    """Converte timestamps absolutos do Gemini para a timeline do trecho baixado."""
    result = []
    for item in subtitles or []:
        start = _seconds(item.get("start")) - original_start
        end = _seconds(item.get("end")) - original_start
        text = str(item.get("text") or "").strip()
        if not text or end <= 0 or end <= start:
            continue
        result.append({"start": max(0.0, start), "end": max(0.0, end), "text": text})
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
    for item in subtitles:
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
    title = re.sub(r"\\s+", " ", str(overlay_text or "")).strip()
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
    ass_path = _write_ass_subtitles(job_id, subtitles, start, seconds, caption_preset, safe_zone, overlay_text, overlay_position)
    action_x = max(0.08, min(0.92, float(crop_x if crop_x is not None else 0.5)))
    crop_zoom = max(1.0, min(2.5, float(crop_zoom or 1.0)))
    brightness = max(-0.15, min(0.15, float(brightness)))
    contrast = max(0.7, min(1.3, float(contrast)))
    saturation = max(0.0, min(2.0, float(saturation)))
    volume = max(0.0, min(2.0, float(volume)))
    grade = f"eq=brightness={brightness:.4f}:contrast={contrast:.4f}:saturation={saturation:.4f}"

    if output_format == "horizontal":
        base = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2"
    elif output_format == "square":
        base = f"scale={1080*crop_zoom:.0f}:{1080*crop_zoom:.0f}:force_original_aspect_ratio=increase,crop=1080:1080:(iw-1080)*{action_x:.4f}:(ih-1080)/2"
    elif output_format == "portrait":
        base = f"scale={1080*crop_zoom:.0f}:{1350*crop_zoom:.0f}:force_original_aspect_ratio=increase,crop=1080:1350:(iw-1080)*{action_x:.4f}:(ih-1350)/2"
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
        base = f"scale=-2:{1920*crop_zoom:.0f},crop=1080:1920:(iw-1080)*({expr}):(ih-1920)/2"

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
            f"[face]crop=iw*{bw:.4f}:ih*{bh:.4f}:iw*{bx:.4f}:ih*{by:.4f},scale=430:-2[pip];"
            f"[bg][pip]overlay=W-w-36:72:enable={enable},{grade}[graded]"
        )
        out_label = "graded"
        if ass_path:
            fc += f";[graded]ass={ass_path.name}[vout]"
            out_label = "vout"
        cmd = ["ffmpeg", "-y", "-ss", str(round(start, 2)), "-i", str(source), "-t", str(round(seconds, 2)),
               "-filter_complex", fc, "-map", f"[{out_label}]", "-map", "0:a?", "-c:v", "libx264",
               "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-movflags", "+faststart", str(output)]
    else:
        vf = f"{base},{grade}"
        if ass_path:
            vf = f"{vf},ass={ass_path.name}"
        cmd = ["ffmpeg", "-y", "-ss", str(round(start, 2)), "-i", str(source), "-t", str(round(seconds, 2)),
               "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
               "-c:a", "aac", "-movflags", "+faststart", str(output)]

    target = cmd.pop()
    if mute_audio or volume <= 0:
        cmd.append("-an")
    else:
        cmd.extend(["-af", f"volume={volume:.3f}"])
    cmd.append(target)

    try:
        subprocess.run(cmd, cwd=str(CLIP_DIR), capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    except subprocess.CalledProcessError as exc:
        raise HTTPException(500, f"FFmpeg não conseguiu criar o corte: {exc.stderr[-1200:]}")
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
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise HTTPException(422, "Identificador do YouTube inválido.")
    ext = _safe_source_extension(file.filename)
    target = SOURCE_DIR / f"{video_id}.upload{ext}"
    await _stream_source_upload(file, target)
    duration = _duration_seconds(target)
    request.session[f"source_mode:{video_id}"] = "upload"
    return {"ok": True, "video_id": video_id, "duration_seconds": round(duration, 2), "source_url": f"/media/sources/{target.name}", "source_mode": "upload"}


@app.get("/api/editor/source/{video_id}")
def prepare_editor_source(video_id: str, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")

    if video_id.startswith("local_"):
        if not _local_video_id(request, video_id):
            raise HTTPException(404, "Arquivo não encontrado.")
        source_mode = "upload"
    else:
        source_mode = request.session.get(f"source_mode:{video_id}", "youtube")
    if source_mode == "upload":
        source = _uploaded_source(video_id)
        if source:
            total = _duration_seconds(source)
            rel = source.relative_to(MEDIA_DIR).as_posix()
            return {
                "video_id": video_id,
                "duration_seconds": round(total, 2),
                "source_url": f"/media/{rel}",
                "source_mode": "upload",
            }
        if video_id.startswith("local_"):
            raise HTTPException(409, "O vídeo enviado não está mais disponível. Envie o arquivo novamente.")
        request.session.pop(f"source_mode:{video_id}", None)

    # IMPORTANTE: no modo YouTube o editor guiado NÃO baixa o vídeo inteiro.
    # Ele recebe apenas duração + embed para o usuário escolher o intervalo.
    meta = _youtube_metadata(video_id)
    return {
        "video_id": video_id,
        "duration_seconds": round(meta["duration_seconds"], 2),
        "source_url": None,
        "embed_url": meta["embed_url"],
        "title": meta["title"],
        "thumbnail": meta["thumbnail"],
        "source_mode": "youtube_link",
    }


@app.post("/api/editor/transcribe")
def transcribe_editor_clip(body: EditorTranscribeCreate, request: Request):
    """Transcreve somente o intervalo selecionado no editor via OpenAI Audio API."""
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login para gerar legendas.")
    if not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "A chave OPENAI_API_KEY não está configurada no Render.")
    if body.end_seconds <= body.start_seconds:
        raise HTTPException(422, "O fim do corte precisa ser maior que o início.")

    requested_duration = float(body.end_seconds - body.start_seconds)
    if requested_duration > 600:
        raise HTTPException(422, "A geração de legendas está limitada a 10 minutos por vez.")

    source = None
    temporary_section = None
    start = float(body.start_seconds)
    end = float(body.end_seconds)
    try:
        if body.video_id.startswith("local_"):
            if not _local_video_id(request, body.video_id):
                raise HTTPException(404, "Arquivo não encontrado ou sem permissão.")
            source = _uploaded_source(body.video_id)
            if not source:
                raise HTTPException(409, "O vídeo enviado não está mais disponível. Envie-o novamente.")
            total = _duration_seconds(source)
            start = max(0.0, min(start, max(0.0, total - 0.1)))
            end = max(start, min(end, total))
            duration = end - start
            if duration <= 0:
                raise HTTPException(422, "O intervalo selecionado está fora da duração do vídeo.")
            transcribe_start = start
        else:
            source_mode = request.session.get(f"source_mode:{body.video_id}", "youtube")
            if source_mode == "upload":
                source = _uploaded_source(body.video_id)
                if not source:
                    raise HTTPException(409, "O vídeo enviado não está mais disponível. Envie-o novamente.")
                total = _duration_seconds(source)
                start = max(0.0, min(start, max(0.0, total - 0.1)))
                end = max(start, min(end, total))
                duration = end - start
                if duration <= 0:
                    raise HTTPException(422, "O intervalo selecionado está fora da duração do vídeo.")
                transcribe_start = start
            else:
                section_id = int(datetime.now(timezone.utc).timestamp() * 1000)
                temporary_section = _download_youtube_section(body.video_id, start, end, section_id)
                source = temporary_section
                duration = _duration_seconds(source)
                transcribe_start = 0.0

        # whisper-1 remains the OpenAI API option that currently returns timed segments.
        # The newer gpt-transcribe model returns transcript text but not these subtitle timestamps.
        cache_material = f"{body.video_id}:{start:.3f}:{end:.3f}:{source.stat().st_mtime_ns}:{source.stat().st_size}:whisper-1"
        cache_key = hashlib.sha1(cache_material.encode("utf-8")).hexdigest()[:24]
        cache_path = SOURCE_DIR / f"openai-captions-{cache_key}.json"
        if cache_path.exists():
            try:
                segments = json.loads(cache_path.read_text(encoding="utf-8"))
            except Exception:
                segments = []
        else:
            segments = _openai_transcribe_interval(
                source, transcribe_start, duration, model_override="whisper-1", strict=True
            )
            if segments:
                try:
                    cache_path.write_text(json.dumps(segments, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass

        if not segments:
            raise HTTPException(
                422,
                "A OpenAI não identificou fala audível nesse trecho. Escolha um intervalo com voz e tente novamente.",
            )

        cleaned = []
        for segment in segments:
            try:
                segment_start = max(0.0, float(segment.get("start", 0)))
                segment_end = min(float(duration), float(segment.get("end", 0)))
            except (TypeError, ValueError):
                continue
            text = re.sub(r"\s+", " ", str(segment.get("text") or "")).strip()
            if text and segment_end > segment_start:
                cleaned.append({
                    "start": round(segment_start, 3),
                    "end": round(segment_end, 3),
                    "text": text[:220],
                })
        if not cleaned:
            raise HTTPException(422, "A OpenAI não retornou segmentos de legenda para esse trecho.")
        return {
            "segments": cleaned,
            "duration_seconds": round(duration, 3),
            "model": "whisper-1",
            "cached": cache_path.exists(),
        }
    finally:
        if temporary_section:
            try:
                temporary_section.unlink(missing_ok=True)
            except OSError:
                pass


@app.post("/api/editor/preview")
def create_guided_preview(body: GuidedPreviewCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    half = max(5.0, min(30.0, body.window_seconds / 2))
    start = max(0.0, float(body.center_seconds) - half)
    end = start + min(60, body.window_seconds)
    preview_id = int(datetime.now(timezone.utc).timestamp()*1000)
    section = _download_youtube_section(body.video_id, start, end, preview_id)
    ext = section.suffix.lower() or ".mp4"
    target = CLIP_DIR / f"guided-preview-{preview_id}{ext}"
    try:
        section.replace(target)
    except OSError:
        import shutil
        shutil.copy2(section, target)
        try: section.unlink()
        except OSError: pass
    return {"preview_url": f"/media/clips/{target.name}", "start_seconds": round(start,2), "end_seconds": round(end,2)}


@app.post("/api/jobs/guided")
def create_guided_job(body: GuidedJobCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    if body.format not in {"short", "horizontal", "square", "portrait"}:
        raise HTTPException(422, "Formato inválido.")

    if body.video_id.startswith("local_"):
        if not _local_video_id(request, body.video_id):
            raise HTTPException(404, "Arquivo não encontrado.")
        source_mode = "upload"
    else:
        source_mode = request.session.get(f"source_mode:{body.video_id}", "youtube")
    job_id = int(datetime.now(timezone.utc).timestamp()*1000)
    requested_start = max(0.0, float(body.start_seconds))
    requested_end = float(body.end_seconds)
    if requested_end <= requested_start:
        raise HTTPException(422, "O fim do corte precisa ser maior que o início.")

    max_seconds = 180 if body.format == "short" else 600
    if requested_end - requested_start > max_seconds:
        label = "3 minutos" if body.format == "short" else "10 minutos"
        raise HTTPException(422, f"O corte guiado pode ter no máximo {label} neste beta.")

    section_source = None
    if source_mode == "upload":
        source = _uploaded_source(body.video_id)
        if not source:
            raise HTTPException(409, "O arquivo enviado não está mais disponível. Envie novamente ou use o link do YouTube.")
        total = _duration_seconds(source)
        start = min(requested_start, max(0.0, total - 1))
        end = min(requested_end, total)
        if end <= start:
            raise HTTPException(422, "O intervalo escolhido está fora da duração do vídeo.")
        abs_subs=[] if body.video_id.startswith("local_") else _subtitles_for_interval(_youtube_auto_subtitles(body.video_id),start,end)
        generated_abs_subs = _absolute_clip_subtitles(body.auto_subtitles, start, end-start)
        if generated_abs_subs:
            abs_subs = generated_abs_subs
        elif body.subtitle_text.strip():
            abs_subs = [{"start": start, "end": end, "text": body.subtitle_text.strip()}]
        _make_clip(
            source, job_id, start, end-start, body.crop_x if body.format != "horizontal" else None,
            body.format, crop_zoom=body.crop_zoom, subtitles=abs_subs, focus_sequence=body.focus_sequence,
            creator_box=body.creator_box, layout_mode=body.layout_mode,
            overlay_text=body.overlay_text, overlay_position=body.overlay_position,
            brightness=body.brightness, contrast=body.contrast, saturation=body.saturation,
            volume=body.volume, mute_audio=body.mute_audio,
        )
        effective_source_mode = "guided_upload"
    else:
        # Não prepara/baixa o vídeo inteiro. Baixa SOMENTE o intervalo escolhido.
        start, end = requested_start, requested_end
        section_source = _download_youtube_section(body.video_id, start, end, job_id)
        try:
            abs_subs=_subtitles_for_interval(_youtube_auto_subtitles(body.video_id),start,end)
            generated_abs_subs = _absolute_clip_subtitles(body.auto_subtitles, start, end-start)
            if generated_abs_subs:
                abs_subs = generated_abs_subs
            elif body.subtitle_text.strip():
                abs_subs = [{"start": start, "end": end, "text": body.subtitle_text.strip()}]
            rel_subs=_relative_subtitles(abs_subs,start)
            _make_clip(
                section_source, job_id, 0.0, end-start, body.crop_x if body.format != "horizontal" else None,
                body.format, crop_zoom=body.crop_zoom, subtitles=rel_subs, focus_sequence=body.focus_sequence,
                creator_box=body.creator_box, layout_mode=body.layout_mode,
                overlay_text=body.overlay_text, overlay_position=body.overlay_position,
                brightness=body.brightness, contrast=body.contrast, saturation=body.saturation,
                volume=body.volume, mute_audio=body.mute_audio,
            )
        finally:
            try:
                section_source.unlink()
            except OSError:
                pass
        effective_source_mode = "guided_youtube_section"

    elapsed = max(1, round(end-start))
    duration_label = f"{elapsed//60}min {elapsed%60:02d}s" if elapsed >= 60 else f"{elapsed}s"
    format_label = {"short": "9:16", "horizontal": "16:9", "square": "1:1", "portrait": "4:5"}.get(body.format, "9:16")
    job = {
        "id": job_id, "owner_id": _owner_id(request), "source": body.video_id, "type": "Video" if body.format == "horizontal" else "Short",
        "title": f"Corte manual {format_label}", "duration": duration_label,
        "start_seconds": round(start, 1), "end_seconds": round(end, 1),
        "score": None, "status": "Pronto para aprovação",
        "preview_url": f"/media/clips/clip-{job_id}.mp4",
        "settings": body.model_dump(), "source_mode": effective_source_mode,
        "crop_x": body.crop_x if body.format == "short" else None,
        "crop_zoom": body.crop_zoom if body.format != "horizontal" else 1.0,
        "creator_box": body.creator_box if body.format == "short" else None,
        "focus_sequence": body.focus_sequence if body.format == "short" else [],
        "layout_mode": body.layout_mode if body.format == "short" else "auto",
        "subtitles": abs_subs if 'abs_subs' in locals() else [],
        "subtitles_burned": bool(abs_subs) if 'abs_subs' in locals() else False,
        "format": body.format, "publication": None,
        "overlay_text": body.overlay_text, "overlay_position": body.overlay_position,
        "subtitle_text": body.subtitle_text,
        "brightness": body.brightness, "contrast": body.contrast, "saturation": body.saturation,
        "volume": body.volume, "mute_audio": body.mute_audio,
        "post_title": body.post_title.strip(), "post_description": body.post_description.strip(),
        "hashtags": body.hashtags.strip(),
        "target_platforms": [p for p in dict.fromkeys(body.target_platforms) if p in {"youtube","instagram","tiktok"}] or ["youtube"],
    }
    JOBS.insert(0, job)
    return {"created": [job], "optimized_section": source_mode != "upload"}


def _youtube_video_id(value: str) -> str:
    text = (value or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", text):
        return text
    patterns = [
        r"(?:youtube\.com/watch\?(?:[^#\s]*&)?v=)([A-Za-z0-9_-]{11})",
        r"(?:youtu\.be/)([A-Za-z0-9_-]{11})",
        r"(?:youtube\.com/shorts/)([A-Za-z0-9_-]{11})",
        r"(?:youtube\.com/live/)([A-Za-z0-9_-]{11})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    raise HTTPException(422, "Cole um link público válido do YouTube.")

def _youtube_public_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"

def _resolve_job_video(body: JobCreate) -> tuple[str, str]:
    video_id = _youtube_video_id(body.video_url or body.video_id)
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
        raise HTTPException(502, "O Gemini respondeu em um formato inesperado.")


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


def _extract_candidate_frames(clip: Path, tag: str, count: int = 3) -> list[str]:
    duration = max(1.0, _duration_seconds(clip))
    points = [duration * x for x in (0.22, 0.50, 0.78)][:count]
    out = []
    for i, at in enumerate(points):
        frame = SOURCE_DIR / f"verify-{tag}-{i}.jpg"
        cmd = ["ffmpeg", "-y", "-ss", f"{at:.2f}", "-i", str(clip), "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "5", str(frame)]
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45)
        if proc.returncode == 0 and frame.exists() and frame.stat().st_size:
            data = base64.b64encode(frame.read_bytes()).decode("ascii")
            out.append("data:image/jpeg;base64," + data)
        try:
            frame.unlink()
        except OSError:
            pass
    return out


def _openai_text_candidates(body: JobCreate, subtitles: list[dict]) -> list[dict]:
    lines = _caption_transcript_lines(subtitles)
    if not lines:
        return []
    chunks = _chunk_transcript(lines)
    model = os.getenv("OPENAI_TEXT_MODEL", "gpt-5.6-luna")
    target = min(20, max(body.quantity * 3, 8))
    keywords = ", ".join(body.keywords) if body.keywords else "nenhuma obrigatória"
    all_candidates = []
    per_chunk = min(8, max(3, math.ceil(target / max(1, len(chunks))) + 1))
    for idx, transcript in enumerate(chunks):
        prompt = (
            f"Você é o primeiro filtro editorial do Corta Pra Mim. Analise esta PARTE de uma transcrição com timestamps de um vídeo/live e escolha até {per_chunk} candidatos realmente fortes.\n"
            f"Objetivo do usuário: {body.focus}. Palavras-chave: {keywords}. Formato: {body.format}. Duração de cada candidato: {body.min_seconds} a {body.max_seconds} segundos.\n"
            "Priorize acontecimento real, reação forte, humor, surpresa, discussão, informação marcante, mudança de situação ou jogada. Penalize abertura, espera, silêncio, pedidos de like, leitura de chat sem contexto e fala genérica. O corte precisa funcionar sozinho e ter começo, acontecimento e fechamento.\n"
            f"Você está na parte {idx+1} de {len(chunks)}. Use SOMENTE timestamps existentes na transcrição.\n"
            'Retorne SOMENTE JSON válido: {"highlights":[{"start":"HH:MM:SS","end":"HH:MM:SS","score":90,"title":"título curto","reason":"por que vale o corte","caption":"resumo curto"}]}.\n\n'
            "TRANSCRIÇÃO:\n" + transcript
        )
        data = _openai_post({"model": model, "input": prompt, "max_output_tokens": 5000}, timeout=180)
        try:
            parsed = _extract_json(_openai_response_text(data))
        except Exception:
            continue
        for h in parsed.get("highlights", []) if isinstance(parsed, dict) else []:
            a, b = _seconds(h.get("start")), _seconds(h.get("end"))
            if b <= a:
                continue
            dur = b-a
            if dur < max(6, body.min_seconds-3) or dur > body.max_seconds+5:
                continue
            all_candidates.append({
                "start": a, "end": b,
                "score": max(0, min(100, int(h.get("score") or 0))),
                "title": str(h.get("title") or "Candidato editorial")[:100],
                "reason": str(h.get("reason") or "")[:500],
                "caption": str(h.get("caption") or "")[:1000],
            })
    all_candidates.sort(key=lambda h: h["score"], reverse=True)
    chosen = []
    for h in all_candidates:
        if any(abs(h["start"]-x["start"]) < max(20, body.max_seconds) for x in chosen):
            continue
        chosen.append(h)
        if len(chosen) >= target:
            break
    return chosen


def _openai_visual_rank(body: JobCreate, video_id: str, candidates: list[dict], subtitles: list[dict]) -> list[dict]:
    if not candidates:
        return []
    model = os.getenv("OPENAI_VISION_MODEL", "gpt-5.6-luna")
    verify = candidates[:min(10, max(body.quantity * 2, 6))]
    content = [{"type": "input_text", "text": (
        f"Você é o editor final do Corta Pra Mim. Compare os {len(verify)} candidatos abaixo. Cada candidato inclui transcrição e até 3 frames do trecho. "
        f"Escolha exatamente os melhores {body.quantity}, priorizando força do acontecimento, clareza, reação/ação visual e capacidade de funcionar sozinho. "
        "Para Shorts 9:16, estime action_crop_x (0 esquerda, 1 direita), creator_box x/y/w/h se houver facecam e uma focus_sequence simples relativa ao início do corte. "
        "Nesta etapa NÃO escreva o título/descrição final de publicação: apenas selecione e compreenda o acontecimento. Não altere start/end. Retorne SOMENTE JSON válido com highlights contendo candidate_id, score, reason, action_crop_x, creator_crop_x, creator_box e focus_sequence."
    )}]
    # Em produção, não consulte/baixe o mesmo vídeo repetidamente apenas para o ranking.
    # Isso reduz drasticamente chamadas yt-dlp no Render e evita transformar uma etapa
    # editorial opcional em causa de 429. A verificação visual por mídia pode ser
    # reativada explicitamente em ambiente controlado.
    visual_media_enabled = os.getenv("OPENAI_VISUAL_MEDIA_VERIFY", "false").strip().lower() in {"1","true","yes","on"}
    temp_clips = []
    for i, h in enumerate(verify):
        a, b = h["start"], h["end"]
        transcript = " ".join(x["text"] for x in _subtitles_for_interval(subtitles, a, b))[:5000]
        content.append({"type": "input_text", "text": f"CANDIDATO {i}: {_clock(a)} → {_clock(b)} | score inicial {h['score']} | {h['title']} | {h['reason']} | fala: {transcript}"})
        if visual_media_enabled:
            try:
                clip = _download_youtube_section(video_id, a, b, 900000 + i)
                temp_clips.append(clip)
                for data_url in _extract_candidate_frames(clip, f"{video_id}-{i}"):
                    content.append({"type": "input_image", "image_url": data_url, "detail": "low"})
            except Exception as exc:
                print(f"[openai-rank] verificação visual opcional ignorada: {str(exc)[:180]}")
    try:
        data = _openai_post({"model": model, "input": [{"role": "user", "content": content}], "max_output_tokens": 7000}, timeout=240)
        parsed = _extract_json(_openai_response_text(data))
        ranked = []
        for item in parsed.get("highlights", []) if isinstance(parsed, dict) else []:
            try:
                cid = int(item.get("candidate_id"))
            except Exception:
                continue
            if cid < 0 or cid >= len(verify):
                continue
            base = dict(verify[cid])
            box = item.get("creator_box") if isinstance(item.get("creator_box"), dict) else None
            if box:
                try:
                    box = {k: max(0.0, min(1.0, float(box.get(k, d)))) for k, d in {"x":0.70,"y":0.02,"w":0.28,"h":0.34}.items()}
                except Exception:
                    box = None
            base.update({
                "score": max(0, min(100, int(item.get("score") or base["score"]))),
                "reason": str(item.get("reason") or base["reason"])[:500],
                "crop_x": max(0.08, min(0.92, float(item.get("action_crop_x", 0.5) or 0.5))) if body.format == "short" else None,
                "creator_crop_x": max(0.04, min(0.96, float(item.get("creator_crop_x", 0.93) or 0.93))) if body.format == "short" else None,
                "creator_box": box if body.format == "short" else None,
                "focus_sequence": [x for x in (item.get("focus_sequence") or []) if isinstance(x, dict)][:16] if body.format == "short" else [],
                "openai_model": model,
            })
            ranked.append(base)
        ranked.sort(key=lambda h: h["score"], reverse=True)
        if ranked:
            return ranked[:body.quantity]
    except HTTPException:
        raise
    except Exception:
        pass
    finally:
        for clip in temp_clips:
            try:
                clip.unlink()
            except OSError:
                pass
    out = []
    for h in verify[:body.quantity]:
        h = dict(h)
        h.update({"crop_x": 0.5 if body.format == "short" else None, "creator_crop_x": 0.93 if body.format == "short" else None, "creator_box": None, "focus_sequence": [], "openai_model": model + " (texto)"})
        out.append(h)
    return out



def _openai_finalize_metadata(body: JobCreate, video_id: str, finalists: list[dict], subtitles: list[dict]) -> list[dict]:
    """Cria texto editorial somente DEPOIS de o corte final ter sido escolhido.

    A varredura longa continua barata (transcrição), o ranking usa poucos frames e esta
    etapa final olha cada vencedor isoladamente com mais amostras visuais + toda a fala
    disponível no intervalo. Assim título/descrição/justificativa descrevem o que de fato
    aconteceu no corte, e não uma hipótese criada durante a busca inicial.
    """
    if not finalists:
        return finalists
    model = os.getenv("OPENAI_FINAL_MODEL", os.getenv("OPENAI_VISION_MODEL", "gpt-5.6-luna"))
    result = []
    for idx, base0 in enumerate(finalists):
        base = dict(base0)
        a, b = float(base["start"]), float(base["end"])
        interval_subs = _subtitles_for_interval(subtitles, a, b)
        transcript = " ".join(str(x.get("text") or "") for x in interval_subs)
        transcript = re.sub(r"\s+", " ", transcript).strip()[:12000]
        content = [{"type":"input_text","text":(
            "Você é o editor de publicação do Corta Pra Mim. Este trecho JÁ FOI ESCOLHIDO como corte final. "
            "Agora analise somente este corte do começo ao fim usando a transcrição e os frames abaixo. "
            "O texto final precisa descrever o ACONTECIMENTO REAL visto no vídeo, e não apenas repetir falas. "
            "Em gameplay, interprete HUD, combate, eliminações, perigo, virada, morte/queda, reação da facecam e desfecho quando estiverem visíveis. "
            "Não invente nomes de armas, quantidade de kills, jogadores ou fatos que não estejam claros. "
            "Crie um título natural e específico em português do Brasil, sem clickbait falso e sem usar 'Novo Short'. "
            "A caption deve ser uma descrição curta do contexto real do corte. A reason deve explicar por que esse momento funciona sozinho. "
            "Retorne SOMENTE JSON válido: {\"title\":\"...\",\"caption\":\"...\",\"reason\":\"...\",\"score\":95}.\n"
            f"Trecho: {_clock(a)} → {_clock(b)}. Contexto do filtro anterior: {base.get('reason','')}.\n"
            f"TRANSCRIÇÃO DO CORTE: {transcript or '[sem fala útil]'}"
        )}]
        clip = None
        try:
            # O texto final não deve provocar um SEGUNDO download do YouTube. Por padrão
            # usa a transcrição/contexto já obtidos. Em ambiente controlado, a inspeção
            # visual pode ser ligada com OPENAI_FINAL_MEDIA_VERIFY=true.
            if os.getenv("OPENAI_FINAL_MEDIA_VERIFY", "false").strip().lower() in {"1","true","yes","on"}:
                clip = _download_youtube_section(video_id, a, b, 980000 + idx)
                for data_url in _extract_candidate_frames(clip, f"final-{video_id}-{idx}", count=6):
                    content.append({"type":"input_image","image_url":data_url,"detail":"low"})
            data = _openai_post({"model":model,"input":[{"role":"user","content":content}],"max_output_tokens":1800}, timeout=180)
            parsed = _extract_json(_openai_response_text(data))
            if isinstance(parsed, dict):
                title = re.sub(r"\s+", " ", str(parsed.get("title") or "")).strip()
                caption = re.sub(r"\s+", " ", str(parsed.get("caption") or "")).strip()
                reason = re.sub(r"\s+", " ", str(parsed.get("reason") or "")).strip()
                if title:
                    base["title"] = title[:100]
                if caption:
                    base["caption"] = caption[:1000]
                if reason:
                    base["reason"] = reason[:500]
                try:
                    base["score"] = max(0, min(100, int(parsed.get("score") or base.get("score") or 0)))
                except Exception:
                    pass
                base["openai_final_model"] = model
        except Exception as exc:
            # Texto final nunca deve derrubar um corte que já foi renderizável/selecionado.
            base["metadata_warning"] = f"Texto final manteve fallback: {str(exc)[:180]}"
        finally:
            if clip:
                try:
                    clip.unlink()
                except OSError:
                    pass
        result.append(base)
    return result


def _openai_highlights(body: JobCreate, request: Request | None = None):
    video_id, youtube_url = _resolve_job_video(body)
    subtitles = _youtube_auto_subtitles(video_id, request)
    if not subtitles:
        print(f"[ai] OpenAI: captions indisponíveis para {video_id}; tentando áudio + transcrição.")
        subtitles = _openai_transcribe_discovery(video_id)
    if not subtitles:
        raise HTTPException(502, detail={
            "code": "TRANSCRIPT_SOURCE_UNAVAILABLE",
            "message": "A OpenAI não conseguiu obter texto deste vídeo: a legenda oficial não pôde ser baixada e o servidor também não conseguiu obter o áudio para transcrição.",
        })
    candidates = _openai_text_candidates(body, subtitles)
    if not candidates:
        raise HTTPException(502, "A OpenAI leu a transcrição, mas não encontrou candidatos válidos dentro da duração escolhida.")
    finalists = _openai_visual_rank(body, video_id, candidates, subtitles)
    if finalists:
        finalists = _openai_finalize_metadata(body, video_id, finalists, subtitles)
    if not finalists:
        raise HTTPException(502, "A OpenAI encontrou candidatos, mas não conseguiu fechar os melhores cortes.")
    return youtube_url, finalists


def _gemini_api_key() -> str:
    # Aceita o nome usado pelo Corta Pra Mim e o alias comum do Google AI Studio.
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()


def _highlight_cache_path(request: Request, video_id: str) -> Path:
    digest = hashlib.sha256(f"{_owner_id(request)}:{video_id}".encode()).hexdigest()
    return SOURCE_DIR / f"analysis-{digest}.json"


def _save_highlight_cache(request: Request, video_id: str, body: JobCreate, url: str, highlights: list[dict]):
    path = _highlight_cache_path(request, video_id)
    path.write_text(json.dumps({"settings": body.model_dump(), "url": url, "highlights": highlights}, ensure_ascii=False))


def _load_highlight_cache(request: Request, video_id: str, body: JobCreate):
    path = _highlight_cache_path(request, video_id)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
        if data.get("settings") == body.model_dump() and data.get("highlights"):
            return data["url"], data["highlights"]
    except (ValueError, OSError, KeyError):
        return None
    return None


def _clear_highlight_cache(request: Request, video_id: str):
    _highlight_cache_path(request, video_id).unlink(missing_ok=True)


def _uploaded_ai_highlights(body: JobCreate, source: Path):
    if not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "Para analisar um arquivo enviado, configure OPENAI_API_KEY.")
    duration = _duration_seconds(source)
    transcript = []
    for start in range(0, math.ceil(duration), 240):
        segments = _openai_transcribe_interval(source, float(start), min(240., duration-start))
        transcript.extend({"start": float(start)+float(x["start"]), "end": float(start)+float(x["end"]), "text": x["text"]} for x in segments)
    if not transcript:
        raise HTTPException(502, "Não consegui transcrever o áudio do arquivo enviado. Confira o áudio e tente novamente.")
    candidates = _openai_text_candidates(body, transcript)
    if not candidates:
        raise HTTPException(422, "Não encontrei momentos com fala que atendam à duração selecionada. Tente um intervalo diferente.")
    result = []
    for h in candidates[:body.quantity]:
        h = dict(h)
        h.update({"subtitles": _subtitles_for_interval(transcript, h["start"], h["end"]),
                  "crop_x": 0.5 if body.format == "short" else None,
                  "creator_crop_x": None, "creator_box": None, "focus_sequence": [], "openai_model": "transcript"})
        result.append(h)
    return result


def _ai_highlights(body: JobCreate, request: Request | None = None):
    """Descoberta resiliente com OpenAI + Gemini.

    Preferência padrão: OpenAI quando há OPENAI_API_KEY e uma transcrição/caption
    utilizável; Gemini entra automaticamente se a OpenAI não puder iniciar ou ficar
    indisponível. Se Gemini for escolhido primeiro e falhar, OpenAI é tentada como
    contingência. AI_PROVIDER pode forçar apenas a ordem (openai/gemini), não elimina
    o segundo provedor quando ele estiver configurado.
    """
    has_openai = bool((os.getenv("OPENAI_API_KEY") or "").strip())
    has_gemini = bool(_gemini_api_key())
    if not has_openai and not has_gemini:
        raise HTTPException(503, detail={
            "code": "AI_PROVIDER_REQUIRED",
            "message": "Configure OPENAI_API_KEY e/ou GEMINI_API_KEY para ativar a análise do Corta Pra Mim."
        })

    preferred = (os.getenv("AI_PROVIDER") or ("openai" if has_openai else "gemini")).strip().lower()
    order = [preferred, "gemini" if preferred == "openai" else "openai"]
    errors = []
    for provider in order:
        if provider == "openai" and not has_openai:
            continue
        if provider == "gemini" and not has_gemini:
            continue
        try:
            if provider == "openai":
                print("[ai] Descoberta: tentando OpenAI.")
                return _openai_highlights(body, request)
            print("[ai] Descoberta: tentando Gemini.")
            return _gemini_highlights(body)
        except HTTPException as exc:
            errors.append({"provider": provider, "status": exc.status_code, "detail": exc.detail})
            print(f"[ai] {provider} indisponível/falhou; tentando contingência: {exc.detail}")
        except Exception as exc:
            errors.append({"provider": provider, "status": 500, "detail": str(exc)[:500]})
            print(f"[ai] {provider} falhou; tentando contingência: {exc}")

    raise HTTPException(502, detail={
        "code": "AI_PROVIDERS_FAILED",
        "message": "As duas rotas de IA foram tentadas, mas nenhuma conseguiu concluir agora. A OpenAI tentou legenda e transcrição de áudio; o Gemini também foi acionado como contingência. Você pode tentar novamente sem alterar o projeto.",
        "providers": errors,
    })

def _gemini_highlights(body: JobCreate):
    api_key = _gemini_api_key()
    if not api_key:
        raise HTTPException(503, "Configure GEMINI_API_KEY no Render para ativar a análise de áudio + imagem do Corta Pra Mim.")

    # O modelo principal pode ser trocado pelo .env. Se ele estiver sobrecarregado,
    # o Corta Pra Mim tenta novamente e depois troca automaticamente de modelo.
    primary_model = os.getenv("GEMINI_MODEL", "gemini-3.7-flash")
    fallback_env = os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash,gemini-3.1-flash-lite")
    models = []
    for candidate in [primary_model, *fallback_env.split(",")]:
        candidate = candidate.strip()
        if candidate and candidate not in models:
            models.append(candidate)

    _video_id, youtube_url = _resolve_job_video(body)
    keywords = ", ".join(body.keywords) if body.keywords else "nenhuma palavra-chave obrigatória"
    is_long_video = body.format == "horizontal"
    content_label = "vídeos horizontais 16:9" if is_long_video else "Shorts verticais 9:16"
    editorial_rule = (
        "Escolha blocos longos e coerentes, com começo, desenvolvimento e fechamento. "
        "Pode preservar contexto e transições úteis; evite juntar assuntos desconexos."
        if is_long_video else
        "Evite introduções vazias, silêncios, repetições e frases cortadas. Prefira gancho forte, "
        "contexto suficiente, conclusão clara, emoção, humor, surpresa ou informação útil."
    )
    prompt = f"""Você é um editor profissional de vídeos para o Corta Pra Mim. Analise a LIVE INTEIRA, áudio E imagem, antes de escolher exatamente {body.quantity} melhores trechos independentes para {content_label}.
Prioridade: {body.focus}. Palavras-chave: {keywords}.
Cada trecho deve ter entre {body.min_seconds} e {body.max_seconds} segundos. {editorial_rule}
REGRAS DE QUALIDADE: penalize fortemente abertura da live, tela de espera, cumprimentos, 'bora/bora que bora', pedidos de like, leitura de chat sem contexto, silêncio, menus e frases genéricas. Não escolha o começo só por ser o começo. Procure acontecimentos reais: jogada/kill, reação forte, humor, surpresa, discussão, informação marcante, mudança de situação ou momento visual importante. O trecho precisa funcionar sozinho e ter contexto + acontecimento + fechamento. Espalhe a busca pela duração total e não concentre todos os resultados na mesma região.
Para Short 9:16, examine também a composição visual. Informe action_crop_x (0 a 1) para a área principal do gameplay/ação. Quando houver facecam, retorne creator_box com x,y,w,h normalizados (0 a 1) delimitando o quadrado do youtuber. creator_crop_x pode ser mantido por compatibilidade. Se a facecam estiver na borda direita use valor alto (aprox. 0.85–0.98); se estiver na esquerda use valor baixo (0.02–0.15). Gere focus_sequence com intervalos RELATIVOS ao início do corte (segundos) para mudar o foco visual durante o Short: use gameplay quando houver ação importante e aproxime o youtuber quando a reação/fala dele for o destaque. Evite posições nas bordas vazias/pretas. O vídeo será RECORTADO para preencher 9:16, nunca encaixado com barras pretas.
Não tente transcrever legendas aqui: a legenda será obtida depois a partir da faixa de legenda/transcrição real do trecho.
Retorne SOMENTE JSON válido, sem markdown, no formato: {{"highlights":[{{"start":"HH:MM:SS","end":"HH:MM:SS","score":95,"title":"título curto","reason":"explique o acontecimento real que torna o trecho bom","caption":"resumo curto","action_crop_x":0.45,"creator_crop_x":0.78,"creator_box":{{"x":0.72,"y":0.02,"w":0.26,"h":0.34}},"focus_sequence":[{{"start":0,"end":7,"crop_x":0.45,"focus":"gameplay"}},{{"start":7,"end":11,"crop_x":0.78,"focus":"creator"}}]}}]}}. Ordene do melhor score para o menor e não sobreponha trechos."""
    payload = {
        "contents": [{"parts": [{"file_data": {"file_uri": youtube_url}}, {"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.25},
    }

    # 503/429/5xx costumam ser temporários. Fazemos 3 tentativas por modelo
    # com espera crescente e, se necessário, seguimos para o próximo modelo.
    last_status = 502
    last_message = "O Gemini não conseguiu analisar o vídeo."
    retry_delays = (2, 5, 10)
    response = None
    used_model = None

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt, delay in enumerate(retry_delays, start=1):
            try:
                r = requests.post(url, params={"key": api_key}, json=payload, timeout=240)
            except requests.RequestException as exc:
                last_status = 502
                last_message = f"Não consegui conectar ao Gemini ({model}): {exc}"
                if attempt < len(retry_delays):
                    time.sleep(delay)
                    continue
                break

            if r.ok:
                response = r
                used_model = model
                break

            last_status = r.status_code
            try:
                err = r.json().get("error", {})
                err_message = err.get("message") or r.text[:500]
            except Exception:
                err_message = r.text[:500]
            last_message = f"Gemini ({model}) não conseguiu analisar o vídeo: {err_message}"

            # Vídeos/lives muito longos podem ultrapassar o contexto do modelo quando o
            # YouTube é enviado com a amostragem padrão (1 fps). Sem alterar o fluxo que
            # já funciona para vídeos normais, fazemos uma segunda tentativa específica
            # apenas para o erro de limite de tokens, reduzindo a amostragem visual e a
            # resolução. O áudio continua disponível ao Gemini; só reduzimos a quantidade
            # de frames usados para entender a live inteira.
            token_limit_error = (
                r.status_code == 400 and
                ("input token count exceeds" in err_message.lower() or
                 "maximum number of tokens" in err_message.lower())
            )
            if token_limit_error:
                for low_fps in (0.10, 0.05):
                    compact_payload = {
                        "contents": [{"parts": [
                            {
                                "fileData": {"fileUri": youtube_url},
                                "videoMetadata": {"fps": low_fps},
                                "mediaResolution": {"level": "MEDIA_RESOLUTION_LOW"},
                                "mediaProcessing": "STATIC",
                            },
                            {"text": prompt},
                        ]}],
                        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.25},
                    }
                    try:
                        compact = requests.post(url, params={"key": api_key}, json=compact_payload, timeout=300)
                    except requests.RequestException as exc:
                        last_message = f"Não consegui conectar ao Gemini ({model}) no modo de vídeo longo: {exc}"
                        continue
                    if compact.ok:
                        response = compact
                        used_model = model
                        break
                    try:
                        compact_err = compact.json().get("error", {})
                        compact_message = compact_err.get("message") or compact.text[:500]
                    except Exception:
                        compact_message = compact.text[:500]
                    last_status = compact.status_code
                    last_message = f"Gemini ({model}) não conseguiu analisar o vídeo longo: {compact_message}"
                    # Se 0.10 fps ainda ultrapassar o contexto, 0.05 fps é tentado.
                    if not (compact.status_code == 400 and
                            ("input token count exceeds" in compact_message.lower() or
                             "maximum number of tokens" in compact_message.lower())):
                        break
                if response is not None:
                    break

            retryable = r.status_code in {429, 500, 502, 503, 504}
            if retryable and attempt < len(retry_delays):
                time.sleep(delay)
                continue
            break

        if response is not None:
            break

    # Para lives longas ou quando o processamento estático do YouTube estoura o contexto/
    # retorna erro interno, tenta o modo AGENTIC da API Interactions. Ele navega pela
    # timeline sob demanda em vez de colocar a live inteira no contexto. Não altera a
    # captura/range-proxy: esta etapa serve somente para escolher timestamps.
    agentic_json = None
    if response is None:
        low = (last_message or "").lower()
        should_agentic = (
            "token" in low or "maximum number" in low or "internal error" in low
            or last_status in {500, 502, 503, 504}
        )
        if should_agentic:
            interaction_url = "https://generativelanguage.googleapis.com/v1beta/interactions"
            for agentic_model in [m for m in models if m in {"gemini-3.7-flash", "gemini-3.5-flash-lite"}]:
                agentic_payload = {
                    "model": agentic_model,
                    "input": [
                        {"type": "video", "uri": youtube_url, "processing": "agentic"},
                        {"type": "text", "text": prompt},
                    ],
                }
                try:
                    ar = requests.post(interaction_url, params={"key": api_key}, json=agentic_payload, timeout=600)
                except requests.RequestException as exc:
                    last_message = f"Não consegui conectar ao Gemini ({agentic_model}) no modo de vídeo longo: {exc}"
                    continue
                if not ar.ok:
                    try:
                        ae = ar.json().get("error", {})
                        am = ae.get("message") or ar.text[:500]
                    except Exception:
                        am = ar.text[:500]
                    last_status = ar.status_code
                    last_message = f"Gemini ({agentic_model}) não conseguiu analisar a live no modo de vídeo longo: {am}"
                    continue
                data = ar.json()
                # A resposta da Interactions pode expor o texto em output_text ou dentro
                # da estrutura de outputs. Procura somente campos textuais para manter
                # compatibilidade entre revisões beta da API.
                texts = []
                def _collect_text(x):
                    if isinstance(x, dict):
                        for k, v in x.items():
                            if k in {"text", "output_text"} and isinstance(v, str): texts.append(v)
                            else: _collect_text(v)
                    elif isinstance(x, list):
                        for v in x: _collect_text(v)
                _collect_text(data)
                for txt in reversed(texts):
                    try:
                        candidate = _extract_json(txt)
                        if isinstance(candidate, dict) and candidate.get("highlights"):
                            agentic_json = candidate
                            used_model = agentic_model + " (agentic)"
                            break
                    except Exception:
                        pass
                if agentic_json is not None:
                    break

    if response is None and agentic_json is None:
        status = last_status if 400 <= last_status < 500 and last_status != 429 else 502
        raise HTTPException(status, f"{last_message} Tentamos automaticamente: {', '.join(models)} e modo de vídeo longo.")

    try:
        parsed = agentic_json if agentic_json is not None else _extract_json(response.json()["candidates"][0]["content"]["parts"][0]["text"])
        highlights = parsed.get("highlights", [])
    except (KeyError, IndexError, TypeError):
        raise HTTPException(502, "O Gemini não devolveu os melhores momentos esperados.")

    clean = []
    for h in highlights[:body.quantity]:
        start, end = _seconds(h.get("start")), _seconds(h.get("end"))
        if end <= start:
            continue
        duration = end - start
        if duration < body.min_seconds or duration > body.max_seconds + 2:
            continue
        subtitles = []
        subtitle_limit = 600 if body.format == "horizontal" else 120
        for sub in (h.get("subtitles") or [])[:subtitle_limit]:
            if not isinstance(sub, dict):
                continue
            sub_start, sub_end = _seconds(sub.get("start")), _seconds(sub.get("end"))
            sub_text = str(sub.get("text") or "").strip()[:180]
            if sub_text and sub_end > sub_start:
                subtitles.append({"start": sub_start, "end": sub_end, "text": sub_text})
        clean.append({
            "start": start,
            "end": end,
            "score": max(0, min(100, int(h.get("score") or 0))),
            "title": str(h.get("title") or "Melhor momento")[:100],
            "reason": str(h.get("reason") or "")[:500],
            "caption": str(h.get("caption") or "")[:1000],
            "subtitles": subtitles,
            "crop_x": max(0.12, min(0.88, float(h.get("action_crop_x", h.get("crop_x", 0.5)) or 0.5))) if body.format == "short" else None,
            "creator_crop_x": max(0.04, min(0.96, float(h.get("creator_crop_x", 0.93) or 0.93))) if body.format == "short" else None,
            "creator_box": ({k: max(0.0, min(1.0, float((h.get("creator_box") or {}).get(k, d)))) for k,d in {"x":0.70,"y":0.02,"w":0.28,"h":0.34}.items()} if body.format == "short" else None),
            "focus_sequence": [x for x in (h.get("focus_sequence") or []) if isinstance(x, dict)][:24] if body.format == "short" else [],
            "gemini_model": used_model,
        })

    if not clean:
        raise HTTPException(502, "A IA analisou o vídeo, mas não retornou cortes válidos dentro da duração escolhida.")
    return youtube_url, clean


def _gemini_window_suggestions(video_id: str, start: float, end: float, quantity: int = 3) -> list[dict]:
    api_key=os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise HTTPException(503,"Configure GEMINI_API_KEY.")
    models=[x.strip() for x in (os.getenv("GEMINI_MODELS") or "gemini-3.7-flash,gemini-3.5-flash,gemini-3.1-flash-lite").split(",") if x.strip()]
    youtube_url=f"https://www.youtube.com/watch?v={video_id}"
    prompt=f"""Analise SOMENTE a janela entre {_clock(start)} e {_clock(end)} deste vídeo. Encontre até {quantity} momentos independentes que realmente valham um Short. Evite silêncio, loading, fala genérica e trechos sem clímax. Cada sugestão deve ter começo e fim dentro da janela e durar entre 8 e 30 segundos. Para cada sugestão, identifique a área principal do gameplay (action_crop_x, 0 a 1), a caixa da facecam do criador se existir (creator_box com x,y,w,h normalizados) e focus_sequence relativo ao início do corte, marcando gameplay ou creator. Retorne JSON puro: {{\"highlights\":[{{\"start\":\"HH:MM:SS\",\"end\":\"HH:MM:SS\",\"score\":95,\"title\":\"título curto\",\"reason\":\"por que vale o corte\",\"action_crop_x\":0.45,\"creator_box\":{{\"x\":0.72,\"y\":0.02,\"w\":0.26,\"h\":0.34}},\"focus_sequence\":[{{\"start\":0,\"end\":6,\"focus\":\"gameplay\"}},{{\"start\":6,\"end\":10,\"focus\":\"creator\"}}]}}]}}"""
    payload={"contents":[{"parts":[{"file_data":{"file_uri":youtube_url}},{"text":prompt}]}],"generationConfig":{"responseMimeType":"application/json","temperature":0.2}}
    last=""
    retry_delays=(2,5,10)
    for model in models:
        for attempt,delay in enumerate(retry_delays, start=1):
            try:
                r=requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",params={"key":api_key},json=payload,timeout=180)
            except requests.RequestException as exc:
                last=str(exc)
                if attempt < len(retry_delays):
                    time.sleep(delay); continue
                break
            if not r.ok:
                last=r.text[:300]
                if r.status_code in {429,500,502,503,504} and attempt < len(retry_delays):
                    time.sleep(delay); continue
                break
            try:
                parsed=_extract_json(r.json()["candidates"][0]["content"]["parts"][0]["text"])
                out=[]
                for h in parsed.get("highlights",[])[:quantity]:
                    a=_seconds(h.get("start")); b=_seconds(h.get("end"))
                    if a < start-1 or b > end+1 or b <= a: continue
                    # A sugestão nunca pode extrapolar a janela local nem virar um Short longo.
                    b=min(b,end,a+30.0)
                    if b-a < 6: continue
                    box=h.get("creator_box") if isinstance(h.get("creator_box"),dict) else None
                    if box:
                        box={k:max(0.0,min(1.0,float(box.get(k,d)))) for k,d in {"x":0.70,"y":0.02,"w":0.28,"h":0.34}.items()}
                    focus=[]
                    for x in (h.get("focus_sequence") or []):
                        if not isinstance(x,dict): continue
                        try:
                            fa=max(0.0,float(x.get("start",0))); fb=min(b-a,float(x.get("end",b-a)))
                        except (TypeError,ValueError): continue
                        if fb > fa:
                            focus.append({**x,"start":fa,"end":fb})
                    out.append({"start":a,"end":b,"score":max(0,min(100,int(h.get("score") or 0))),"title":str(h.get("title") or "Sugestão")[:90],"reason":str(h.get("reason") or "")[:300],"crop_x":max(0.08,min(0.92,float(h.get("action_crop_x",0.5) or 0.5))),"creator_box":box,"focus_sequence":focus[:16]})
                if out: return out
                last="A IA não encontrou momentos válidos dentro desta janela."
                break
            except Exception as exc:
                last=str(exc)
                break
    raise HTTPException(502,f"A IA não conseguiu sugerir momentos nessa prévia. {last[:180]}")

@app.post("/api/editor/preview/suggestions")
def guided_preview_suggestions(body: GuidedSuggestionCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401,"Faça login.")
    if body.end_seconds <= body.start_seconds:
        raise HTTPException(422,"Janela inválida.")
    return {"suggestions":_gemini_window_suggestions(body.video_id,body.start_seconds,body.end_seconds,body.quantity)}

@app.patch("/api/jobs/{job_id}/edit")
def edit_job(job_id: int, body: JobEditCreate, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401,"Faça login.")
    job=_owned_job(request,job_id)
    if not job: raise HTTPException(404,"Corte não encontrado.")
    if job.get("type") != "Short": raise HTTPException(422,"Editor disponível para Shorts.")
    lines=[re.sub(r"\\s+"," ",str(x)).strip()[:160] for x in body.subtitle_lines if str(x).strip()]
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
    uploaded = _uploaded_source(video_id) if job.get("source_mode") == "upload" else None
    cleanup_section = uploaded is None
    section = uploaded or _download_youtube_section(video_id,start,end,job_id+700000)
    try:
        # Upload usa timestamps absolutos; trecho baixado do YouTube começa em 0.
        if uploaded is not None:
            render_start = start
            render_subs = subs
        else:
            render_start = 0.0
            render_subs = _relative_subtitles(subs,start)
        focus=[] if job.get("layout_mode")=="gameplay" else job.get("focus_sequence",[])
        _make_clip(section,job_id,render_start,duration,crop_x=job.get("crop_x",0.5),output_format="short",crop_zoom=job.get("crop_zoom",1.0),subtitles=render_subs,focus_sequence=focus,creator_crop_x=job.get("creator_crop_x"),creator_box=job.get("creator_box"),layout_mode=job.get("layout_mode","auto"),caption_preset=job.get("caption_preset","clean"),safe_zone=job.get("safe_zone","all"))
    finally:
        if cleanup_section:
            try: section.unlink()
            except OSError: pass
    job["preview_url"]=f"/media/clips/clip-{job_id}.mp4?v={int(time.time())}"
    return job

@app.get("/api/jobs")
def list_jobs(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    owner = _owner_id(request)
    return [j for j in JOBS if j.get("owner_id") == owner]


@app.get("/api/jobs/{job_id}/download")
def download_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    job = _owned_job(request, job_id)
    if not job:
        raise HTTPException(404, "Corte não encontrado.")
    clip_path = CLIP_DIR / f"clip-{job_id}.mp4"
    if not clip_path.exists():
        raise HTTPException(404, "Arquivo do corte não está disponível.")
    safe_title = re.sub(r"[^A-Za-z0-9_-]+", "-", str(job.get("title") or "corte")).strip("-")[:60] or "corte"
    return FileResponse(path=str(clip_path), media_type="video/mp4", filename=f"corta-pra-mim-{safe_title}.mp4")




@app.post("/api/jobs")
def create_job(body: JobCreate, request: Request):
    if not request.session.get("user"): raise HTTPException(401, "Faça login.")
    _assert_can_process(request)
    if body.min_seconds > body.max_seconds: raise HTTPException(422, "Duração mínima não pode ser maior que a máxima.")
    if body.format not in {"short", "horizontal"}: raise HTTPException(422, "Formato automático inválido.")
    if body.video_id.startswith("local_"):
        if not _local_video_id(request, body.video_id) or not _uploaded_source(body.video_id):
            raise HTTPException(403, "Arquivo enviado não pertence a esta conta ou não está disponível.")
        video_id, youtube_url = body.video_id, None
        source_mode = "upload"
    else:
        video_id, youtube_url = _resolve_job_video(body)
        source_mode = request.session.get(f"source_mode:{video_id}", "youtube")
    if source_mode == "upload":
        uploaded_for_ai = _uploaded_source(video_id)
        if not uploaded_for_ai:
            raise HTTPException(409, "O arquivo enviado não está mais disponível.")
        if video_id.startswith("local_"):
            highlights = _uploaded_ai_highlights(body, uploaded_for_ai)
        else:
            cached = _load_highlight_cache(request, video_id, body)
            if cached:
                youtube_url, highlights = cached
            else:
                youtube_url, highlights = _ai_highlights(body, request)
    else:
        youtube_url, highlights = _ai_highlights(body, request)
        _save_highlight_cache(request, video_id, body, youtube_url, highlights)
    new_jobs=[]; base_id=int(datetime.now(timezone.utc).timestamp()*1000)

    # Busca a faixa real de legendas/auto-legendas do YouTube uma única vez.
    # Isso não baixa a live; é apenas o arquivo VTT de texto. Tokens antigos podem
    # não ter youtube.force-ssl; nesse caso o corte continua e transcrevemos somente
    # os trechos finais, enquanto o frontend pede uma reconexão do YouTube.
    caption_warning = None
    youtube_subtitles = []
    if source_mode != "upload":
        try:
            youtube_subtitles = _youtube_auto_subtitles(video_id, request)
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            if exc.status_code == 409 and detail.get("code") == "YOUTUBE_RECONNECT_REQUIRED":
                caption_warning = detail.get("message")
                print(f"[captions] Continuando sem faixa oficial: {caption_warning}")
            else:
                raise

    # Upload manual continua funcionando como fallback. Para YouTube direto, a v10.4
    # NÃO baixa mais o vídeo/live inteiro: baixa somente cada janela escolhida pela IA.
    uploaded = None
    if source_mode == "upload":
        uploaded = _uploaded_source(video_id)
        if not uploaded:
            raise HTTPException(409, "O arquivo enviado não está mais disponível.")
        total = _duration_seconds(uploaded)

    try:
        for i,h in enumerate(highlights):
            original_start=max(0.0,float(h["start"])); original_end=max(original_start+1.0,float(h["end"])); job_id=base_id+i

            if uploaded is not None:
                start=max(0.0,min(original_start,max(0.0,total-1)))
                end=max(start+1,min(original_end,total))
                subtitles=_subtitles_for_interval(youtube_subtitles, start, end) if youtube_subtitles else h.get("subtitles", [])
                if not subtitles:
                    relative_transcript = _openai_transcribe_interval(uploaded, start, end-start)
                    subtitles = [
                        {"start": start + float(x["start"]), "end": start + float(x["end"]), "text": x["text"]}
                        for x in relative_transcript
                    ]
                h["subtitles"] = subtitles
                _make_clip(uploaded,job_id,start,end-start,crop_x=h.get("crop_x") if body.format == "short" else None,output_format=body.format,subtitles=subtitles,focus_sequence=h.get("focus_sequence"),creator_crop_x=h.get("creator_crop_x"),creator_box=h.get("creator_box"),layout_mode="auto")
            else:
                # Baixa somente o trecho necessário, limitado a 720p.
                try:
                    section_source = _download_youtube_section(video_id, original_start, original_end, job_id)
                except HTTPException as capture_error:
                    print(f"[capture] Trecho indisponível para {video_id}: {str(capture_error.detail)[:350]}")
                    raise HTTPException(409, detail={"code": "SOURCE_UPLOAD_REQUIRED", "message": "O YouTube bloqueou ou não disponibilizou a captura deste trecho. Envie o vídeo original para continuar sem repetir a análise da IA."}) from capture_error
                duration = max(1.0, original_end-original_start)
                absolute_subtitles = _subtitles_for_interval(youtube_subtitles, original_start, original_end) if youtube_subtitles else h.get("subtitles", [])
                if absolute_subtitles:
                    subtitles = _relative_subtitles(absolute_subtitles, original_start)
                else:
                    subtitles = _openai_transcribe_interval(section_source, 0.0, duration)
                    absolute_subtitles = [
                        {"start": original_start + float(x["start"]), "end": original_start + float(x["end"]), "text": x["text"]}
                        for x in subtitles
                    ]
                h["subtitles"] = absolute_subtitles
                _make_clip(section_source,job_id,0.0,duration,crop_x=h.get("crop_x") if body.format == "short" else None,output_format=body.format,subtitles=subtitles,focus_sequence=h.get("focus_sequence"),creator_crop_x=h.get("creator_crop_x"),creator_box=h.get("creator_box"),layout_mode="auto")
                start, end = original_start, original_end
                # O arquivo intermediário não é mais necessário depois do Short pronto.
                try:
                    section_source.unlink()
                except OSError:
                    pass

            elapsed = max(0, round(end-start))
            duration_label = f"{elapsed//60}min {elapsed%60:02d}s" if elapsed >= 60 else f"{elapsed}s"
            job={"id":job_id,"owner_id":_owner_id(request),"source":video_id,"source_url":youtube_url,"type":"Video" if body.format=="horizontal" else "Short","title":h["title"],"duration":duration_label,"start_seconds":round(start,1),"end_seconds":round(end,1),"score":h["score"],"ai_reason":h["reason"],"caption":h["caption"],"crop_x":h.get("crop_x",0.5) if body.format=="short" else None,"creator_crop_x":h.get("creator_crop_x") if body.format=="short" else None,"creator_box":h.get("creator_box") if body.format=="short" else None,"layout_mode":"auto","focus_sequence":h.get("focus_sequence",[]) if body.format=="short" else [],"subtitles":h.get("subtitles",[]),"subtitles_burned":bool(h.get("subtitles")),"status":"Pronto para aprovação","preview_url":f"/media/clips/clip-{job_id}.mp4","settings":body.model_dump(),"format":body.format,"source_mode":"ai_youtube_section" if uploaded is None else "upload","publication":None,"caption_warning":caption_warning}
            JOBS.insert(0,job); new_jobs.append(job)
    except HTTPException as exc:
        if exc.status_code == 409:
            raise HTTPException(409, detail={"code":"SOURCE_UPLOAD_REQUIRED","message":"A IA já encontrou os melhores momentos pelo link, mas este servidor não conseguiu obter os trechos do YouTube para renderizar os vídeos.","ai_analyzed":True,"youtube_url":youtube_url,"highlights":highlights})
        raise

    _consume_trial(request, video_id)
    if not video_id.startswith("local_"):
        _clear_highlight_cache(request, video_id)
    used_ai = "gemini" if any(h.get("gemini_model") for h in highlights) else ("openai" if os.getenv("OPENAI_API_KEY") else "gemini")
    return {
        "created": new_jobs,
        "ai": used_ai,
        "youtube_url": youtube_url,
        "optimized_sections": uploaded is None,
        "caption_warning": caption_warning,
    }


@app.post("/api/jobs/{job_id}/approve")
def approve_job(job_id: int, request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    for job in JOBS:
        if job["id"] == job_id and job.get("owner_id") == _owner_id(request):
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
        if job["id"] == job_id and job.get("owner_id") == _owner_id(request):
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
        if job["id"] == job_id and job.get("owner_id") == _owner_id(request):
            job["status"] = "Descartado"
            return job
    raise HTTPException(404, "Conteúdo não encontrado")


@app.get("/api/publications")
def list_publications(request: Request):
    if not request.session.get("user"):
        raise HTTPException(401, "Faça login.")
    ready = []
    history = []
    owner = _owner_id(request)
    for job in JOBS:
        if job.get("owner_id") != owner:
            continue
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


@app.post("/api/publications/{job_id}/multi-publish")
def multi_publish_job(job_id: int, body: MultiPublicationCreate, request: Request):
    if not request.session.get("user"): raise HTTPException(401,"Faça login.")
    job=_owned_job(request,job_id)
    if not job: raise HTTPException(404,"Conteúdo não encontrado.")
    if job.get("status") != "Aprovado para publicação": raise HTTPException(409,"O corte precisa estar aprovado antes de publicar.")
    platforms=list(dict.fromkeys([p.lower() for p in body.platforms if p.lower() in {"youtube","instagram","tiktok"}]))
    if not platforms: raise HTTPException(422,"Selecione ao menos uma plataforma.")
    if body.publish_at and any(p != "youtube" for p in platforms): raise HTTPException(422,"Nesta beta, o agendamento automático está disponível apenas para YouTube. Instagram e TikTok publicam imediatamente.")
    results={}; clip_path=_job_clip_path(job); caption=(body.description.strip() or body.title.strip())
    if "youtube" in platforms:
        if not request.session.get("youtube_access_token"): results["youtube"]={"ok":False,"error":"YouTube não conectado"}
        else:
            try:
                status={"privacyStatus":"private" if body.publish_at else body.privacy_status,"selfDeclaredMadeForKids":bool(body.made_for_kids)}
                if body.publish_at:
                    dt=datetime.fromisoformat(body.publish_at.replace("Z","+00:00")); status["publishAt"]=dt.astimezone(timezone.utc).isoformat().replace("+00:00","Z")
                y=_youtube_upload(request,clip_path,{"snippet":{"title":body.title.strip(),"description":body.description.strip(),"categoryId":"22"},"status":status})
                results["youtube"]={"ok":True,"id":y.get("id"),"url":f"https://www.youtube.com/watch?v={y.get('id')}" if y.get("id") else None}
            except HTTPException as e: results["youtube"]={"ok":False,"error":str(e.detail)}
    if "instagram" in platforms:
        try: results["instagram"]={"ok":True,**_instagram_publish(request,job,caption)}
        except HTTPException as e: results["instagram"]={"ok":False,"error":str(e.detail)}
    if "tiktok" in platforms:
        try: results["tiktok"]={"ok":True,**_tiktok_publish(request,clip_path,caption,body.tiktok_privacy)}
        except HTTPException as e: results["tiktok"]={"ok":False,"error":str(e.detail)}
    job["publications"]=results
    successful=[k for k,v in results.items() if v.get("ok")]
    if successful:
        job["status"]="Agendado" if body.publish_at else "Publicado"
        job["publication"]={"platforms":results,"title":body.title.strip(),"description":body.description.strip(),"publish_at":body.publish_at,"uploaded_at":datetime.now(timezone.utc).isoformat()}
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
        con.execute("INSERT OR IGNORE INTO payment_events(id,provider,provider_event_id,event_type,status,received_at,raw_json) VALUES(?,?,?,?,?,?,?)",(str(uuid.uuid4()),"mercado_pago",event_id,str(payload.get("type") or payload.get("action") or "unknown"),"received",_now_iso(),json.dumps(payload)[:20000]))
    return {"ok":True}

@app.get("/media/{media_path:path}")
def protected_media(media_path: str, request: Request):
    if not request.session.get("user"): raise HTTPException(401,"Faça login.")
    target=(MEDIA_DIR/media_path).resolve()
    if MEDIA_DIR.resolve() not in target.parents or not target.exists(): raise HTTPException(404,"Arquivo não encontrado.")
    # Clips finais e uploads locais são isolados por usuário.
    m=re.fullmatch(r"clips/clip-(\d+)\.mp4",media_path)
    if m and not _owned_job(request,int(m.group(1))): raise HTTPException(404,"Arquivo não encontrado.")
    source_match=re.fullmatch(r"sources/(local_[a-f0-9]{32})\.upload\.[a-z0-9]+",media_path)
    if source_match and not _local_video_id(request,source_match.group(1)): raise HTTPException(404,"Arquivo não encontrado.")
    return FileResponse(str(target))

if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")

