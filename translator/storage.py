import json
import os
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from .locales import english, manual_locale
from .text_rules import translatable, valid_target


MODEL_FILE = "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
DEVICES = {"auto": "Automatycznie", "cpu": "Tylko CPU", "gpu": "Preferuj GPU (Vulkan)"}
DEFAULT_SETTINGS = {"model_path": f"models/{MODEL_FILE}", "threads": 0, "batch_size": 24, "device": "auto"}
LEASE_SECONDS = 150
SEED = [
    ("Work Order", "Zlecenie robocze"),
    ("Production Order", "Zlecenie produkcyjne"),
    ("Bill of Materials", "Lista materiałowa"),
]


def json_text(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def data_path():
    base = os.environ.get("MANUFACTURING_TRANSLATOR_DATA")
    if base:
        return Path(base)
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "ManufacturingAIExcelTranslator"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "ManufacturingAIExcelTranslator"


class Store:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else data_path() / "translator.sqlite3"
        self.config_error = ""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS terms (
                    id INTEGER PRIMARY KEY,
                    kind TEXT NOT NULL CHECK(kind IN ('memory', 'glossary')),
                    source TEXT NOT NULL,
                    language TEXT NOT NULL,
                    target TEXT NOT NULL,
                    context TEXT NOT NULL,
                    approved INTEGER NOT NULL,
                    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(kind, source, language, context)
                );
                CREATE TABLE IF NOT EXISTS settings (
                    name TEXT PRIMARY KEY, value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL, filename TEXT NOT NULL,
                    mode TEXT NOT NULL, config TEXT NOT NULL,
                    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    state TEXT NOT NULL DEFAULT 'ready',
                    message TEXT NOT NULL DEFAULT '',
                    lease TEXT, expires REAL NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    job TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    id INTEGER NOT NULL, request TEXT, result TEXT,
                    decision TEXT, replacement TEXT,
                    PRIMARY KEY(job, id)
                );
                CREATE TABLE IF NOT EXISTS translation_cache (
                    fingerprint TEXT PRIMARY KEY, target TEXT NOT NULL
                );
            """)
            seed = db.execute("INSERT OR IGNORE INTO settings VALUES ('seeded', 'true')")
            if seed.rowcount:
                for source, target in SEED:
                    self._write_term(db, "glossary", source, "pl", target, "", True)
            configured = db.execute("SELECT 1 FROM settings WHERE name='local_preferences'").fetchone()
        defaults_file = Path(__file__).resolve().parents[1] / "config.json"
        if not configured and defaults_file.is_file():
            try:
                preferred = json.loads(defaults_file.read_text(encoding="utf-8-sig"))
                self.save_settings(**{name: preferred.get(name, default) for name, default in DEFAULT_SETTINGS.items()})
            except (OSError, KeyError, TypeError, AttributeError, ValueError):
                self.config_error = "Sprawdź plik config.json. Aplikacja używa domyślnych ustawień lokalnych."

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def settings(self):
        with self.db() as db:
            row = db.execute("SELECT value FROM settings WHERE name='local_preferences'").fetchone()
        return {**DEFAULT_SETTINGS, **(json.loads(row["value"]) if row else {})}

    def save_settings(self, model_path, threads, batch_size, device="auto"):
        model_path = model_path.strip()
        if not model_path.lower().endswith(".gguf") or "://" in model_path or model_path.startswith(("\\\\", "//")):
            raise ValueError("Podaj ścieżkę do lokalnego pliku .gguf.")
        if type(threads) is not int or not 0 <= threads <= 32:
            raise ValueError("Wybierz od 0 do 32 wątków. Zero włącza dobór automatyczny.")
        if type(batch_size) is not int or not 1 <= batch_size <= 32:
            raise ValueError("Liczba pozycji w partii musi mieścić się w zakresie 1–32.")
        if device not in DEVICES:
            raise ValueError("Wybierz prawidłowy tryb obliczeń.")
        config = dict(model_path=model_path, threads=threads, batch_size=batch_size, device=device)
        with self.db() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('local_preferences', ?)", (json_text(config),))

    def cached(self, fingerprints):
        hits = {}
        with self.db() as db:
            for start in range(0, len(fingerprints), 500):
                group = fingerprints[start:start + 500]
                marks = ",".join("?" for _ in group)
                hits.update((row["fingerprint"], row["target"]) for row in db.execute(
                    f"SELECT fingerprint,target FROM translation_cache WHERE fingerprint IN ({marks})", group))
        return hits

    def clear_cache(self):
        with self.db() as db:
            db.execute("DELETE FROM translation_cache")

    def prune_cache(self):
        with self.db() as db:
            db.execute("DELETE FROM translation_cache WHERE rowid IN "
                       "(SELECT rowid FROM translation_cache ORDER BY rowid DESC LIMIT -1 OFFSET 100000)")

    def terms(self, kind, approved_only=False):
        with self.db() as db:
            result = db.execute(
                "SELECT * FROM terms WHERE kind=? AND (NOT ? OR approved=1) ORDER BY source, language, context",
                (kind, approved_only),
            )
            return [dict(row) for row in result]

    @staticmethod
    def _checked(source, language, target, context, approved):
        if not all(isinstance(value, str) for value in (source, language, target, context)):
            raise ValueError("Źródło, język, tłumaczenie i kontekst muszą być tekstem.")
        code = manual_locale(language)
        if not code or english(code) or not translatable(source) or not valid_target(source, target):
            raise ValueError("Sprawdź język docelowy, treść tłumaczenia i znaczniki techniczne.")
        if len(source) > 32767 or len(context) > 4096 or approved not in (True, False, 0, 1):
            raise ValueError("Tekst, kontekst lub stan zatwierdzenia wykracza poza obsługiwany zakres.")
        return source, code, target, context, int(approved)

    @staticmethod
    def _write_term(db, kind, source, language, target, context, approved):
        db.execute("""
            INSERT INTO terms(kind,source,language,target,context,approved) VALUES(?,?,?,?,?,?)
            ON CONFLICT(kind,source,language,context) DO UPDATE SET
                target=excluded.target, approved=excluded.approved, updated=CURRENT_TIMESTAMP
            """, (kind, source, language, target, context, approved))

    def save_term(self, kind, source, language, target, context, approved, term_id=None):
        fields = self._checked(source, language, target, context, approved)
        with self.db() as db:
            if term_id is None:
                self._write_term(db, kind, *fields)
            else:
                try:
                    db.execute("""
                        UPDATE terms SET source=?,language=?,target=?,context=?,approved=?,updated=CURRENT_TIMESTAMP
                        WHERE id=? AND kind=?
                        """, (*fields, term_id, kind))
                except sqlite3.IntegrityError as error:
                    raise ValueError("Wpis z tym źródłem, językiem i kontekstem już istnieje.") from error

    def delete_term(self, kind, term_id):
        with self.db() as db:
            db.execute("DELETE FROM terms WHERE kind=? AND id=?", (kind, term_id))

    def import_terms(self, kind, data):
        if len(data) > 20 * 1024**2:
            raise ValueError("Import ma limit 20 MB.")
        try:
            contents = json.loads(data.decode("utf-8-sig"))
            if not isinstance(contents, dict) or contents.get("version") != 1 or contents.get("kind") != kind:
                raise ValueError("Wybierz plik JSON wyeksportowany z tej samej zakładki.")
            rows = contents.get("terms")
            if not isinstance(rows, list) or len(rows) > 50000:
                raise ValueError("Plik powinien zawierać listę maksymalnie 50 000 wpisów.")
            checked = []
            for index, row in enumerate(rows, 1):
                try:
                    checked.append(self._checked(row["source"], row["language"], row["target"],
                                                 row.get("context", ""), row.get("approved", False)))
                except (KeyError, AttributeError, TypeError, ValueError) as error:
                    raise ValueError(f"Wiersz {index} zawiera nieprawidłowy wpis.") from error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("Plik nie jest poprawnym JSON zapisanym w UTF-8.") from error
        with self.db() as db:
            for row in checked:
                self._write_term(db, kind, *row)
        return len(checked)

    def export_terms(self, kind):
        fields = ("source", "language", "target", "context", "approved", "updated")
        return json.dumps({"version": 1, "kind": kind, "terms": [
            {field: row[field] for field in fields} for row in self.terms(kind)
        ]}, indent=2, ensure_ascii=False).encode("utf-8")

    def create_job(self, workbook, mode, config, tasks):
        job_id = uuid.uuid4().hex
        with self.db() as db:
            state = "ready" if any(task.request for task in tasks) else "complete"
            db.execute("INSERT INTO jobs(id,digest,filename,mode,config,state) VALUES(?,?,?,?,?,?)",
                       (job_id, workbook.digest, workbook.filename, mode, json_text(config), state))
            db.executemany("INSERT INTO tasks(job,id,request,result) VALUES(?,?,?,?)", (
                (job_id, index, json_text(task.request) if task.request else None,
                 json_text(task.result) if task.result else None) for index, task in enumerate(tasks)
            ))
        return job_id

    def job(self, job_id):
        with self.db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row, config=json.loads(row["config"])) if row else None

    def jobs(self):
        with self.db() as db:
            return [dict(row) for row in db.execute(
                "SELECT id,digest,filename,mode,created,state,message,input_tokens,output_tokens,expires FROM jobs "
                "ORDER BY created DESC, rowid DESC"
            )]

    def tasks(self, job_id, pending_only=False):
        with self.db() as db:
            return [
                dict(row, request=json.loads(row["request"]) if row["request"] else None,
                     result=json.loads(row["result"]) if row["result"] else None)
                for row in db.execute(
                    "SELECT * FROM tasks WHERE job=? AND (NOT ? OR (result IS NULL AND decision IS NULL)) ORDER BY id",
                    (job_id, pending_only),
                )
            ]

    def claim(self, job_id):
        lease = uuid.uuid4().hex
        with self.db() as db:
            now = time.time()
            changed = db.execute(
                "UPDATE jobs SET lease=?,expires=?,state='running',message='' WHERE id=? AND expires<=?",
                (lease, now + LEASE_SECONDS, job_id, now),
            ).rowcount
        return lease if changed else None

    def renew(self, job_id, lease):
        with self.db() as db:
            db.execute("UPDATE jobs SET expires=? WHERE id=? AND lease=?",
                       (time.time() + LEASE_SECONDS, job_id, lease))

    def checkpoint(self, job_id, lease, results, input_tokens, output_tokens, cache_rows=()):
        with self.db() as db:
            updated = db.execute(
                "UPDATE jobs SET input_tokens=input_tokens+?,output_tokens=output_tokens+?,expires=? "
                "WHERE id=? AND lease=?",
                (input_tokens, output_tokens, time.time() + LEASE_SECONDS, job_id, lease),
            ).rowcount
            if not updated:
                raise RuntimeError("Inna sesja przejęła to zadanie.")
            db.executemany("UPDATE tasks SET result=? WHERE job=? AND id=?",
                           ((json_text(value), job_id, task_id) for task_id, value in results.items()))
            db.executemany("INSERT OR REPLACE INTO translation_cache VALUES (?,?)", cache_rows)

    def finish(self, job_id, lease, state, message=""):
        with self.db() as db:
            db.execute("UPDATE jobs SET state=?,message=?,lease=NULL,expires=0 WHERE id=? AND lease=?",
                       (state, message, job_id, lease))

    def decide(self, job_id, task_id, decision, value=None, remember=None):
        with self.db() as db:
            if not db.execute("UPDATE jobs SET message=message WHERE id=? AND expires<=?",
                              (job_id, time.time())).rowcount:
                raise ValueError("Poczekaj, aż bieżąca partia zakończy przetwarzanie.")
            db.execute("UPDATE tasks SET decision=?,replacement=? WHERE job=? AND id=?",
                       (decision, value, job_id, task_id))
            if remember:
                self._write_term(db, "memory", *self._checked(*remember, True))
            if not db.execute("SELECT 1 FROM tasks WHERE job=? AND result IS NULL AND decision IS NULL LIMIT 1",
                              (job_id,)).fetchone():
                db.execute("UPDATE jobs SET state='complete',message='' WHERE id=?", (job_id,))

    def delete_job(self, job_id):
        with self.db() as db:
            return bool(db.execute("DELETE FROM jobs WHERE id=? AND expires<=?", (job_id, time.time())).rowcount)
