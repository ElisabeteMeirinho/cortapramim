import os
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path


class Postgres:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=()):
        return self.connection.execute(sql.replace("?", "%s"), params)

    def executescript(self, script):
        for statement in script.split(";"):
            if statement.strip():
                self.execute(statement)


@contextmanager
def database(sqlite_path, url=None):
    if url:
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(url, row_factory=dict_row, connect_timeout=10) as connection:
            yield Postgres(connection)
    else:
        connection = sqlite3.connect(sqlite_path, timeout=20)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            with connection:
                yield connection
        finally:
            connection.close()


@lru_cache
def object_client():
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=os.getenv("MEDIA_S3_ENDPOINT"),
        config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=30,
                      retries={"total_max_attempts": 2}, max_pool_connections=4,
                      s3={"addressing_style": "path"}),
    )


class Media:
    def __init__(self, root):
        self.root = root
        self.bucket = os.getenv("MEDIA_S3_BUCKET")

    def verify(self):
        if not self.bucket or not os.getenv("MEDIA_S3_ENDPOINT"):
            raise RuntimeError("Configure MEDIA_S3_BUCKET e MEDIA_S3_ENDPOINT para armazenamento persistente.")
        object_client().head_bucket(Bucket=self.bucket)

    def key(self, path):
        return "cortapramim/" + path.relative_to(self.root).as_posix()

    def save(self, path):
        if self.bucket:
            from boto3.s3.transfer import TransferConfig

            object_client().upload_file(
                str(path), self.bucket, self.key(path),
                Config=TransferConfig(use_threads=False),
            )
        return path

    def get(self, path):
        if path.is_file():
            try:
                os.utime(path, None)
                return path
            except FileNotFoundError:
                pass
        if not self.bucket:
            return None
        from boto3.s3.transfer import TransferConfig
        from botocore.exceptions import ClientError

        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".restore-", delete=False) as handle:
            temp = Path(handle.name)
        try:
            object_client().download_file(
                self.bucket, self.key(path), str(temp),
                Config=TransferConfig(use_threads=False),
            )
            temp.replace(path)
            return path
        except ClientError as exc:
            if exc.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        finally:
            temp.unlink(missing_ok=True)

    def delete(self, path):
        if self.bucket:
            object_client().delete_object(Bucket=self.bucket, Key=self.key(path))
        path.unlink(missing_ok=True)

    def sweep(self, max_age, cache_age, protected):
        for directory in ("sources", "clips"):
            for path in (self.root / directory).iterdir():
                if path.name in protected:
                    continue
                try:
                    age = time.time() - path.stat().st_mtime
                    if path.is_file() and age > (cache_age if self.bucket else max_age):
                        path.unlink(missing_ok=True)
                except FileNotFoundError:
                    continue
