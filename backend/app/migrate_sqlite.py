"""Copy an existing Corta Pra Mim SQLite backup to a private PostgreSQL database."""

import argparse
import sqlite3
from pathlib import Path

from . import main


TABLES = ("users", "channels", "subscriptions", "contract_acceptances", "payment_events",
          "clips", "sources", "analyses", "processing")


def migrate(backup: Path):
    if not main.DATABASE_URL:
        raise ValueError("Configure DATABASE_URL com o PostgreSQL de destino.")
    if not backup.is_file():
        raise FileNotFoundError(backup)
    main._init_db()
    with sqlite3.connect(f"{backup.resolve().as_uri()}?mode=ro", uri=True) as source, main._db() as target:
        existing = {table[0] for table in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in TABLES:
            if table not in existing:
                continue
            if table == "processing":
                # In-flight contexts are encrypted with the origin's session secret.
                rows = source.execute("SELECT * FROM processing WHERE status IN ('done','failed')")
            else:
                rows = source.execute(f"SELECT * FROM {table}")
            target_columns = {row["column_name"] for row in target.execute(
                """SELECT column_name FROM information_schema.columns
                   WHERE table_schema=current_schema() AND table_name=?""", (table,),
            )}
            selected = [(index, item[0]) for index, item in enumerate(rows.description) if item[0] in target_columns]
            columns = ",".join('"' + name.replace('"', '""') + '"' for _, name in selected)
            placeholders = ",".join("?" for _ in selected)
            copied = skipped = 0
            for row in rows:
                cursor = target.execute(f"INSERT INTO {table}({columns}) VALUES({placeholders}) ON CONFLICT DO NOTHING",
                                        tuple(row[index] for index, _ in selected))
                if cursor.rowcount:
                    copied += 1
                else:
                    skipped += 1
            print(f"{table}: {copied} copiados, {skipped} já existentes")


if __name__ == "__main__":
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("backup", type=Path)
    args = options.parse_args()
    migrate(args.backup)
