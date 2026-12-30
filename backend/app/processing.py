import json
import logging
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

import portalocker
from fastapi import HTTPException

log = logging.getLogger("uvicorn.error").getChild("cpm.processing")
current_task = ContextVar("processing_task", default=None)
current_attempt = ContextVar("processing_attempt", default=None)


class ProcessingQueue:
    def __init__(self, db, db_url, lock_path, seal, unseal, handler, sweep, admission=None):
        self.db = db
        self.db_url = db_url
        self.lock_path = lock_path
        self.seal = seal
        self.unseal = unseal
        self.handler = handler
        self.sweep = sweep
        self.admission = admission
        self.stop = threading.Event()
        self.wake = threading.Event()

    def enqueue(self, owner, kind, payload, session, request_key=None):
        task_id = uuid.uuid4().hex
        with self.db() as con:
            if self.admission:
                con.execute("SELECT pg_advisory_xact_lock(677305218)" if self.db_url else "BEGIN IMMEDIATE")
            inserted = con.execute(
                """INSERT INTO processing(id,owner,kind,payload,context,status,progress,stage,created,request_key)
                   VALUES(?,?,?,?,?,'queued',0,?,?,?) ON CONFLICT(owner,request_key) DO NOTHING""",
                (task_id, owner, kind, json.dumps(payload), self.seal(session),
                 "Na fila", time.time(), request_key),
            )
            if self.admission and inserted.rowcount:
                self.admission(con,task_id,owner,kind,payload)
            if request_key:
                task_id = con.execute(
                    "SELECT id FROM processing WHERE owner=? AND request_key=?", (owner, request_key),
                ).fetchone()["id"]
        self.wake.set()
        return {"task_id": task_id}

    def status(self, owner, task_id):
        with self.db() as con:
            row = con.execute(
                "SELECT id,kind,status,progress,stage,result,error,created FROM processing WHERE owner=? AND id=?",
                (owner, task_id),
            ).fetchone()
        if not row:
            raise HTTPException(404, "Processamento não encontrado.")
        result = dict(row)
        for key in ("result", "error"):
            result[key] = json.loads(result[key]) if result[key] else None
        return result

    def progress(self, percent, stage):
        task_id = current_task.get()
        if task_id:
            with self.db() as con:
                con.execute("""UPDATE processing SET progress=?,stage=? WHERE id=? AND progress<=?
                               AND status='running' AND attempts=?""",
                            (percent, stage, task_id, percent, current_attempt.get()))

    @contextmanager
    def _worker_lock(self):
        if self.db_url:
            import psycopg

            # A session-level lock survives commits and is released if the worker exits.
            with psycopg.connect(self.db_url, autocommit=True, connect_timeout=10,
                                 keepalives_idle=30, keepalives_interval=10, keepalives_count=3) as connection:
                row = connection.execute("SELECT pg_try_advisory_lock(677305216)").fetchone()
                yield (lambda: connection.execute("SELECT 1")) if row[0] else None
        else:
            lock = portalocker.Lock(str(self.lock_path), mode="a", timeout=0, fail_when_locked=True)
            try:
                lock.acquire()
            except portalocker.exceptions.AlreadyLocked:
                yield None
            else:
                try:
                    yield lambda: None
                finally:
                    lock.release()

    def run(self):
        while not self.stop.is_set():
            try:
                with self._worker_lock() as check_lock:
                    if check_lock:
                        self._work(check_lock)
            except Exception:
                log.exception("Falha no worker de processamento")
            self.stop.wait(5)

    def _work(self, check_lock):
        with self.db() as con:
            con.execute("""UPDATE processing SET status='failed',stage='Interrompido',error=?,context=NULL
                           WHERE status='running' AND attempts>=3""", (json.dumps({
                "status": 503, "message": "O trabalho foi interrompido três vezes. Tente com um trecho menor."
            }),))
            con.execute("""UPDATE processing SET status='queued',progress=0,stage='Recuperando após interrupção'
                           WHERE status='running'""")
        last_sweep = -3600
        while not self.stop.is_set():
            check_lock()
            if time.monotonic() - last_sweep >= 900:
                try:
                    self.sweep()
                except Exception:
                    log.exception("Falha na limpeza periódica")
                last_sweep = time.monotonic()
            self.wake.clear()
            if not self.run_one():
                self.wake.wait(3)

    def run_one(self):
        with self.db() as con:
            row = con.execute(
                "SELECT * FROM processing WHERE status='queued' ORDER BY created,id LIMIT 1",
            ).fetchone()
            if not row:
                return False
            con.execute("UPDATE processing SET status='running',stage=?,attempts=attempts+1 WHERE id=?",
                        ("Preparando a fonte", row["id"]))
        log.info("Processamento iniciado id=%s tipo=%s tentativa=%s", row["id"], row["kind"], row["attempts"]+1)
        token = current_task.set(row["id"])
        attempt = current_attempt.set(row["attempts"] + 1)
        try:
            self.handler(row["kind"], json.loads(row["payload"]), self.unseal(row["context"]))
            log.info("Processamento concluído id=%s", row["id"])
        except Exception as exc:
            if isinstance(exc, HTTPException):
                error = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
                error = {**error, "status": exc.status_code}
            else:
                log.exception("Falha no processamento %s", row["id"])
                error = {"message": "Falha ao processar. Tente novamente.", "status": 500}
            log.warning("Processamento falhou id=%s status=%s", row["id"], error["status"])
            with self.db() as con:
                con.execute("""UPDATE processing SET status='failed',stage='Falha',error=?,context=NULL
                               WHERE id=? AND status='running' AND attempts=?""",
                            (json.dumps(error), row["id"], current_attempt.get()))
        finally:
            current_attempt.reset(attempt)
            current_task.reset(token)
        return True

    def finish(self, con, result):
        cursor = con.execute(
            """UPDATE processing SET status='done',stage='Concluído',progress=100,result=?,context=NULL
               WHERE id=? AND status='running' AND attempts=?""",
            (json.dumps(result), current_task.get(), current_attempt.get()),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("A tentativa de processamento foi substituída.")

