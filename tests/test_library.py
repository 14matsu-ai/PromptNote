from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

from promptnote.library import MIGRATIONS, Asset, Library, Prompt, dictionary_path_for
from promptnote.core.profiles import MODELS, RUNTIMES
from promptnote.prompt_io import export_markdown, import_markdown


def test_catalog_refresh_respects_library_artist_exclusion(tmp_path):
    db = Library(tmp_path / "library.sqlite3")
    db.save_settings({"exclude_catalog_artists": True})
    rows = [["sample_artist", "1", "21"], ["example_character", "4", "10"], ["example_work", "3", "8"]]
    assert db.import_tags(rows, "Danbooru", catalog_revision="example") == 2
    assert not db.search_assets("/artist", completion=True)
    assert db.resource("Tag", "example_character")["category"] == "character"
    assert db.resource("Tag", "example_work")["category"] == "series-copyright"
    db.close()


def test_migration_crud_fts_and_reopen(tmp_path):
    path = tmp_path / "library.sqlite3"
    db = Library(path)
    assert db.connection.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    original = Prompt(title="Summer", folder="Projects", tags="beach, sample", favorite=1,
                      positive="🌸 raw\r\n<future value:a,b>\rnext", negative="ugly")
    prompt_id = db.save_prompt(original, snapshot=True)
    assert db.get_prompt(prompt_id) == replace(original, id=prompt_id)
    assert db.search_prompts("future", folder="Projects", favorite=True)[0]["id"] == prompt_id
    assert db.search_prompts("ugly")[0]["id"] == prompt_id
    assert db.search_prompts("beach")[0]["id"] == prompt_id
    assert db.search_prompts("beach", folder="Unknown") == []
    db.save_prompt(replace(original, id=prompt_id, positive="new content"))
    assert len(db.revisions(prompt_id)) == 1
    assert db.search_prompts("future") == []
    assert db.search_prompts("new")[0]["id"] == prompt_id
    db.close()
    db = Library(path)
    assert db.get_prompt(prompt_id).positive == "new content"
    db.delete_prompt(prompt_id)
    assert not db.search_prompts("Summer")
    db.close()


def test_revisions_and_variant(tmp_path):
    db = Library(tmp_path / "library.sqlite3")
    original = Prompt(positive="{red|blue}", negative="other")
    parent_id = db.save_prompt(original, snapshot=True)
    parent = db.get_prompt(parent_id)
    db.save_prompt(parent, snapshot=True)
    assert len(db.revisions(parent_id)) == 1
    parent = replace(parent, positive="{red|green}")
    child_id = db.variant(parent, replace(parent, id=None, title="Fixed", positive="green"), {"seed": 4})
    revisions = db.revisions(parent_id)
    assert revisions[0]["parent_id"] == revisions[1]["id"]
    assert db.related(child_id)[0]["id"] == parent_id
    assert db.related(parent_id)[0]["id"] == child_id
    assert db.get_prompt(parent_id).positive == "{red|green}"
    assert db.get_prompt(child_id).positive == "green"
    db.delete_prompt(parent_id)
    assert db.get_prompt(child_id).positive == "green"
    db.close()


def test_existing_prompt_profiles_and_tags_are_migrated_to_metadata(tmp_path, monkeypatch):
    path = tmp_path / "old.sqlite3"
    with monkeypatch.context() as legacy:
        legacy.setattr("promptnote.library.MIGRATIONS", MIGRATIONS[:4])
        db = Library(path)
        with db.connection:
            db.connection.execute(
                "INSERT INTO prompts(title,runtime,model,positive,negative,tags) VALUES (?,?,?,?,?,?)",
                ("Saved", "a1111-dp", "sdxl", "smile", "blur", "Street, street，夜、立ち絵"),
            )
            db.connection.execute(
                "INSERT INTO prompts(title,runtime,model,positive,negative,tags) VALUES (?,?,?,?,?,?)",
                ("Custom", "custom", "personal-model", "other", "", "Street Lights"),
            )
        db.close()

    db = Library(path)
    saved = db.get_prompt(1)
    assert (saved.remark1, saved.remark2) == (RUNTIMES["a1111-dp"].name, MODELS["sdxl"].name)
    assert (saved.runtime, saved.model, saved.positive, saved.negative) == ("a1111-dp", "sdxl", "smile", "blur")
    assert db.get_prompt(2).remark2 == "personal-model"
    assert {row["id"] for row in db.search_prompts(tag="Street")} == {1}
    assert next(row for row in db.prompt_tag_counts() if row["tag_key"] == "street")["count"] == 1
    assert {row["id"] for row in db.search_prompts("SDXL")} == {1}
    db.save_prompt(replace(saved, tags="Café", remark2="future model name"))
    assert not db.search_prompts(tag="street")
    assert db.search_prompts("future", tag="CAFÉ")[0]["id"] == 1
    db.delete_prompt(1)
    assert not db.search_prompts(tag="café")
    db.close()

def test_variant_can_use_saved_parent_without_overwriting_it(tmp_path):
    db = Library(tmp_path / "library.sqlite3")
    identifier = db.save_prompt(Prompt(positive="saved prompt"))
    draft = replace(db.get_prompt(identifier), positive="draft text")
    child = db.variant(draft, replace(draft, id=None), use_saved_parent=True)
    assert db.get_prompt(identifier).positive == "saved prompt"
    assert db.revisions(identifier)[0]["positive"] == "saved prompt"
    assert db.get_prompt(child).positive == "draft text"
    assert db.related(child)[0]["id"] == identifier
    db.close()


def test_dictionary_search_import_and_shelves(tmp_path):
    db = Library(tmp_path / "library.sqlite3")
    assert db.search_assets("笑顔", completion=True)[0]["name"] == "smile"
    assert db.search_assets("/expr angry", completion=True)[0]["name"] == "angry"
    assert not db.search_assets("/expr angry")
    assert db.lookup_tags(["SMILE", "blue_eyes"])["smile"].category == "expression"
    assert db.lookup_tags(["blue_eyes"])["blue_eyes"].canonical_name == "blue eyes"
    category = db.save_category("漫画用", "#ffddff")
    item = db.save_asset(Asset(type="Character", name="A hero", category="character", favorite=1), (category,))
    db.mark_used(item)
    db.add_to_shelf("Cast", item)
    assert db.search_assets("/char", view="Recently Used")[0]["id"] == item
    assert db.search_assets(view="Favorites", shelf=db.shelves()[0]["id"])[0]["id"] == item
    assert db.asset_categories(item) == ["character", category]
    assert db.import_tags([["frown", "0", "42", "scowl", "しかめ面"]], "test.csv") == 1
    assert db.search_assets("scowl", completion=True)[0]["name"] == "frown"
    assert not db.search_assets("scowl")
    db.save_prompt(Prompt(title="frown"))
    assert [row["kind"] for row in db.search_all("frown")] == ["prompt"]
    tag_id = db.save_asset(Asset(name="frown", category="expression"), (category,))
    assert db.search_assets("しかめ面")[0]["id"] == tag_id
    assert db.asset_categories(tag_id) == ["expression", category]
    assert {row["kind"] for row in db.search_all("frown")} == {"asset", "prompt"}
    assert db.search_assets("x OR ' ( *") == []
    db.delete_asset(item)
    assert not db.search_assets("A hero")
    db.close()


def test_asset_migration_keeps_user_entries_and_filters_legacy_dictionary_tags(tmp_path, monkeypatch):
    path = tmp_path / "legacy-assets.sqlite3"
    with monkeypatch.context() as legacy:
        legacy.setattr("promptnote.library.MIGRATIONS", MIGRATIONS[:5])
        db = Library(path)
        db.import_tags([["catalog_tag", "0", "42"], ["shelved_tag", "0", "21"]],
                       "Danbooru / Tag Autocomplete (2025-01-03)", catalog_revision="old")
        db.import_tags([["csv_tag", "0", "10"]], "dictionary.csv")
        with db.connection:
            db._save_asset(Asset(name="My tag", category="expression", context="TAG"))
        db.mark_used(db.resource("Tag", "catalog_tag")["id"])
        db.add_to_shelf("My shelf", db.resource("Tag", "shelved_tag")["id"])
        db.close()

    db = Library(path)
    assert {row["name"] for row in db.search_assets()} == {"My tag", "shelved_tag"}
    assert db.search_assets("catalog_tag", completion=True)[0]["usage"] == 1
    assert db.search_assets("csv_tag", completion=True)[0]["name"] == "csv_tag"
    assert db.lookup_tags(["smile"])["smile"].category == "expression"
    db.close()
    with closing(sqlite3.connect(path)) as personal, closing(sqlite3.connect(dictionary_path_for(path))) as dictionary:
        assert {row[0] for row in personal.execute("SELECT name FROM assets")} == {"My tag", "shelved_tag"}
        assert "csv_tag" in {row[0] for row in dictionary.execute("SELECT name FROM assets")}
        assert not personal.execute("SELECT 1 FROM settings WHERE key LIKE 'danbooru_catalog_%'").fetchone()
        assert not dictionary.execute("SELECT 1 FROM sqlite_schema WHERE name='prompts'").fetchone()


def test_backup_and_refuse_future_schema(tmp_path):
    path = tmp_path / "library.sqlite3"
    db = Library(path)
    item = db.save_prompt(Prompt(title="Save me"), snapshot=True)
    db.import_tags([["sample_csv_tag", "0"]], "example.csv")
    db.set_prompt_thumbnail(item, b"thumbnail data")
    db.set_folder_thumbnail(("背景", "街"), b"folder image")
    db.set_folder_thumbnail(("人物", "街"), b"different folder image")
    copy = tmp_path / "backup.sqlite3"
    db.backup(copy)
    with pytest.raises(FileExistsError):
        db.backup(copy)
    db.close()
    backup = Library(copy)
    assert backup.get_prompt(item).title == "Save me"
    assert not backup.search_assets("sample_csv_tag", completion=True)
    assert backup.search_assets("smile", completion=True)
    assert backup.prompt_thumbnails([item]) == {item: b"thumbnail data"}
    assert backup.folder_thumbnails([("背景", "街"), ("人物", "街")]) == {
        ("背景", "街"): b"folder image", ("人物", "街"): b"different folder image",
    }
    backup.set_folder_thumbnail(("背景", "街"), None)
    assert backup.folder_thumbnails([("背景", "街"), ("人物", "街")]) == {("人物", "街"): b"different folder image"}
    backup.delete_prompt(item)
    assert backup.prompt_thumbnails([item]) == {}
    backup.close()
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError):
        Library(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT title FROM prompts").fetchone()[0] == "Save me"


def test_failed_migration_rolls_back(tmp_path, monkeypatch):
    from promptnote import library

    path = tmp_path / "rollback.sqlite3"
    db = Library(path)
    item = db.save_prompt(Prompt(title="Original", positive="smile"), snapshot=True)
    db.close()
    monkeypatch.setattr(library, "MIGRATIONS", (*library.MIGRATIONS, """
UPDATE prompts SET positive='changed';
SELECT * FROM nonexistent_table;
"""))
    with pytest.raises(sqlite3.OperationalError):
        Library(path)
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert connection.execute("SELECT positive FROM prompts WHERE id=?", (item,)).fetchone()[0] == "smile"


def test_markdown_round_trip():
    record = Prompt(title="Test", positive="smile\r\n~~~\r", negative="blurry,  \n")
    assert import_markdown(export_markdown(record)) == {
        "title": record.title, "positive": record.positive, "negative": record.negative,
    }
    assert import_markdown("# heading\n\nbody") == {"positive": "# heading\n\nbody"}


def test_danbooru_catalog_merges_spaced_tags_and_imports_once(tmp_path):
    db = Library(tmp_path / "catalog.sqlite3")
    curated = db.resource("Tag", "blue eyes")["id"]
    db.mark_used(curated)
    rows = [
        ["blue_eyes", "0", "50", "blueeyes"],
        ["looking_at_viewer", "0", "25", "pov_eye_contact"],
        ["#compass", "3", "10", ""],
        ["# header comment"],
    ]
    try:
        assert db.import_tags(rows, "Danbooru", catalog_revision="rev") == 3
        assert db.import_tags(rows, "Danbooru", catalog_revision="rev") == 0
        assert db.catalog_settings()["danbooru_catalog_revision"] == "rev"
        assert db.resource("Tag", "blue_eyes") is None
        asset = db.get_asset(curated)
        assert asset.translation == "青い目"
        assert asset.category == "eyes"
        assert asset.metadata["danbooru_post_count"] == 50
        assert db.lookup_tags(["blue_eyes"])["blue_eyes"].usage == 1
        assert db.lookup_tags(["looking at viewer"])["looking at viewer"].canonical_name == "looking_at_viewer"
        assert db.search_assets("pov eye contact", completion=True)[0]["name"] == "looking_at_viewer"
        assert not db.search_assets("pov eye contact")
        assert db.resource("Tag", "#compass")["category"] == "series-copyright"
        registered = db.save_asset(Asset(name="blue eyes", category="eyes"))
        assert curated < 0 < registered
        assert db.import_tags([["blue_eyes", "0", "90", "azure_eyes"]],
                              "Danbooru update", catalog_revision="rev2") == 1
        updated = db.get_asset(curated)
        assert updated.metadata["danbooru_post_count"] == 90
        assert updated.translation == "青い目"
        assert {"blueeyes", "azure_eyes"} <= {alias.strip() for alias in updated.alias.split(",")}
        assert db.search_assets("azure eyes", completion=True)[0]["id"] == curated
        assert db.search_assets("blue eyes", completion=True)[0]["id"] == registered
        assert [row["id"] for row in db.search_assets()] == [registered]
        assert db.catalog_settings()["danbooru_catalog_source"] == "Danbooru update"
        db.delete_asset(registered)
        assert db.lookup_tags(["blue_eyes"])["blue_eyes"].usage == 1
    finally:
        db.close()
