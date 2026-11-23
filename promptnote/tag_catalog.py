import csv
import gzip
from importlib.resources import files

from .library import Library


DANBOORU_REVISION = "7073053d0a67c98331abf3c78a93f08c5e86405c"
DANBOORU_SOURCE = "Danbooru / HDiffusion (2026-11-22)"


def import_danbooru(library: Library) -> int:
    archive = files("promptnote").joinpath("resources", "tags", "danbooru.csv.gz")
    with archive.open("rb") as source, gzip.open(source, "rt", encoding="utf-8-sig", newline="") as tags:
        return library.import_tags(csv.reader(tags), DANBOORU_SOURCE, catalog_revision=DANBOORU_REVISION)
