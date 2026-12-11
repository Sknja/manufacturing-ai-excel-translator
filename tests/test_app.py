from io import BytesIO
from pathlib import Path

from openpyxl import Workbook, load_workbook
from streamlit.testing.v1 import AppTest

from translator.local_model import TranslationItem
from translator.storage import Store


ROOT = Path(__file__).resolve().parents[1]


def button(app, label):
    return next(item for item in app.button if item.label == label)


def checkbox(app, prefix):
    return next(item for item in app.checkbox if item.label.startswith(prefix))


def fixture(source, target=None):
    book = Workbook()
    book.active.append(["Key", "Source Text", "pl", "Remark"])
    book.active.append(["mes.status", source, target, "Przycisk w MES"])
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def launch(tmp_path, monkeypatch, source, target=None):
    monkeypatch.setenv("MANUFACTURING_TRANSLATOR_DATA", str(tmp_path))
    app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=45).run()
    assert not app.exception
    app.file_uploader[0].upload("interfejs.xlsx", fixture(source, target)).run()
    next(item for item in app.button if item.label == "Analizuj plik").click().run()
    assert not app.exception
    return app


def approve_mapping(app):
    checkbox(app, "Sprawdziłem").check().run()
    button(app, "Przygotuj plan").click().run()
    assert not app.exception


def test_local_upload_plan_and_export(tmp_path, monkeypatch):
    app = launch(tmp_path, monkeypatch, "Work Order")
    assert button(app, "Przygotuj plan").disabled
    approve_mapping(app)
    assert not button(app, "Rozpocznij tłumaczenie").disabled
    button(app, "Rozpocznij tłumaczenie").click().run()
    assert not app.exception
    button(app, "Przygotuj kopię Excel").click().run()
    assert not app.exception
    assert any(element.proto.label == "Pobierz kopię Excel" for element in app.get("download_button"))
    copied = load_workbook(BytesIO(app.session_state["exported"][2]))
    assert copied.active["C2"].value == "Zlecenie robocze"


def test_local_model_review_and_history(tmp_path, monkeypatch):
    gguf = tmp_path / "test.gguf"
    gguf.write_bytes(b"GGUF")
    Store(tmp_path / "translator.sqlite3").save_settings(str(gguf), 2, 24)
    calls = []

    class LocalProvider:
        def __init__(self, path, threads, device):
            assert (path, threads, device) == (gguf, 2, "auto")

        def call(self, batch):
            calls.append(batch.payload())
            item = calls[-1]["items"][0]
            return [TranslationItem(id=item["id"], text="Zakończono poprawki ⟦P1⟧", verdict="revise",
                                    issues=["wrong_language"])], 10, 5

    monkeypatch.setattr("translator.local_model.LocalProvider", LocalProvider)
    app = launch(tmp_path, monkeypatch, "Rework completed {0}", "Wrong label")
    app.selectbox(key="mode").set_value("smart").run()
    approve_mapping(app)
    assert not button(app, "Rozpocznij tłumaczenie").disabled and calls == []
    button(app, "Rozpocznij tłumaczenie").click().run()
    assert not app.exception and len(calls) == 1
    assert calls[0]["items"][0]["current"] == "Wrong label"
    assert calls[0]["items"][0]["context"] == []
    button(app, "Przejdź do weryfikacji").click().run()
    assert not app.exception
    assert app.text_area[0].value == "Zakończono poprawki {0}"
    checkbox(app, "Zapisz zatwierdzone").check()
    button(app, "Zatwierdź").click().run()
    assert not app.exception
    app.radio(key="navigation").set_value("Historia").run()
    assert not app.exception
    button(app, "Otwórz zadanie").click().run()
    assert not app.exception
    button(app, "Przygotuj kopię Excel").click().run()
    copied = load_workbook(BytesIO(app.session_state["exported"][2]))
    assert copied.active["C2"].value == "Zakończono poprawki {0}"
    app.radio(key="navigation").set_value("Pamięć tłumaczeń").run()
    assert not app.exception
    assert app.dataframe[0].value.loc[0, "Tłumaczenie"] == "Zakończono poprawki {0}"


def test_overwrite_requires_confirmation_and_settings_show_cpu_defaults(tmp_path, monkeypatch):
    app = launch(tmp_path, monkeypatch, "Work Order", "Własny tekst")
    app.selectbox(key="mode").set_value("all").run()
    checkbox(app, "Sprawdziłem").check().run()
    assert button(app, "Przygotuj plan").disabled
    checkbox(app, "Zgadzam się na zastąpienie").check().run()
    assert not button(app, "Przygotuj plan").disabled
    app.radio(key="navigation").set_value("Ustawienia").run()
    assert not app.exception
    settings = {widget.label: widget.value for widget in app.number_input}
    assert settings["Wątki CPU"] == 0
    assert settings["Maks. pozycji w partii"] == 24
