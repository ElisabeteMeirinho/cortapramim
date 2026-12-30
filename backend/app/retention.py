"""Persistent media inventory and conservative retention policy.

All admissions/claims serialize under one database transaction. R2 is private;
the application owns authorization and deletion. Expiration is fixed at admission.
"""
import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

GB = 1_000_000_000
DAY = 86400
DEFAULT = {"capacity_bytes": 10*GB, "alert": 70, "reduce": 80, "restrict": 90,
           "block": 95, "days_normal": 5, "days_alert": 4, "days_reduce": 3,
           "days_restrict": 1, "restricted_upload_bytes": 50_000_000}
STATES = ("pending", "ready", "deleting")
SCHEMA = """
CREATE TABLE IF NOT EXISTS storage_settings(id INTEGER PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS storage_files(path TEXT PRIMARY KEY, owner TEXT NOT NULL,
  size_bytes BIGINT NOT NULL, created DOUBLE PRECISION NOT NULL, expires DOUBLE PRECISION NOT NULL,
  state TEXT NOT NULL, digest TEXT, task_id TEXT, delete_claimed DOUBLE PRECISION);
CREATE INDEX IF NOT EXISTS storage_files_owner ON storage_files(owner,state);
CREATE INDEX IF NOT EXISTS storage_files_expiry ON storage_files(state,expires);
CREATE TABLE IF NOT EXISTS storage_reservations(id TEXT PRIMARY KEY, owner TEXT NOT NULL,
  size_bytes BIGINT NOT NULL, expires DOUBLE PRECISION NOT NULL, task_id TEXT);
CREATE TABLE IF NOT EXISTS storage_leases(id TEXT PRIMARY KEY, owner TEXT NOT NULL, expires DOUBLE PRECISION NOT NULL);
CREATE TABLE IF NOT EXISTS storage_events(id TEXT PRIMARY KEY, created DOUBLE PRECISION NOT NULL,
  action TEXT NOT NULL, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS storage_ops(period TEXT NOT NULL, class TEXT NOT NULL,
  count BIGINT NOT NULL, PRIMARY KEY(period,class));
"""

def validate_settings(settings):
    cfg = {**DEFAULT, **settings}
    if set(cfg) != set(DEFAULT) or any(type(v) is not int for v in cfg.values()):
        raise ValueError("Configuração inválida.")
    if not 0 < cfg["alert"] < cfg["reduce"] < cfg["restrict"] < cfg["block"] <= 95:
        raise ValueError("Os percentuais devem crescer e o bloqueio não pode ultrapassar 95%.")
    if not 1 <= cfg["days_restrict"] <= cfg["days_reduce"] <= cfg["days_alert"] <= cfg["days_normal"] <= 5:
        raise ValueError("Os prazos devem ser decrescentes, entre 1 e 5 dias.")
    # No automatic expansion past the verified free allowance.
    if not 1_000_000 <= cfg["capacity_bytes"] <= 10*GB:
        raise ValueError("A capacidade deve estar dentro de 10 GB no modo gratuito.")
    if not 1 <= cfg["restricted_upload_bytes"] <= cfg["capacity_bytes"]:
        raise ValueError("Limite por upload inválido.")
    return cfg

def tier(cfg, used):
    percentage = 100 * used / cfg["capacity_bytes"]
    if percentage >= cfg["block"]: return "blocked", cfg["days_restrict"]
    if percentage >= cfg["restrict"]: return "restricted", cfg["days_restrict"]
    if percentage >= cfg["reduce"]: return "reduced", cfg["days_reduce"]
    if percentage >= cfg["alert"]: return "alert", cfg["days_alert"]
    return "normal", cfg["days_normal"]

def digest_file(path):
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024*1024), b""):
            sha.update(chunk)
    return sha.hexdigest()

def job_paths(job):
    paths = set()
    for field in ("preview_url", "cover_url"):
        if job.get(field):
            paths.add("clips/" + Path(str(job[field])).name)
    if job.get("clip_file"):
        paths.add("clips/" + job["clip_file"])
    if job.get("source_file"):
        paths.add("sources/" + job["source_file"])
    return paths

def confirmed(job):
    """Only positively confirmed remote publications are terminal."""
    pub = job.get("publication") or {}
    if not pub or job.get("status") != "Publicado" or pub.get("publish_at"):
        return False
    results = job.get("publications") or pub.get("platforms")
    if results:
        targets = job.get("selected_publication_platforms") or list(results)
        return bool(targets) and all(
            results.get(p, {}).get("ok") is True and
            (bool(results[p].get("id")) and results[p].get("status") == "processed" if p == "youtube" else
             bool(results[p].get("media_id")) and results[p].get("status") == "PUBLISHED" if p == "instagram" else
             bool(results[p].get("publish_id")) and results[p].get("status") == "PUBLISH_COMPLETE")
            for p in targets)
    return bool(pub.get("youtube_id")) and pub.get("upload_status") == "processed"

def protected(job):
    if job.get("status") in {"Agendado", "Publicando", "Publicação parcial", "Enviado ao YouTube"}:
        return True
    results = job.get("publications") or {}
    targets = job.get("selected_publication_platforms") or list(results)
    return (bool(job.get("publication")) and not confirmed(job)) or (bool(results) and not confirmed(job) and (
        any(v.get("ok") for v in results.values()) or
        any(results.get(p, {}).get("status") in {"PROCESSING","STARTED","UNKNOWN"} for p in targets)
    ))

class StoragePolicy:
    def __init__(self, db, db_url, media, enabled):
        self.db, self.db_url, self.media, self.enabled = db, db_url, media, enabled

    def init(self, con):
        con.executescript(SCHEMA)
        con.execute("INSERT INTO storage_settings(id,data) VALUES(1,?) ON CONFLICT(id) DO NOTHING", (json.dumps(DEFAULT),))

    @contextmanager
    def locked(self):
        with self.db() as con:
            con.execute("SELECT pg_advisory_xact_lock(677305218)" if self.db_url else "BEGIN IMMEDIATE")
            yield con

    def settings(self, con):
        return validate_settings(json.loads(con.execute("SELECT data FROM storage_settings WHERE id=1").fetchone()["data"]))

    def update(self, changes):
        with self.locked() as con:
            cfg=validate_settings({**self.settings(con), **changes})
            con.execute("UPDATE storage_settings SET data=? WHERE id=1",(json.dumps(cfg),))
            return cfg

    def _retire_reservations(self, con, now):
        con.execute("""DELETE FROM storage_reservations WHERE
          (task_id IS NULL AND expires<=?) OR
          (task_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM processing p
           WHERE p.id=storage_reservations.task_id AND p.status IN ('queued','running')))""",(now,))
        con.execute("DELETE FROM storage_leases WHERE expires<=?",(now,))

    def usage(self, con):
        actual=con.execute("SELECT COALESCE(SUM(size_bytes),0) n FROM storage_files").fetchone()["n"]
        reserved=con.execute("SELECT COALESCE(SUM(size_bytes),0) n FROM storage_reservations").fetchone()["n"]
        return int(actual), int(reserved)

    def _ensure_idle_deletion(self, con, owner):
        if con.execute("SELECT 1 FROM storage_files WHERE owner=? AND state='deleting' LIMIT 1",(owner,)).fetchone():
            raise HTTPException(423,"Uma limpeza está em andamento. Tente novamente em instantes.")

    def _admit(self, con, size, upload=False):
        cfg=self.settings(con)
        actual, reserved=self.usage(con)
        mode, _=tier(cfg,actual+reserved)
        if upload and (mode=="blocked" or (mode=="restricted" and size>cfg["restricted_upload_bytes"])):
            raise HTTPException(507,"Armazenamento próximo do limite. Baixe e exclua vídeos disponíveis ou tente novamente mais tarde.")
        if actual+reserved+size > cfg["capacity_bytes"]*cfg["block"]//100:
            raise HTTPException(507,"Capacidade segura insuficiente. Não foi iniciado armazenamento adicional.")

    def reserve(self, con, id, owner, size, task_id=None, upload=False):
        if not self.enabled: return
        self._retire_reservations(con,time.time())
        self._ensure_idle_deletion(con,owner)
        self._admit(con,int(size),upload)
        con.execute("INSERT INTO storage_reservations(id,owner,size_bytes,expires,task_id) VALUES(?,?,?,?,?)",
                    (id,owner,int(size),time.time()+3600,task_id))

    def reserve_upload(self,id,owner,size):
        if self.enabled:
            with self.locked() as con:
                self._retire_reservations(con,time.time())
                self.reserve(con,id,owner,size,upload=True)

    def release(self,id):
        if self.enabled and id:
            with self.locked() as con:
                con.execute("DELETE FROM storage_reservations WHERE id=?",(id,))

    @contextmanager
    def lease(self,owner,id):
        if not self.enabled:
            yield
            return
        with self.locked() as con:
            self._ensure_idle_deletion(con,owner)
            self._retire_reservations(con,time.time())
            if con.execute("SELECT 1 FROM storage_leases WHERE id=?",(id,)).fetchone():
                raise HTTPException(409,"Operação já em andamento.")
            con.execute("INSERT INTO storage_leases(id,owner,expires) VALUES(?,?,?)",(id,owner,time.time()+3600))
        try: yield
        finally:
            with self.locked() as con: con.execute("DELETE FROM storage_leases WHERE id=?",(id,))

    def save(self,path,owner,reservation=None,task_id=None,dedup=False):
        if not self.enabled: return self.media.save(path)
        key=path.relative_to(self.media.root).as_posix()
        size=path.stat().st_size
        digest=digest_file(path) if dedup else None
        with self.locked() as con:
            self._ensure_idle_deletion(con, owner)
            if digest:
                prior=con.execute("SELECT path FROM storage_files WHERE owner=? AND digest=? AND state='ready' AND expires>? ORDER BY created LIMIT 1",(owner,digest,time.time())).fetchone()
                if prior:
                    path.unlink(missing_ok=True)
                    return self.media.root / prior["path"]
            prior=con.execute("SELECT * FROM storage_files WHERE path=?",(key,)).fetchone()
            if prior and (prior["owner"]!=owner or prior["state"]=="deleting"):
                raise HTTPException(409,"Arquivo indisponível para gravação.")
            rr=con.execute("SELECT size_bytes FROM storage_reservations WHERE id=? AND owner=?",(reservation,owner)).fetchone() if reservation else None
            reserved=int(rr["size_bytes"]) if rr else 0
            old_size=int(prior["size_bytes"]) if prior else 0
            versioned=getattr(self.media,"versioned",False)
            delta=size if versioned else max(0,size-old_size)
            pending_size=old_size+size if versioned else max(size,old_size)
            self._admit(con,max(0,delta-reserved))
            consume=min(delta,reserved)
            if consume:
                con.execute("UPDATE storage_reservations SET size_bytes=size_bytes-? WHERE id=?",(consume,reservation))
            actual,total_reserved=self.usage(con)
            cfg=self.settings(con)
            _, days=tier(cfg,actual+total_reserved+delta)
            expires=prior["expires"] if prior else time.time()+days*DAY
            con.execute("""INSERT INTO storage_files(path,owner,size_bytes,created,expires,state,digest,task_id)
                VALUES(?,?,?,?,?,'pending',?,?) ON CONFLICT(path) DO UPDATE SET
                size_bytes=excluded.size_bytes,state='pending',digest=excluded.digest,task_id=excluded.task_id""",
                (key,owner,pending_size,time.time(),expires,digest,task_id))
        # Pending remains counted on failure or process crash: never report unverified free space.
        self.media.save(path)
        self.record_op("A", 1 if size<8*1024*1024 else 2+(size+8*1024*1024-1)//(8*1024*1024))
        with self.locked() as con:
            con.execute("UPDATE storage_files SET state='ready',size_bytes=? WHERE path=? AND owner=?",(size,key,owner))
        return path

    def file_info(self,owner,path):
        if not self.enabled: return None
        key=path.relative_to(self.media.root).as_posix()
        with self.db() as con:
            row=con.execute("SELECT path,size_bytes,expires,state FROM storage_files WHERE path=? AND owner=?",(key,owner)).fetchone()
            return dict(row) if row else None

    def _jobs(self,con,owner=None):
        rows=con.execute("SELECT data FROM clips WHERE owner=?",(owner,)).fetchall() if owner else con.execute("SELECT data FROM clips").fetchall()
        return [json.loads(x["data"]) for x in rows]

    def _protected_paths(self,jobs):
        out=set()
        for job in jobs:
            if protected(job): out.update(job_paths(job))
        return out

    def _owner_busy(self,con,owner,now):
        return bool(con.execute("SELECT 1 FROM processing WHERE owner=? AND status IN ('queued','running') LIMIT 1",(owner,)).fetchone()
            or con.execute("SELECT 1 FROM storage_leases WHERE owner=? AND expires>? LIMIT 1",(owner,now)).fetchone()
            or con.execute("SELECT 1 FROM storage_reservations WHERE owner=? AND task_id IS NULL AND expires>? LIMIT 1",(owner,now)).fetchone())

    @staticmethod
    def _published_paths(jobs):
        eligible=set(); not_done=set()
        for j in jobs:
            (eligible if confirmed(j) else not_done).update(job_paths(j))
        return eligible-not_done

    def cleanup(self,manual_path=None,owner=None):
        """Conservative claim then delete. No remote deletion before durable claim."""
        if not self.enabled: return {"deleted":0,"bytes":0,"failed":0,"enabled":False}
        now=time.time(); claims=[]
        with self.locked() as con:
            self._retire_reservations(con,now)
            candidates=con.execute("SELECT * FROM storage_files WHERE owner=? AND path=?",(owner,manual_path)).fetchall() if manual_path else con.execute("SELECT * FROM storage_files ORDER BY expires").fetchall()
            cache={}
            for row in candidates:
                row=dict(row); o=row["owner"]
                if o not in cache:
                    js=self._jobs(con,o); cache[o]=(self._owner_busy(con,o,now),self._protected_paths(js),self._published_paths(js))
                busy,protected_paths,published=cache[o]
                if busy or row["path"] in protected_paths:
                    if manual_path: raise HTTPException(409,"Arquivo protegido por processamento ou publicação.")
                    continue
                if row["state"]=="deleting" and (row["delete_claimed"] or 0)>now-3600:
                    continue
                if row["state"]=="pending" and now-row["created"]<3600:
                    continue
                if manual_path or row["state"]=="deleting" or row["expires"]<=now or row["path"] in published:
                    con.execute("UPDATE storage_files SET state='deleting',delete_claimed=? WHERE path=?",(now,row["path"]))
                    claims.append(row)
                if len(claims)>=50: break
        count=bytes_deleted=failed=0
        for row in claims:
            try:
                self.media.delete(self.media.root / row["path"])
                with self.locked() as con:
                    con.execute("DELETE FROM storage_files WHERE path=? AND state='deleting' AND delete_claimed=?",(row["path"],now))
                count+=1; bytes_deleted+=row["size_bytes"]
            except Exception:
                failed+=1  # preserve state/accounting so next sweep can retry
                with self.locked() as con:
                    con.execute("UPDATE storage_files SET delete_claimed=NULL WHERE path=? AND delete_claimed=?",(row["path"],now))
        if manual_path and not claims: raise HTTPException(404,"Arquivo não disponível.")
        if claims:
            import uuid
            with self.locked() as con:
                con.execute("INSERT INTO storage_events(id,created,action,details) VALUES(?,?,?,?)",
                    (uuid.uuid4().hex,now,"manual" if manual_path else "automatic",
                     json.dumps({"deleted":count,"bytes":bytes_deleted,"failed":failed})))
        return {"deleted":count,"bytes":bytes_deleted,"failed":failed,"enabled":True}

    def reserve_download(self, size):
        """Conservative UTC daily estimate, counting attempts before transfer."""
        if not self.enabled or not getattr(self.media,"versioned",False): return
        with self.locked() as con:
            day=time.strftime("%Y-%m-%d",time.gmtime())
            caps={"download_bytes":900_000_000,"B":2250}
            # Estimate two or more calls, including ranged reads on large objects.
            increments={"download_bytes":int(size),"B":2+(int(size)+8*1024*1024-1)//(8*1024*1024)}
            for cls,n in increments.items():
                row=con.execute("SELECT count FROM storage_ops WHERE period=? AND class=?",(day,cls)).fetchone()
                if (int(row["count"]) if row else 0)+n > caps[cls]:
                    raise HTTPException(429,"Limite diário preventivo de downloads atingido. Tente novamente amanhã.")
            for cls,n in increments.items():
                con.execute("""INSERT INTO storage_ops(period,class,count) VALUES(?,?,?)
                    ON CONFLICT(period,class) DO UPDATE SET count=storage_ops.count+excluded.count""",(day,cls,n))

    def summary(self):
        if not self.enabled: return {"enabled":False}
        with self.locked() as con:
            now=time.time()
            self._retire_reservations(con,now)
            cfg=self.settings(con); used,reserved=self.usage(con)
            rows=[dict(x) for x in con.execute("SELECT owner,COUNT(*) files,SUM(size_bytes) bytes FROM storage_files GROUP BY owner ORDER BY bytes DESC").fetchall()]
            files=[dict(x) for x in con.execute("SELECT path,size_bytes,expires,state FROM storage_files").fetchall()]
            js=self._jobs(con); protected_paths=self._protected_paths(js)
            stats=con.execute("SELECT pg_database_size(current_database()) n").fetchone()["n"] if self.db_url else None
            history=[{**dict(x),"details":json.loads(x["details"])} for x in con.execute("SELECT * FROM storage_events ORDER BY created DESC LIMIT 20").fetchall()]
            ops={x["class"]:x["count"] for x in con.execute("SELECT class,count FROM storage_ops WHERE period=?",(time.strftime("%Y-%m",time.gmtime()),)).fetchall()}
            daily={x["class"]:x["count"] for x in con.execute("SELECT class,count FROM storage_ops WHERE period=?",(time.strftime("%Y-%m-%d",time.gmtime()),)).fetchall()}
            mode,days=tier(cfg,used+reserved)
            return {"enabled":True,"settings":cfg,"used_bytes":used,"reserved_bytes":reserved,"available_bytes":max(0,cfg["capacity_bytes"]-used-reserved),"percent":round(100*(used+reserved)/cfg["capacity_bytes"],2),"mode":mode,"retention_days":days,"users":rows,"files":len(files),"protected":sum(f["path"] in protected_paths for f in files),"awaiting_delete":sum(f["state"]=="deleting" or f["expires"]<=now for f in files if f["path"] not in protected_paths),"history":history,"db_bytes":stats,"operations":ops,"daily_operations":daily,"provider":"Backblaze B2" if getattr(self.media,"versioned",False) else "S3","download_cap_bytes":900_000_000 if getattr(self.media,"versioned",False) else None,"operation_scope":"application_estimate"}

    def record_op(self,cls,count=1):
        if self.enabled:
            with self.db() as con:
                con.execute("""INSERT INTO storage_ops(period,class,count) VALUES(?,?,?)
                    ON CONFLICT(period,class) DO UPDATE SET count=storage_ops.count+excluded.count""",
                    (time.strftime("%Y-%m",time.gmtime()),cls,int(count)))
