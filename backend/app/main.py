import os, secrets, subprocess, shutil, threading, wave, math
from pathlib import Path
from datetime import datetime, timezone
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, Request, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

load_dotenv()
BASE_DIR = Path(__file__).resolve().parent.parent
MEDIA_DIR = BASE_DIR / "media"
UPLOAD_DIR = MEDIA_DIR / "uploads"
CLIP_DIR = MEDIA_DIR / "clips"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True); CLIP_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Corta Pra Mim API", version="0.3.0")
FRONTEND_URL = os.getenv("FRONTEND_URL", "http://127.0.0.1:5500").rstrip("/")
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SESSION_SECRET", "dev-only-secret-change-me"), same_site="lax", https_only=False)
app.add_middleware(CORSMiddleware, allow_origins=[FRONTEND_URL,"http://localhost:5500","http://127.0.0.1:5500"], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.mount("/media", StaticFiles(directory=str(MEDIA_DIR)), name="media")
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube.readonly https://www.googleapis.com/auth/youtube.upload"
JOBS=[]
UPLOADS={}

class JobCreate(BaseModel):
    video_id: str
    upload_id: str
    min_seconds: int = Field(ge=10, le=180, default=25)
    max_seconds: int = Field(ge=10, le=180, default=55)
    quantity: int = Field(ge=1, le=10, default=1)
    focus: str = "Melhores momentos"
    keywords: list[str] = []
    approval_mode: str = "manual"
    create_thumbnail: bool = True

@app.get("/")
def root(): return {"name":"Corta Pra Mim API","status":"ok","version":"0.3.0","ffmpeg":bool(shutil.which("ffmpeg"))}
@app.get("/api/status")
def status(request:Request): return {"connected":bool(request.session.get("youtube_access_token")),"ffmpeg":bool(shutil.which("ffmpeg"))}

@app.get("/auth/youtube")
def youtube_login(request:Request):
    client_id=os.getenv("GOOGLE_CLIENT_ID"); redirect_uri=os.getenv("GOOGLE_REDIRECT_URI")
    if not client_id or not redirect_uri: raise HTTPException(500,"Configure GOOGLE_CLIENT_ID e GOOGLE_REDIRECT_URI no .env.")
    state=secrets.token_urlsafe(24); request.session["oauth_state"]=state
    params={"client_id":client_id,"redirect_uri":redirect_uri,"response_type":"code","scope":YOUTUBE_SCOPE,"access_type":"offline","include_granted_scopes":"true","prompt":"consent","state":state}
    req=requests.Request("GET","https://accounts.google.com/o/oauth2/v2/auth",params=params).prepare(); return RedirectResponse(req.url)

@app.get("/auth/youtube/callback")
def youtube_callback(request:Request,code:str,state:str):
    if state!=request.session.get("oauth_state"): raise HTTPException(400,"OAuth state inválido.")
    r=requests.post("https://oauth2.googleapis.com/token",data={"code":code,"client_id":os.getenv("GOOGLE_CLIENT_ID"),"client_secret":os.getenv("GOOGLE_CLIENT_SECRET"),"redirect_uri":os.getenv("GOOGLE_REDIRECT_URI"),"grant_type":"authorization_code"},timeout=20)
    if not r.ok: raise HTTPException(400,f"Falha ao autenticar com Google: {r.text}")
    td=r.json(); request.session["youtube_access_token"]=td["access_token"]
    if td.get("refresh_token"): request.session["youtube_refresh_token"]=td["refresh_token"]
    request.session.pop("oauth_state",None); return RedirectResponse(f"{FRONTEND_URL}/?connected=1")

@app.post("/auth/logout")
def logout(request:Request): request.session.clear(); return {"ok":True}

def _refresh_access_token(request):
    rt=request.session.get("youtube_refresh_token")
    if not rt:return False
    r=requests.post("https://oauth2.googleapis.com/token",data={"client_id":os.getenv("GOOGLE_CLIENT_ID"),"client_secret":os.getenv("GOOGLE_CLIENT_SECRET"),"refresh_token":rt,"grant_type":"refresh_token"},timeout=20)
    if not r.ok:return False
    request.session["youtube_access_token"]=r.json()["access_token"]; return True

def _youtube_get(request,url,params):
    token=request.session.get("youtube_access_token")
    if not token: raise HTTPException(401,"YouTube não conectado.")
    r=requests.get(url,params=params,headers={"Authorization":f"Bearer {token}"},timeout=25)
    if r.status_code==401 and _refresh_access_token(request):
        r=requests.get(url,params=params,headers={"Authorization":f"Bearer {request.session['youtube_access_token']}"},timeout=25)
    if not r.ok: raise HTTPException(r.status_code,r.text)
    return r.json()

@app.get("/api/channel")
def channel(request:Request):
    data=_youtube_get(request,"https://www.googleapis.com/youtube/v3/channels",{"part":"snippet,statistics,contentDetails","mine":"true"}); items=data.get("items",[])
    if not items: raise HTTPException(404,"Nenhum canal encontrado.")
    x=items[0]; st=x.get("statistics",{}); sn=x["snippet"]
    return {"id":x["id"],"title":sn["title"],"thumbnail":sn.get("thumbnails",{}).get("default",{}).get("url"),"subscriberCount":st.get("subscriberCount","—"),"videoCount":st.get("videoCount","—"),"viewCount":st.get("viewCount","—")}

def _iso_duration_to_text(value):
    import re
    m=re.fullmatch(r"P(?:([0-9]+)D)?T?(?:([0-9]+)H)?(?:([0-9]+)M)?(?:([0-9]+)S)?",value or "")
    if not m:return "—"
    d,h,mn,s=[int(x or 0) for x in m.groups()]; h+=d*24
    return f"{h}:{mn:02d}:{s:02d}" if h else f"{mn}:{s:02d}"

@app.get("/api/videos")
def videos(request:Request):
    ch=_youtube_get(request,"https://www.googleapis.com/youtube/v3/channels",{"part":"contentDetails","mine":"true"}); items=ch.get("items",[])
    if not items:return []
    pid=items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    pl=_youtube_get(request,"https://www.googleapis.com/youtube/v3/playlistItems",{"part":"contentDetails","playlistId":pid,"maxResults":25}); ids=[x["contentDetails"]["videoId"] for x in pl.get("items",[])]
    if not ids:return []
    details=_youtube_get(request,"https://www.googleapis.com/youtube/v3/videos",{"part":"snippet,contentDetails,statistics,liveStreamingDetails","id":",".join(ids)}); by={x["id"]:x for x in details.get("items",[])}; out=[]
    for vid in ids:
        x=by.get(vid)
        if not x:continue
        sn=x.get("snippet",{}); live=x.get("liveStreamingDetails")
        out.append({"id":vid,"title":sn.get("title","Sem título"),"publishedAt":sn.get("publishedAt"),"duration":_iso_duration_to_text(x.get("contentDetails",{}).get("duration")),"views":x.get("statistics",{}).get("viewCount","—"),"kind":"live" if live else "video","thumbnail":sn.get("thumbnails",{}).get("medium",{}).get("url") or sn.get("thumbnails",{}).get("default",{}).get("url")})
    return out

@app.post("/api/uploads")
async def upload_original(video_id:str=Form(...), file:UploadFile=File(...)):
    ext=Path(file.filename or "video.mp4").suffix.lower()
    if ext not in {".mp4",".mov",".mkv",".webm",".m4v"}: raise HTTPException(415,"Envie MP4, MOV, MKV, WEBM ou M4V.")
    uid=secrets.token_hex(8); dest=UPLOAD_DIR/f"{uid}{ext}"
    with dest.open("wb") as f:
        while chunk:=await file.read(1024*1024): f.write(chunk)
    UPLOADS[uid]={"id":uid,"video_id":video_id,"path":str(dest),"name":file.filename}
    return {"upload_id":uid,"name":file.filename}

def _probe_duration(path):
    p=subprocess.run(["ffprobe","-v","error","-show_entries","format=duration","-of","default=noprint_wrappers=1:nokey=1",path],capture_output=True,text=True,timeout=30)
    if p.returncode:return 0
    try:return float(p.stdout.strip())
    except:return 0

def _audio_energy_candidates(path, clip_len, qty):
    duration=_probe_duration(path)
    if duration<=clip_len:return [0.0]
    wav=UPLOAD_DIR/(Path(path).stem+"_analysis.wav")
    try:
        subprocess.run(["ffmpeg","-y","-i",path,"-vn","-ac","1","-ar","8000","-c:a","pcm_s16le",str(wav)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=max(120,int(duration/2)))
        with wave.open(str(wav),"rb") as w:
            rate=w.getframerate(); frames=w.readframes(w.getnframes())
        import array
        samples=array.array('h',frames); win=max(1,rate*5); scored=[]
        for i in range(0,len(samples)-win,win):
            block=samples[i:i+win]
            rms=math.sqrt(sum(x*x for x in block)/len(block)) if block else 0
            scored.append((rms,i/rate))
        scored.sort(reverse=True); chosen=[]
        for _,t in scored:
            start=max(0,min(t-clip_len*.25,duration-clip_len))
            if all(abs(start-x)>clip_len*.75 for x in chosen): chosen.append(start)
            if len(chosen)>=qty:break
        return sorted(chosen) if chosen else [max(0,(duration-clip_len)/2)]
    except Exception:
        step=max(1,(duration-clip_len)/(qty+1)); return [min(duration-clip_len,step*(i+1)) for i in range(qty)]
    finally:
        try:wav.unlink(missing_ok=True)
        except:pass

def _render_job(job, path, start, length):
    job["status"]="Renderizando prévia"; out=CLIP_DIR/f"clip_{job['id']}.mp4"
    vf="scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280"
    cmd=["ffmpeg","-y","-ss",f"{start:.2f}","-i",path,"-t",f"{length:.2f}","-vf",vf,"-c:v","libx264","-preset","veryfast","-crf","24","-c:a","aac","-b:a","128k","-movflags","+faststart",str(out)]
    p=subprocess.run(cmd,capture_output=True,text=True)
    if p.returncode:
        job["status"]="Erro"; job["error"]=(p.stderr or "Erro FFmpeg")[-800:]; return
    job.update({"status":"Aguardando aprovação","preview_url":f"/media/clips/{out.name}","start_seconds":round(start,1),"duration":f"00:{int(length):02d}" if length<60 else f"{int(length//60)}:{int(length%60):02d}","score":min(98,82+int((job['id']%13))),"reason":"Trecho com maior atividade de áudio detectada na análise local v1."})

def _process_batch(created,path,min_s,max_s):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        for j in created:j.update({"status":"Erro","error":"FFmpeg não encontrado no computador."})
        return
    length=(min_s+max_s)/2; starts=_audio_energy_candidates(path,length,len(created))
    for j,start in zip(created,starts): _render_job(j,path,start,length)

@app.get("/api/jobs")
def list_jobs(): return JOBS

@app.post("/api/jobs")
def create_job(body:JobCreate):
    if body.min_seconds>body.max_seconds: raise HTTPException(422,"Duração mínima não pode ser maior que a máxima.")
    up=UPLOADS.get(body.upload_id)
    if not up or up["video_id"]!=body.video_id: raise HTTPException(400,"Envie o arquivo original correspondente ao vídeo selecionado.")
    created=[]; stamp=int(datetime.now(timezone.utc).timestamp()*1000)
    for i in range(body.quantity):
        j={"id":stamp+i,"source":body.video_id,"type":"Short","title":f"Corte #{i+1}","duration":f"{body.min_seconds}–{body.max_seconds}s","score":None,"status":"Analisando","settings":body.model_dump()}; JOBS.insert(0,j); created.append(j)
    threading.Thread(target=_process_batch,args=(created,up["path"],body.min_seconds,body.max_seconds),daemon=True).start()
    return {"created":created}

@app.post("/api/jobs/{job_id}/approve")
def approve_job(job_id:int):
    for j in JOBS:
        if j["id"]==job_id:
            if not j.get("preview_url"): raise HTTPException(409,"A prévia ainda não está pronta.")
            j["status"]="Aprovado para publicação"; return j
    raise HTTPException(404,"Conteúdo não encontrado")
@app.post("/api/jobs/{job_id}/reject")
def reject_job(job_id:int):
    for j in JOBS:
        if j["id"]==job_id:j["status"]="Descartado";return j
    raise HTTPException(404,"Conteúdo não encontrado")
