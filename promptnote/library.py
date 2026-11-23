from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from typing import Sequence

from .core.profiles import MODELS, RUNTIMES
from .core.semantic import CATEGORIES, SEED_TAGS, SEMANTIC_COLORS, TagInfo, category_id, tag_key


MIGRATIONS = ("""
CREATE TABLE prompts (
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, folder TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0, rating INTEGER NOT NULL DEFAULT 0,
    runtime TEXT NOT NULL, model TEXT NOT NULL, positive TEXT NOT NULL, negative TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, last_used TEXT, usage INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE revisions (
    id INTEGER PRIMARY KEY, prompt_id INTEGER NOT NULL REFERENCES prompts ON DELETE CASCADE,
    parent_id INTEGER REFERENCES revisions, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    positive TEXT NOT NULL, negative TEXT NOT NULL, runtime TEXT NOT NULL, model TEXT NOT NULL,
    note TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE INDEX revisions_by_prompt ON revisions(prompt_id, id DESC);
CREATE TABLE prompt_relations (
    child_id INTEGER PRIMARY KEY REFERENCES prompts ON DELETE CASCADE,
    parent_id INTEGER NOT NULL REFERENCES prompts ON DELETE CASCADE,
    revision_id INTEGER REFERENCES revisions, expansion TEXT NOT NULL DEFAULT '{}',
    CHECK(child_id != parent_id)
);
CREATE TABLE categories (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, color TEXT NOT NULL DEFAULT '', builtin INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE assets (
    id INTEGER PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, key TEXT NOT NULL,
    positive TEXT NOT NULL DEFAULT '', negative TEXT NOT NULL DEFAULT '', category TEXT REFERENCES categories,
    alias TEXT NOT NULL DEFAULT '', translation TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0,
    deprecated INTEGER NOT NULL DEFAULT 0, last_used TEXT, usage INTEGER NOT NULL DEFAULT 0,
    context TEXT NOT NULL, insertion TEXT NOT NULL DEFAULT 'copy', metadata TEXT NOT NULL DEFAULT '{}',
    UNIQUE(type, key)
);
CREATE INDEX assets_by_category ON assets(category, name);
CREATE TABLE asset_categories (
    asset_id INTEGER REFERENCES assets ON DELETE CASCADE, category_id TEXT REFERENCES categories,
    PRIMARY KEY(asset_id, category_id)
);
CREATE TABLE asset_terms (
    key TEXT NOT NULL, asset_id INTEGER NOT NULL REFERENCES assets ON DELETE CASCADE,
    PRIMARY KEY(key, asset_id)
);
CREATE INDEX asset_terms_by_asset ON asset_terms(asset_id);
CREATE INDEX asset_members_by_category ON asset_categories(category_id, asset_id);
CREATE TABLE shelves (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE shelf_items (
    shelf_id INTEGER REFERENCES shelves ON DELETE CASCADE, asset_id INTEGER REFERENCES assets ON DELETE CASCADE,
    PRIMARY KEY(shelf_id, asset_id)
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE saved_searches (name TEXT PRIMARY KEY, filters TEXT NOT NULL);
CREATE VIRTUAL TABLE library_fts USING fts5(kind UNINDEXED, title, content, terms, notes, prefix='2 3 4');
CREATE TRIGGER prompt_insert AFTER INSERT ON prompts BEGIN
    INSERT INTO library_fts(rowid, kind, title, content, terms, notes)
    VALUES(-new.id, 'prompt', new.title, new.positive || ' ' || new.negative, new.folder || ' ' || new.tags, new.notes);
END;
CREATE TRIGGER prompt_update AFTER UPDATE OF title, positive, negative, folder, tags, notes ON prompts BEGIN
    UPDATE library_fts SET title=new.title, content=new.positive || ' ' || new.negative,
        terms=new.folder || ' ' || new.tags, notes=new.notes WHERE rowid=-new.id;
END;
CREATE TRIGGER prompt_delete AFTER DELETE ON prompts BEGIN DELETE FROM library_fts WHERE rowid=-old.id; END;
CREATE TRIGGER asset_insert AFTER INSERT ON assets BEGIN
    INSERT INTO library_fts(rowid, kind, title, content, terms, notes)
    VALUES(new.id, 'asset', new.name, new.positive || ' ' || new.negative,
        new.alias || ' ' || new.translation || ' ' || new.type, new.notes);
END;
CREATE TRIGGER asset_update AFTER UPDATE OF name, positive, negative, alias, translation, type, notes ON assets BEGIN
    UPDATE library_fts SET title=new.name, content=new.positive || ' ' || new.negative,
        terms=new.alias || ' ' || new.translation || ' ' || new.type, notes=new.notes WHERE rowid=new.id;
END;
CREATE TRIGGER asset_delete AFTER DELETE ON assets BEGIN DELETE FROM library_fts WHERE rowid=old.id; END;
""", """
CREATE INDEX assets_by_preference ON assets(favorite DESC, last_used DESC, usage DESC, key);
""", """
CREATE TABLE prompt_thumbnails (
    prompt_id INTEGER PRIMARY KEY REFERENCES prompts(id) ON DELETE CASCADE,
    image BLOB NOT NULL
);
CREATE INDEX prompts_by_folder ON prompts(folder, updated_at DESC, id DESC);
""", """
CREATE TABLE folder_thumbnails (
    path TEXT PRIMARY KEY,
    image BLOB NOT NULL
);
""", """
ALTER TABLE prompts ADD COLUMN remark1 TEXT NOT NULL DEFAULT '';
ALTER TABLE prompts ADD COLUMN remark2 TEXT NOT NULL DEFAULT '';
CREATE TABLE prompt_tags (
    prompt_id INTEGER NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
    tag_key TEXT NOT NULL,
    name TEXT NOT NULL,
    PRIMARY KEY(prompt_id, tag_key)
);
CREATE INDEX prompt_tags_by_key ON prompt_tags(tag_key, prompt_id);
DROP TRIGGER prompt_insert;
DROP TRIGGER prompt_update;
CREATE TRIGGER prompt_insert AFTER INSERT ON prompts BEGIN
    INSERT INTO library_fts(rowid, kind, title, content, terms, notes)
    VALUES(-new.id, 'prompt', new.title, new.positive || ' ' || new.negative, new.folder || ' ' || new.tags,
        new.notes || ' ' || new.remark1 || ' ' || new.remark2);
END;
CREATE TRIGGER prompt_update AFTER UPDATE OF title, positive, negative, folder, tags, notes, remark1, remark2 ON prompts BEGIN
    UPDATE library_fts SET title=new.title, content=new.positive || ' ' || new.negative,
        terms=new.folder || ' ' || new.tags, notes=new.notes || ' ' || new.remark1 || ' ' || new.remark2 WHERE rowid=-new.id;
END;
""", """
ALTER TABLE assets ADD COLUMN registered_by_user INTEGER NOT NULL DEFAULT 0;
UPDATE assets SET registered_by_user=1
WHERE type<>'Tag' OR context<>'TAG' OR notes<>'' OR favorite=1 OR pinned=1
    OR id IN (SELECT asset_id FROM shelf_items)
    OR (source NOT IN ('PromptNote', 'Danbooru') AND source NOT LIKE 'Danbooru / %' AND source NOT LIKE '%.csv');
CREATE INDEX registered_assets_by_preference ON assets(favorite DESC, last_used DESC, usage DESC, key)
    WHERE registered_by_user=1;
""", """
INSERT INTO dictionary.assets
SELECT (SELECT coalesce(min(id),0) FROM dictionary.assets) - row_number() OVER (ORDER BY a.id),
       type,name,key,positive,negative,category,alias,translation,notes,source,favorite,pinned,
       deprecated,last_used,usage,context,insertion,metadata,registered_by_user
FROM main.assets a WHERE registered_by_user=0 AND NOT EXISTS (
    SELECT 1 FROM dictionary.assets d WHERE d.type=a.type AND d.key=a.key
);
INSERT OR IGNORE INTO dictionary.asset_terms
SELECT t.key,d.id FROM main.asset_terms t JOIN main.assets a ON a.id=t.asset_id
JOIN dictionary.assets d ON d.type=a.type AND d.key=a.key WHERE a.registered_by_user=0;
INSERT OR IGNORE INTO dictionary.asset_categories
SELECT c.category_id,d.id FROM main.asset_categories c JOIN main.assets a ON a.id=c.asset_id
JOIN dictionary.assets d ON d.type=a.type AND d.key=a.key WHERE a.registered_by_user=0;
INSERT OR IGNORE INTO dictionary.settings
SELECT key,value FROM main.settings WHERE key IN ('danbooru_catalog_revision','danbooru_catalog_source');
DELETE FROM main.settings WHERE key IN ('danbooru_catalog_revision','danbooru_catalog_source');
DELETE FROM main.assets WHERE registered_by_user=0;
INSERT INTO main.library_fts(library_fts) VALUES('optimize');
""")
PROMPT_METADATA_VERSION = 5
DICTIONARY_SPLIT_VERSION = 7
DICTIONARY_SCHEMA = """
CREATE TABLE dictionary.assets (
    id INTEGER PRIMARY KEY CHECK(id<0), type TEXT NOT NULL, name TEXT NOT NULL, key TEXT NOT NULL,
    positive TEXT NOT NULL DEFAULT '', negative TEXT NOT NULL DEFAULT '', category TEXT,
    alias TEXT NOT NULL DEFAULT '', translation TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '', favorite INTEGER NOT NULL DEFAULT 0, pinned INTEGER NOT NULL DEFAULT 0,
    deprecated INTEGER NOT NULL DEFAULT 0, last_used TEXT, usage INTEGER NOT NULL DEFAULT 0,
    context TEXT NOT NULL, insertion TEXT NOT NULL DEFAULT 'copy', metadata TEXT NOT NULL DEFAULT '{}',
    registered_by_user INTEGER NOT NULL DEFAULT 0, UNIQUE(type, key)
);
CREATE TABLE dictionary.asset_terms (
    key TEXT NOT NULL, asset_id INTEGER NOT NULL REFERENCES assets ON DELETE CASCADE, PRIMARY KEY(key, asset_id)
);
CREATE INDEX dictionary.asset_terms_by_asset ON asset_terms(asset_id);
CREATE TABLE dictionary.asset_categories (
    category_id TEXT NOT NULL, asset_id INTEGER NOT NULL REFERENCES assets ON DELETE CASCADE,
    PRIMARY KEY(category_id, asset_id)
);
CREATE INDEX dictionary.asset_categories_by_asset ON asset_categories(asset_id);
CREATE INDEX dictionary.assets_by_preference ON assets(favorite DESC,last_used DESC,usage DESC,key);
CREATE TABLE dictionary.settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE VIRTUAL TABLE dictionary.library_fts USING fts5(kind UNINDEXED, title, content, terms, notes, prefix='2 3 4');
CREATE TRIGGER dictionary.asset_insert AFTER INSERT ON assets BEGIN
    INSERT INTO library_fts(rowid, kind, title, content, terms, notes)
    VALUES(new.id, 'asset', new.name, new.positive || ' ' || new.negative,
        new.alias || ' ' || new.translation || ' ' || new.type, new.notes);
END;
CREATE TRIGGER dictionary.asset_update AFTER UPDATE OF name, positive, negative, alias, translation, type, notes ON assets BEGIN
    UPDATE library_fts SET title=new.name, content=new.positive || ' ' || new.negative,
        terms=new.alias || ' ' || new.translation || ' ' || new.type, notes=new.notes WHERE rowid=new.id;
END;
CREATE TRIGGER dictionary.asset_delete AFTER DELETE ON assets BEGIN DELETE FROM library_fts WHERE rowid=old.id; END;
PRAGMA dictionary.user_version=1;
"""
PREFIXES = {
    "/char": "Character", "/expr": "Expression", "/pose": "Pose", "/bg": "Background",
    "/situation": "Situation", "/artist": "Artist", "/quality": "Quality Preset", "/lora": "LoRA",
    "/emb": "Embedding", "/wc": "Wildcard", "/snippet": "Snippet",
}
DANBOORU_CATEGORIES = {"0": "general", "1": "artist", "3": "series-copyright", "4": "character", "5": "meta"}


def dictionary_path_for(library: Path) -> Path:
    name = "dictionary.sqlite3" if library.name.casefold() == "library.sqlite3" else f"{library.stem}.dictionary.sqlite3"
    return library.with_name(name)


@dataclass(frozen=True, slots=True)
class Prompt:
    id: int | None = None
    title: str = "Untitled"
    folder: str = ""
    tags: str = ""
    favorite: int = 0
    rating: int = 0
    runtime: str = "a1111-dp"
    model: str = "anima-base"
    positive: str = ""
    negative: str = ""
    notes: str = ""
    remark1: str = ""
    remark2: str = ""


@dataclass(frozen=True, slots=True)
class Asset:
    id: int | None = None
    type: str = "Tag"
    name: str = ""
    positive: str = ""
    negative: str = ""
    category: str | None = None
    alias: str = ""
    translation: str = ""
    notes: str = ""
    source: str = ""
    favorite: int = 0
    pinned: int = 0
    deprecated: int = 0
    context: str = "PROMPT_FRAGMENT"
    insertion: str = "copy"
    metadata: dict = field(default_factory=dict)


def fts_query(query: str) -> str:
    return " ".join(f'"{word}"*' for word in re.findall(r"[^\W_]+", query, re.UNICODE))


class Library:
    def __init__(self, path: str | Path, *, timeout=5.0):
        self.connection = sqlite3.connect(path, timeout=timeout)
        self.connection.row_factory = sqlite3.Row
        try:
            self.connection.execute("PRAGMA foreign_keys=ON")
            version = self.connection.execute("PRAGMA main.user_version").fetchone()[0]
            if version > len(MIGRATIONS):
                raise ValueError("The library belongs to a newer PromptNote version.")
            self._tag_store = "dictionary" if len(MIGRATIONS) >= DICTIONARY_SPLIT_VERSION else "main"
            converting = self._tag_store == "dictionary" and version < DICTIONARY_SPLIT_VERSION
            if self._tag_store == "dictionary":
                self._attach_dictionary(path, converting)
            self._migrate()
            if converting:
                self.connection.execute("VACUUM main")
            for store in self._asset_stores:
                if self.connection.execute(f"PRAGMA {store}.journal_mode").fetchone()[0] == "delete":
                    self.connection.execute(f"PRAGMA {store}.journal_mode=WAL")
        except BaseException:
            self.connection.close()
            raise

    @property
    def _asset_stores(self):
        return ("main", "dictionary") if self._tag_store == "dictionary" else ("main",)

    def _attach_dictionary(self, path, converting):
        destination = ":memory:" if str(path) == ":memory:" else str(dictionary_path_for(Path(path)))
        db = self.connection
        db.execute("ATTACH DATABASE ? AS dictionary", (destination,))
        if converting:
            # The conversion writes both files and needs SQLite's atomic multi-file commit.
            for store in self._asset_stores:
                mode = db.execute(f"PRAGMA {store}.journal_mode=DELETE").fetchone()[0]
                if mode not in ("delete", "memory"):
                    raise sqlite3.OperationalError("Could not lock the library for the dictionary migration.")
        version = db.execute("PRAGMA dictionary.user_version").fetchone()[0]
        if version > 1:
            raise ValueError("The dictionary belongs to a newer PromptNote version.")
        if version == 0:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("PRAGMA dictionary.user_version").fetchone()[0]:
                    self._execute_sql(DICTIONARY_SCHEMA)
                    if not converting:
                        self._seed_tags("dictionary")

    def _execute_sql(self, script):
        pending = ""
        for line in script.splitlines(keepends=True):
            pending += line
            if sqlite3.complete_statement(pending):
                self.connection.execute(pending)
                pending = ""
        if pending.strip():
            raise ValueError("Incomplete database migration.")

    def _seed_tags(self, store):
        for name, category, translation, alias in SEED_TAGS:
            if store == "dictionary" and self.resource("Tag", name, store=store) is not None:
                continue
            self._save_asset(Asset(name=name, positive=name, category=category, alias=alias,
                                   translation=translation, source="PromptNote", context="TAG"), store=store)

    def _migrate(self):
        db = self.connection
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise ValueError("The library belongs to a newer PromptNote version.")
        while version < len(MIGRATIONS):
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version >= len(MIGRATIONS):
                    break
                number = version + 1
                self._execute_sql(MIGRATIONS[version])
                if number == 1:
                    db.executemany("INSERT INTO categories VALUES (?, ?, ?, 1)",
                                   [(category_id(label), label, SEMANTIC_COLORS.get(category_id(label), ""))
                                    for label in CATEGORIES])
                    self._seed_tags("main")
                if number == PROMPT_METADATA_VERSION:
                    for row in db.execute("SELECT id,tags,runtime,model FROM prompts"):
                        runtime, model = RUNTIMES.get(row["runtime"]), MODELS.get(row["model"])
                        runtime_name = runtime.name if runtime else row["runtime"]
                        model_name = model.name if model else row["model"]
                        db.execute("UPDATE prompts SET remark1=?, remark2=? WHERE id=?",
                                   (runtime_name, model_name, row["id"]))
                        self._replace_prompt_tags(row["id"], row["tags"])
                if number == DICTIONARY_SPLIT_VERSION:
                    self._seed_tags("dictionary")
                db.execute(f"PRAGMA user_version={number}")
                version = number

    def close(self):
        self.connection.close()

    def get_prompt(self, prompt_id: int) -> Prompt:
        row = self.connection.execute("SELECT * FROM prompts WHERE id=?", (prompt_id,)).fetchone()
        if row is None:
            raise KeyError(prompt_id)
        return Prompt(**{name: row[name] for name in Prompt.__dataclass_fields__})

    def save_prompt(self, prompt: Prompt, *, snapshot=False, note="") -> int:
        with self.connection:
            return self._save_prompt(prompt, snapshot, note)

    def _save_prompt(self, prompt: Prompt, snapshot: bool, note: str) -> int:
        values = tuple(getattr(prompt, key) for key in Prompt.__dataclass_fields__ if key != "id")
        keys = ", ".join(key for key in Prompt.__dataclass_fields__ if key != "id")
        if prompt.id is None:
            placeholders = ", ".join("?" for _ in values)
            prompt_id = self.connection.execute(f"INSERT INTO prompts ({keys}) VALUES ({placeholders})", values).lastrowid
        else:
            prompt_id = prompt.id
            changed = self.connection.execute(
                f"UPDATE prompts SET ({keys})=({', '.join('?' for _ in values)}), updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (*values, prompt_id),
            )
            if not changed.rowcount:
                raise KeyError(prompt_id)
        self._replace_prompt_tags(prompt_id, prompt.tags)
        if snapshot:
            self._revision(prompt_id, prompt, note)
        return prompt_id

    def _replace_prompt_tags(self, prompt_id: int, tags: str):
        names = {}
        for part in re.split(r"[,，、]", tags):
            name = part.strip()
            if name:
                names.setdefault(name.casefold(), name)
        self.connection.execute("DELETE FROM prompt_tags WHERE prompt_id=?", (prompt_id,))
        self.connection.executemany("INSERT INTO prompt_tags VALUES (?,?,?)",
                                    ((prompt_id, key, name) for key, name in names.items()))

    def prompt_tag_counts(self) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT tag_key, MIN(name) AS name, COUNT(*) AS count FROM prompt_tags "
            "GROUP BY tag_key ORDER BY count DESC, tag_key",
        ).fetchall()

    def _revision(self, prompt_id: int, prompt: Prompt, note: str):
        payload = (prompt.positive, prompt.negative, prompt.runtime, prompt.model)
        digest = sha256(json.dumps(payload, ensure_ascii=True).encode("ascii")).hexdigest()
        previous = self.connection.execute(
            "SELECT id,hash FROM revisions WHERE prompt_id=? ORDER BY id DESC LIMIT 1", (prompt_id,),
        ).fetchone()
        if not previous or previous["hash"] != digest:
            self.connection.execute(
                "INSERT INTO revisions (prompt_id,parent_id,positive,negative,runtime,model,note,hash) VALUES (?,?,?,?,?,?,?,?)",
                (prompt_id, previous["id"] if previous else None, *payload, note, digest),
            )

    def revisions(self, prompt_id: int) -> list[sqlite3.Row]:
        return self.connection.execute("SELECT * FROM revisions WHERE prompt_id=? ORDER BY id DESC", (prompt_id,)).fetchall()

    def related(self, prompt_id: int) -> list[sqlite3.Row]:
        return self.connection.execute(
            """SELECT p.id, p.title, 'Parent' AS relationship FROM prompt_relations r
               JOIN prompts p ON p.id=r.parent_id WHERE r.child_id=?
               UNION ALL
               SELECT p.id, p.title, 'Variant' FROM prompt_relations r
               JOIN prompts p ON p.id=r.child_id WHERE r.parent_id=?""",
            (prompt_id, prompt_id),
        ).fetchall()

    def variant(self, parent: Prompt, variant: Prompt, expansion: dict | None = None, *, use_saved_parent=False) -> int:
        with self.connection:
            if use_saved_parent:
                parent_id = parent.id
                self._revision(parent_id, self.get_prompt(parent_id), "")
            else:
                parent_id = self._save_prompt(parent, True, "")
            root = self.revisions(parent_id)[0]["id"]
            child_id = self._save_prompt(variant, True, "Frozen expansion" if expansion else "Variant")
            self.connection.execute("INSERT INTO prompt_relations VALUES (?,?,?,?)",
                                    (child_id, parent_id, root, json.dumps(expansion or {}, ensure_ascii=False)))
        return child_id

    def delete_prompt(self, prompt_id: int) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM prompts WHERE id=?", (prompt_id,))

    def search_prompts(self, query: str = "", *, folder=None, favorite=False, runtime=None,
                       model=None, since=None, limit=200, offset=0, folders: Sequence[str] | None = None,
                       tag: str | None = None) -> list[sqlite3.Row]:
        match = fts_query(query)
        filters = []
        params: list = []
        if match:
            filters.append("p.id IN (SELECT -rowid FROM library_fts WHERE library_fts MATCH ? AND kind='prompt')")
            params.append(match)
        elif query.strip():
            filters.append("instr(p.title, ?) > 0")
            params.append(query.strip())
        for col, value in (("folder", folder), ("runtime", runtime), ("model", model)):
            if value is not None:
                filters.append(f"p.{col}=?")
                params.append(value)
        if folders is not None:
            filters.append(f"p.folder IN ({', '.join('?' for _ in folders)})")
            params.extend(folders)
        if since:
            filters.append("p.updated_at>=?")
            params.append(since)
        if favorite:
            filters.append("p.favorite=1")
        if tag is not None:
            filters.append("p.id IN (SELECT prompt_id FROM prompt_tags WHERE tag_key=?)")
            params.append(tag.strip().casefold())
        where = " AND ".join(filters) or "1"
        return self.connection.execute(
            f"SELECT id,title,folder,tags,favorite FROM prompts p WHERE {where} "
            "ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?", (*params, limit, offset),
        ).fetchall()

    def prompt_thumbnails(self, identifiers: Sequence[int]) -> dict[int, bytes]:
        if not identifiers:
            return {}
        placeholders = ", ".join("?" for _ in identifiers)
        return dict(self.connection.execute(
            f"SELECT prompt_id,image FROM prompt_thumbnails WHERE prompt_id IN ({placeholders})", identifiers,
        ))

    def set_prompt_thumbnail(self, identifier: int, image: bytes | None) -> None:
        with self.connection:
            if image is None:
                self.connection.execute("DELETE FROM prompt_thumbnails WHERE prompt_id=?", (identifier,))
            else:
                self.connection.execute(
                    "INSERT INTO prompt_thumbnails VALUES (?,?) ON CONFLICT(prompt_id) DO UPDATE SET image=excluded.image",
                    (identifier, image),
                )

    def folder_thumbnails(self, paths: Sequence[tuple[str, ...]]) -> dict[tuple[str, ...], bytes]:
        if not paths:
            return {}
        keys = {json.dumps(path, ensure_ascii=False): path for path in paths}
        placeholders = ", ".join("?" for _ in keys)
        return {keys[row[0]]: row[1] for row in self.connection.execute(
            f"SELECT path,image FROM folder_thumbnails WHERE path IN ({placeholders})", tuple(keys),
        )}

    def set_folder_thumbnail(self, path: tuple[str, ...], image: bytes | None) -> None:
        key = json.dumps(path, ensure_ascii=False)
        with self.connection:
            if image is None:
                self.connection.execute("DELETE FROM folder_thumbnails WHERE path=?", (key,))
            else:
                self.connection.execute(
                    "INSERT INTO folder_thumbnails VALUES (?,?) ON CONFLICT(path) DO UPDATE SET image=excluded.image",
                    (key, image),
                )

    def folders(self) -> list[str]:
        return [row[0] for row in self.connection.execute("SELECT DISTINCT folder FROM prompts WHERE folder!='' ORDER BY folder")]

    def search_all(self, query: str, *, limit=100) -> list[sqlite3.Row]:
        match = fts_query(query)
        if not match:
            return []
        return self.connection.execute(
            "SELECT kind,abs(rowid) AS id,title FROM library_fts WHERE library_fts MATCH ? "
            "AND (rowid<0 OR EXISTS (SELECT 1 FROM assets WHERE id=library_fts.rowid AND registered_by_user=1)) "
            "ORDER BY bm25(library_fts,0,4,1,2,0.5),title LIMIT ?", (match, limit),
        ).fetchall()

    def categories(self) -> list[sqlite3.Row]:
        return self.connection.execute("SELECT * FROM categories ORDER BY label COLLATE NOCASE").fetchall()

    def save_category(self, label: str, color: str, key: str | None = None) -> str:
        key = key or category_id(label)
        if not key:
            raise ValueError("A category needs a name.")
        with self.connection:
            self.connection.execute(
                "INSERT INTO categories (id,label,color) VALUES (?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET label=excluded.label,color=excluded.color",
                (key, label, color),
            )
        return key

    def get_asset(self, asset_id: int) -> Asset:
        store = self._store_for_id(asset_id)
        row = self.connection.execute(f"SELECT * FROM {store}.assets WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            raise KeyError(asset_id)
        return self._read_asset(row)

    @staticmethod
    def _read_asset(row: sqlite3.Row) -> Asset:
        values = {key: row[key] for key in Asset.__dataclass_fields__}
        values["metadata"] = json.loads(values["metadata"])
        return Asset(**values)

    def save_asset(self, asset: Asset, categories: Sequence[str] = ()) -> int:
        with self.connection:
            if asset.id is not None and asset.id < 0:
                asset = replace(asset, id=None)
            if asset.id is None and asset.type == "Tag":
                existing = self.resource("Tag", asset.name)
                if existing is not None and not existing["registered_by_user"]:
                    tag = self._read_asset(existing)
                    asset = replace(asset, id=tag.id if self._tag_store == "main" else None,
                                    positive=asset.positive or tag.positive,
                                    category=asset.category or tag.category, alias=asset.alias or tag.alias,
                                    translation=asset.translation or tag.translation, source=asset.source or tag.source,
                                    metadata={**tag.metadata, **asset.metadata})
            identifier = self._save_asset(asset, categories)
            self.connection.execute("UPDATE assets SET registered_by_user=1 WHERE id=?", (identifier,))
            return identifier

    def _store_for_id(self, asset_id):
        return self._tag_store if asset_id < 0 else "main"

    def _save_asset(self, asset: Asset, categories: Sequence[str] = (), *, store="main") -> int:
        key = tag_key(asset.name)
        if not key:
            raise ValueError("An asset needs a name.")
        values = tuple(getattr(asset, name) for name in Asset.__dataclass_fields__
                       if name not in ("id", "metadata"))
        values += (json.dumps(asset.metadata, ensure_ascii=False), key)
        names = [name for name in Asset.__dataclass_fields__ if name != "id"] + ["key"]
        keys = ", ".join(names)
        placeholders = ", ".join("?" for _ in values)
        if asset.id is None:
            if store == "dictionary":
                cursor = self.connection.execute(
                    f"INSERT INTO dictionary.assets (id,{keys}) SELECT coalesce(min(id),0)-1,{placeholders} "
                    "FROM dictionary.assets", values,
                )
            else:
                cursor = self.connection.execute(f"INSERT INTO main.assets ({keys}) VALUES ({placeholders})", values)
            asset_id = cursor.lastrowid
        else:
            asset_id = asset.id
            cursor = self.connection.execute(
                f"UPDATE {store}.assets SET ({keys})=({placeholders}) WHERE id=?", (*values, asset_id),
            )
            if not cursor.rowcount:
                raise KeyError(asset_id)
        terms = {key} | {tag_key(alias) for alias in asset.alias.split(",") if alias.strip()}
        if asset.type in {"Tag", "Artist", "Character", "Expression", "Pose", "Situation", "Background"} and asset.positive:
            terms.add(tag_key(asset.positive))
        self.connection.execute(f"DELETE FROM {store}.asset_terms WHERE asset_id=?", (asset_id,))
        self.connection.executemany(f"INSERT INTO {store}.asset_terms (key,asset_id) VALUES (?,?)",
                                    [(term, asset_id) for term in terms if term])
        self.connection.execute(f"DELETE FROM {store}.asset_categories WHERE asset_id=?", (asset_id,))
        memberships = {category for category in (*categories, asset.category) if category}
        self.connection.executemany(f"INSERT INTO {store}.asset_categories (asset_id,category_id) VALUES (?,?)",
                                    [(asset_id, category) for category in memberships])
        return asset_id

    def asset_categories(self, asset_id: int) -> list[str]:
        store = self._store_for_id(asset_id)
        return [row[0] for row in self.connection.execute(
            f"SELECT category_id FROM {store}.asset_categories WHERE asset_id=? ORDER BY category_id", (asset_id,))]

    def delete_asset(self, asset_id: int):
        with self.connection:
            self.connection.execute("DELETE FROM assets WHERE id=?", (asset_id,))

    def search_assets(self, query: str = "", *, view="", shelf=None, limit=100, completion=False) -> list[sqlite3.Row]:
        prefix, _, residual = query.strip().partition(" ")
        prefixes = {**PREFIXES, **self.settings().get("search_prefixes", {})}
        asset_type = prefixes.get(prefix.casefold())
        if asset_type:
            query = residual
        query = query.strip()
        match = fts_query(query)
        stores = self._asset_stores if completion and shelf is None else ("main",)
        combined = len(stores) > 1
        params = {"type": asset_type, "match": match, "key": tag_key(query), "shelf": shelf,
                  "limit": limit * 2 if combined else limit}
        if asset_type:
            params["category"] = {"Quality Preset": "quality", "Snippet": "snippet"}.get(asset_type, category_id(asset_type))

        def candidates(store):
            filters = ["a.deprecated=0" if completion else "a.registered_by_user=1"]
            if asset_type:
                filters.append(f"(a.type=:type OR a.id IN (SELECT asset_id FROM {store}.asset_categories WHERE category_id=:category))")
            if match:
                filters.append(f"a.id IN (SELECT rowid FROM {store}.library_fts WHERE library_fts MATCH :match AND kind='asset')")
            elif query:
                filters.append("a.key=:key")
            if shelf is not None:
                filters.append("a.id IN (SELECT asset_id FROM main.shelf_items WHERE shelf_id=:shelf)")
            if preference := {"Favorites": "a.favorite=1", "Pinned": "a.pinned=1",
                              "Recently Used": "a.last_used IS NOT NULL", "Most Used": "a.usage>0"}.get(view):
                filters.append(preference)
            rank = (f"CASE WHEN a.key=:key THEN 0 WHEN substr(a.key,1,length(:key))=:key THEN 1 "
                    f"WHEN a.id IN (SELECT asset_id FROM {store}.asset_terms WHERE key=:key) THEN 2 ELSE 3 END") if query else "0"
            return (f"SELECT a.*,c.label AS category_label,c.color AS category_color,{rank} AS match_rank "
                    f"FROM {store}.assets a LEFT JOIN main.categories c ON a.category=c.id WHERE {' AND '.join(filters)}")

        order = {
            "Recently Used": "last_used DESC,usage DESC",
            "Most Used": "usage DESC,last_used DESC",
        }.get(view, "favorite DESC,last_used DESC,usage DESC")
        selection = " UNION ALL ".join(candidates(store) for store in stores)
        rows = self.connection.execute(
            f"{selection} ORDER BY match_rank,{order},key,id DESC LIMIT :limit", params,
        ).fetchall()
        if not combined:
            return rows
        unique = {}
        for row in rows:
            key = row["type"], row["key"]
            if key not in unique or unique[key]["id"] < 0 < row["id"]:
                unique[key] = row
        return list(unique.values())[:limit]

    def lookup_tags(self, names: Sequence[str]) -> dict[str, TagInfo]:
        keys = list({tag_key(name) for name in names if tag_key(name)})
        lookup_keys = list({candidate for key in keys for candidate in
                            (key, key.replace(" ", "_"), key.replace("_", " "))})
        result = {}
        for i in range(0, len(lookup_keys), 400):
            batch = lookup_keys[i:i + 400]
            markers = ", ".join("?" for _ in batch)
            selection = " UNION ALL ".join(
                f"""SELECT t.key AS lookup_key,a.*,c.label,c.color FROM {store}.asset_terms t
                    JOIN {store}.assets a ON a.id=t.asset_id LEFT JOIN main.categories c ON c.id=a.category
                    WHERE t.key IN ({markers}) AND a.type NOT IN ('Snippet','Wildcard','Template','LoRA','Embedding')"""
                for store in self._asset_stores
            )
            rows = self.connection.execute(
                f"SELECT * FROM ({selection}) ORDER BY lookup_key=key DESC,category IS NOT NULL DESC,deprecated,id>0 DESC,abs(id)",
                batch * len(self._asset_stores),
            )
            for row in rows:
                result.setdefault(row["lookup_key"], TagInfo(
                    row["name"], row["category"] or "", row["label"] or "", row["translation"],
                    tuple(alias.strip() for alias in row["alias"].split(",") if alias.strip()),
                    row["usage"], row["source"], row["notes"], row["color"] or "",
                ))
        for key in keys:
            fallback = result.get(key.replace(" ", "_")) or result.get(key.replace("_", " "))
            if fallback is not None:
                result.setdefault(key, fallback)
        return result

    def resource(self, kind: str, name: str, *, store=None):
        stores = (store,) if store else self._asset_stores if kind == "Tag" else ("main",)
        key = tag_key(name)
        for schema in stores:
            row = self.connection.execute(
                f"SELECT * FROM {schema}.assets WHERE type=? AND key=?", (kind, key),
            ).fetchone()
            if row is not None:
                return row
        return None

    def wildcards(self) -> list[Asset]:
        return [self._read_asset(row) for row in self.connection.execute(
            "SELECT * FROM assets WHERE type='Wildcard' ORDER BY key",
        )]

    def mark_used(self, asset_id: int):
        store = self._store_for_id(asset_id)
        with self.connection:
            self.connection.execute(f"UPDATE {store}.assets SET usage=usage+1,last_used=CURRENT_TIMESTAMP WHERE id=?",
                                    (asset_id,))

    def catalog_settings(self):
        return {row[0]: json.loads(row[1]) for row in self.connection.execute(
            f"SELECT key,value FROM {self._tag_store}.settings WHERE key IN ('danbooru_catalog_revision','danbooru_catalog_source')"
        )}

    def import_tags(self, rows, source: str, *, catalog_revision: str | None = None) -> int:
        count = 0
        exclude_artists = False
        store = self._tag_store
        with self.connection:
            # Acquire a write lock on the dictionary before reads, leaving the user library writable.
            self.connection.execute(f"UPDATE {store}.settings SET value=value WHERE key='danbooru_catalog_revision'")
            if catalog_revision is not None:
                if self.catalog_settings().get("danbooru_catalog_revision") == catalog_revision:
                    return 0
                exclude_artists = self.settings().get("exclude_catalog_artists", False)
            categories = {row["id"] for row in self.categories()}
            for data in rows:
                if not data or not data[0].strip() or (
                    data[0].lstrip().startswith("#") and (len(data) < 2 or not data[1].strip())
                ):
                    continue
                padded = [*data, "", "", "", ""]
                name, category, posts, alias, translation = (part.strip() for part in padded[:5])
                if not tag_key(name) or (
                    name.casefold() in {"tag", "name", "canonical_name"} and category.casefold() == "category"
                ):
                    continue
                category = DANBOORU_CATEGORIES.get(category, category_id(category))
                if exclude_artists and category == "artist":
                    continue
                if category not in categories:
                    category = None
                existing = self.resource("Tag", name, store=store)
                if catalog_revision is not None and not existing and "_" in name:
                    # Merge with a local spaced form when it represents the same tag.
                    existing = self.resource("Tag", name.replace("_", " "), store=store)
                    if existing and name != existing["name"]:
                        alias = ", ".join(part for part in (name, alias) if part)
                metadata = {"danbooru_post_count": int(posts)} if (
                    catalog_revision is not None and posts.isascii() and posts.isdigit()
                ) else {}
                existing_asset = self._read_asset(existing) if existing else None
                if existing_asset:
                    # Preserve local edits and usage when merging a dictionary into an existing tag.
                    asset = replace(existing_asset, category=existing_asset.category or category,
                                    translation=existing_asset.translation or translation,
                                    metadata={**existing_asset.metadata, **metadata},
                                    alias=", ".join(dict.fromkeys(
                                        item.strip() for item in (existing_asset.alias + "," + alias).split(",") if item.strip()
                                    )))
                    memberships = self.asset_categories(asset.id)
                else:
                    asset = Asset(name=name, category=category, positive=name, alias=alias,
                                  translation=translation, source=source, context="TAG", metadata=metadata)
                    memberships = ()
                self._save_asset(asset, memberships, store=store)
                count += 1
            if catalog_revision is not None:
                self.connection.executemany(
                    f"INSERT INTO {store}.settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (("danbooru_catalog_revision", json.dumps(catalog_revision)),
                     ("danbooru_catalog_source", json.dumps(source))),
                )
        return count

    def shelves(self):
        return self.connection.execute("SELECT * FROM shelves ORDER BY name").fetchall()

    def add_to_shelf(self, label: str, asset_id: int):
        with self.connection:
            self.connection.execute("INSERT OR IGNORE INTO shelves(name) VALUES (?)", (label,))
            self.connection.execute(
                "INSERT OR IGNORE INTO shelf_items SELECT id, ? FROM shelves WHERE name=?", (asset_id, label),
            )

    def settings(self):
        return {row[0]: json.loads(row[1]) for row in self.connection.execute("SELECT * FROM settings")}

    def save_settings(self, values: dict):
        with self.connection:
            self.connection.executemany(
                "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                [(key, json.dumps(value, ensure_ascii=False)) for key, value in values.items()],
            )

    def backup(self, path: Path):
        main_db = self.connection.execute("PRAGMA database_list").fetchone()[2]
        if main_db and Path(main_db).resolve() == path.resolve():
            raise ValueError("Choose a different path for the backup.")
        # Exclusive creation protects an existing file selected by accident.
        with path.open("xb"):
            pass
        target = sqlite3.connect(path)
        try:
            self.connection.backup(target)
        finally:
            target.close()
