from functools import cache
from importlib.resources import files
import json

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QTranslator

from .custom_lint import CUSTOM_RULE_PREFIX


DEFAULT_LANGUAGE = "ja"
LANGUAGES = (("日本語", "ja"), ("English", "en"))


def preferred_language(settings):
    language = settings.get("ui_language", DEFAULT_LANGUAGE)
    return language if language in ("ja", "en") else DEFAULT_LANGUAGE


def set_ui_language(app, language):
    current = getattr(app, "_qt_locale_translator", None)
    if current is not None:
        app.removeTranslator(current)
        current.deleteLater()
        app._qt_locale_translator = None
    app.setProperty("promptnote_language", language)
    if language == "ja":
        translator = QTranslator(app)
        path = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
        if translator.load("qtbase_ja", path):
            app.installTranslator(translator)
            app._qt_locale_translator = translator
        else:
            translator.deleteLater()


@cache
def _japanese():
    resource = files("promptnote").joinpath("resources", "i18n", "ja.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def tr(source: str, /, **values) -> str:
    app = QCoreApplication.instance()
    japanese = app is not None and app.property("promptnote_language") == "ja"
    label = _japanese().get(source, source) if japanese else source
    return label.format(**values) if values else label


def translated_detail(message):
    kind, separator, runtime = message.partition(" may be inactive in ")
    if separator and runtime.endswith("."):
        return tr("{kind} may be inactive in {runtime}.", kind=tr(kind), runtime=tr(runtime[:-1]))
    for prefix in ("Circular variable reference", "Undefined variable", "Wildcard not found",
                   "Circular wildcard reference", "Wildcard has no values"):
        leader = prefix + ": "
        if message.startswith(leader):
            return tr(leader + "{value}", value=message[len(leader):])
    return tr(message)


def translated_diagnostic(finding):
    return finding.message if finding.rule_id.startswith(CUSTOM_RULE_PREFIX) else translated_detail(finding.message)


def file_filters(*filters: str) -> str:
    return ";;".join(tr(item) for item in filters)
