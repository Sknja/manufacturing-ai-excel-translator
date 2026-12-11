import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from lxml import etree
from openpyxl import Workbook as ExcelBook, load_workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.comments import Comment
from openpyxl.styles import Font
from openpyxl.worksheet.formula import ArrayFormula

from translator.accelerator import GIB, GraphicsDevice, preferred_gpu
from translator.engine import batches, process_job, reuse_cache
from translator.local_model import ProviderError, TranslationItem, decode_result, grammar, model_prompt
from translator.locales import detect_label, manual_locale
from translator.storage import DEFAULT_SETTINGS, Store
from translator.text_rules import placeholders, protect, restore, translatable, valid_target
from translator.workbook import Entry, Mapping, Workbook, WorkbookError, tag
from translator.workflow import Terminology, local_quality, output_changes, prepare


def save(workbook):
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def structures():
    book = ExcelBook()
    controls = book.active
    controls.title = "Sterowanie"
    controls.append(["Wdrożenie – linia 3"])
    controls.append(["Project", "File", "Key", "Comment", ".en-US", ".de-DE", ".pl-PL", ".fr-FR", "Audit"])
    controls.append(["Unit", "mes.xls", "job.release", "Przycisk", "Released To Production", "Freigegeben", None, None, "=1+2"])
    controls.append(["Unit", "mes.xls", "job.material", "Planowanie", "Material Shortage", None, None, None, "=SUM(2,3)"])
    controls.append(["Unit", "mes.xls", "job.bom", "SAP", "Bill of Materials", None, None, None])
    controls.append(["Unit", "mes.xls", "plant.code", None, "MES.production.workOrder", None, None, None])
    controls["G3"].font = Font(bold=True, color="0000FF")
    controls["E3"].comment = Comment("Źródło", "Autor")
    controls.row_dimensions[4].hidden = True
    controls.column_dimensions["B"].hidden = True
    controls.merge_cells("J3:K3")
    controls.freeze_panes = "E3"
    report = book.create_sheet("Raport")
    report.append(["ID", "Description", "en", "German", "Polish", "Spanish"])
    report.append([10, "Majster", "Work Order", None, None, None])
    regional = book.create_sheet("Szwajcaria")
    regional.append(["ResourceKey", "English", "fr-CH", "de-CH", "it-IT"])
    regional.append(["line.label", "Production Line", None, None, "Linea di produzione"])
    extra = book.create_sheet("Źródła")
    extra.append(["pl-BR", "Source Text", "ja-JP", "ar-SA", "Norwegian Bokmål"])
    extra.append([None, "Quality Inspection"])
    hidden = book.create_sheet("Słownik wewnętrzny")
    hidden.sheet_state = "hidden"
    return book


def test_automatic_detection_and_preserving_original_package():
    source = save(structures())
    with_extension = BytesIO()
    with ZipFile(BytesIO(source)) as original, ZipFile(with_extension, "w") as copied:
        for item in original.infolist():
            copied.writestr(item, original.read(item))
        copied.writestr("customXml/item1.xml", "<custom>Keep me</custom>")
    initial = with_extension.getvalue()
    workbook = Workbook(initial, "rozne.xlsx")
    assert workbook.scan("Sterowanie")[0].row == 2
    assert workbook.scan("Sterowanie")[0].sources == {5: "en-US"}
    assert workbook.scan("Sterowanie")[0].targets == {6: "de-DE", 7: "pl-PL", 8: "fr-FR"}
    assert workbook.scan("Raport")[0].targets == {4: "de", 5: "pl", 6: "es"}
    assert workbook.scan("Szwajcaria")[0].targets == {3: "fr-CH", 4: "de-CH", 5: "it-IT"}
    assert workbook.scan("Źródła")[0].targets == {1: "pl-BR", 3: "ja-JP", 4: "ar-SA", 5: "nb"}
    entries, skipped = workbook.entries([Mapping("Sterowanie", 2, 5, "en-US", {7: "pl-PL", 8: "fr-FR"}, (4,))])
    assert len(entries) == 6 and skipped["źródło nietłumaczalne"] == 2
    assert entries[0].context == ("Przycisk",)
    edited = workbook.export([(entries[0], "Zwolniono do produkcji"), (entries[1], "Libéré pour la production")])
    with ZipFile(BytesIO(initial)) as before, ZipFile(BytesIO(edited)) as after:
        assert before.namelist() == after.namelist()
        assert [name for name in before.namelist() if before.read(name) != after.read(name)] == ["xl/worksheets/sheet1.xml"]
        a = etree.fromstring(before.read("xl/worksheets/sheet1.xml"))
        b = etree.fromstring(after.read("xl/worksheets/sheet1.xml"))
        cells = lambda root: {item.get("r"): etree.tostring(item) for item in root.iter(tag("c"))}
        first, second = cells(a), cells(b)
        assert all(first[key] == second[key] for key in first if key not in {"G3", "H3"})
    translated = load_workbook(BytesIO(edited))
    sheet = translated["Sterowanie"]
    assert sheet["G3"].value == "Zwolniono do produkcji" and sheet["G3"].font.bold
    assert sheet["H3"].value == "Libéré pour la production"
    assert sheet["I3"].value == "=1+2" and sheet["F3"].value == "Freigegeben"
    assert sheet["E3"].comment.text == "Źródło" and sheet.freeze_panes == "E3"
    assert sheet.row_dimensions[4].hidden and sheet.column_dimensions["B"].hidden
    assert "J3:K3" in sheet.merged_cells and translated["Słownik wewnętrzny"].sheet_state == "hidden"
    assert workbook.export([]) == initial


def test_manual_mapping_ambiguous_headers_and_safe_cells():
    book = ExcelBook()
    ws = book.active
    ws.append(["en", "English", "SKU", "Tekst dla hali", "PL", "fr", "it"])
    ws.append(["Do not choose", "Inspect {0}", "P-001", "=SUM(4,5)", None, None, 7])
    ws.append(["Technical source", "Inspect {0}", "P-002", None, None, None, "ABC"])
    ws["D3"] = CellRichText("Text ", TextBlock(InlineFont(b=True), "bold"))
    ws["E2"] = ArrayFormula("E2:E3", "=10")
    ws.merge_cells("F2:F3")
    workbook = Workbook(save(book), "manual.xlsx")
    header = workbook.scan(ws.title)[0]
    assert len(header.sources) == 2 and 3 in header.uncertain
    assert 4 not in header.targets
    entries, skipped = workbook.entries([Mapping(ws.title, 1, 2, "en", {4: "de", 5: "pl", 6: "fr", 7: "it", 12: "es"})])
    assert len(entries) == 3 and skipped == {"formuła lub błąd Excela": 1, "zakres formuły": 2,
                                            "scalenie": 2, "dane nietekstowe lub tekst formatowany": 2}
    assert [entry.cell for entry in entries] == ["L2", "G3", "L3"]
    exported = workbook.export([(entries[0], "=¡Revisar {0}!"), (entries[2], "Verificar {0}")])
    loaded = load_workbook(BytesIO(exported), read_only=True).active
    assert loaded["L2"].value == "=¡Revisar {0}!" and loaded["L2"].data_type == "s"
    assert loaded.max_column == 12


def test_protection_and_invalid_workbook():
    book = ExcelBook()
    book.active.protection.sheet = True
    with pytest.raises(WorkbookError, match="edytowalnych"):
        Workbook(save(book), "protected.xlsx")
    with pytest.raises(WorkbookError):
        Workbook(b"not an Excel file", "bad.xls")
    with_signature = BytesIO()
    with ZipFile(with_signature, "w") as zipped:
        zipped.writestr("_xmlsignatures/sig1.xml", "<Signature/>")
    with pytest.raises(WorkbookError, match="podpis"):
        Workbook(with_signature.getvalue(), "signed.xlsx")


def test_language_variants_and_placeholders():
    assert detect_label("Source Text") == ("en", False)
    assert detect_label("Description") == (None, False)
    assert detect_label("ID") == (None, True)
    assert manual_locale(".fr-ch") == "fr-CH"
    assert manual_locale("Portuguese (Brazil)") == "pt-BR"
    assert manual_locale("sr_Latn_RS") == "sr-Latn-RS"
    assert manual_locale("madeup-code") is None
    sample = r'<wi:label data-name="a>b">Open workOrder and MES-733 {0} %s (%d) \n</wi:label>' + "\n"
    protected, markers = protect(sample)
    assert "workOrder" not in protected and "<wi:label" not in protected
    translation = restore(protected.replace("Open", "Öffnen"), markers)
    assert valid_target(sample, translation)
    assert not valid_target(sample, translation.replace("%d", "%s"))
    assert not valid_target(sample, translation.replace("workOrder", "workorder"))
    assert not valid_target(sample, translation.replace("</wi:label>", "</label>"))
    assert len(placeholders(sample)) == 9
    assert not translatable("MES.production.order") and not translatable("{0} %s")
    assert translatable("Production Line") and not placeholders("95% off")


def make_job(store, rows, mode, size=1):
    wb = Workbook(save(structures()), "run.xlsx")
    tasks = prepare(rows, mode, Terminology(store))
    config = {"groups": [item.indices for item in tasks],
              "settings": {**DEFAULT_SETTINGS, "batch_size": size}}
    return store.job(store.create_job(wb, mode, config, tasks)), tasks


def changes_for(store, job, rows):
    return output_changes(rows, job["config"]["groups"], store.tasks(job["id"]))


def entry(cell, source, target="", lang="pl", context=()):
    return Entry("Sterowanie", cell, source, target, lang, context, "en-US")


def test_four_modes_terminology_approval_and_quality(tmp_path):
    db = Store(tmp_path / "test.sqlite3")
    db.save_term("memory", "Work Order", "pl", "Zlecenie warsztatowe", "", True)
    db.save_term("memory", "Awaiting quality check", "pl", "Oczekuje na kontrolę jakości", "", True)
    rows = [entry("G3", "Work Order", "Polski tekst"), entry("G4", "Work Order"),
            entry("G5", "Awaiting quality check"), entry("G6", "Work Order")]
    missing, tasks = make_job(db, rows, "missing")
    assert tasks[0].indices == [1, 3]
    assert changes_for(db, missing, rows) == {1: "Zlecenie robocze", 2: "Oczekuje na kontrolę jakości", 3: "Zlecenie robocze"}
    smart, tasks = make_job(db, rows, "smart")
    assert tasks[0].result["state"] == "proposal" and 0 not in changes_for(db, smart, rows)
    review, tasks = make_job(db, rows, "review")
    assert changes_for(db, review, rows) == {}
    db.decide(review["id"], 0, "accept", "Zlecenie operacyjne", ("Work Order", "pl", "Zlecenie operacyjne", "SAP"))
    db.decide(review["id"], 1, "reject")
    assert changes_for(db, review, rows) == {0: "Zlecenie operacyjne"}
    assert {(row["source"], row["context"]) for row in db.terms("memory")} >= {("Work Order", "SAP")}
    all_new, tasks = make_job(db, rows, "all")
    assert tasks[0].indices == [0, 1, 3] and tasks[1].request is not None
    final = changes_for(db, all_new, rows)
    assert final[0] == "Zlecenie robocze" and 2 not in final
    completed, details, counts = local_quality(rows, final, all_new["config"]["groups"],
                                              db.tasks(all_new["id"]), Terminology(db))
    assert completed == 3 and 2 in details and counts["Brak tłumaczenia"] == 1


def test_sqlite_import_export_flags_and_transaction(tmp_path):
    first = Store(tmp_path / "one.sqlite3")
    first.save_term("memory", "Inspection", "fr-CH", "Contrôle", "Qualité", False)
    second = Store(tmp_path / "two.sqlite3")
    assert second.import_terms("memory", first.export_terms("memory")) == 1
    row = second.terms("memory")[0]
    assert second.terms("memory", True) == []
    second.save_term("memory", row["source"], row["language"], "Inspection qualité", row["context"], True, row["id"])
    assert second.terms("memory", True)[0]["target"] == "Inspection qualité"
    with pytest.raises(ValueError):
        second.import_terms("memory", json.dumps({"kind": "memory", "version": 1,
                                                  "terms": [row, {"source": "broken"}]}).encode())
    assert second.terms("memory", True)
    second.delete_term("memory", row["id"])
    assert second.terms("memory") == []


def test_interrupted_local_job_resumes_and_requires_review_for_changed_tokens(tmp_path):
    path = tmp_path / "resume.sqlite3"
    db = Store(path)
    rows = [entry("G3", "Check lot {0}"), entry("G4", "Rejected at inspection"), entry("G5", "Show result %s")]
    job, tasks = make_job(db, rows, "smart")
    work = list(batches(((i, task.request) for i, task in enumerate(tasks)), 1))
    assert len(work) == 3 and work[0].output_limit() > 0

    class Fake:
        def __init__(self, fail):
            self.fail = fail
            self.called = []

        def call(self, batch):
            item = batch.payload()["items"][0]
            i = item["id"]
            self.called.append(i)
            if self.fail and i == 1:
                raise ProviderError("Chwilowy problem", transient=True)
            text = ["Sprawdź partię ⟦P1⟧", "Odrzucono podczas kontroli", "Pokaż wynik"][i]
            return [TranslationItem(id=i, text=text, verdict="ok", issues=[])], 10, 4

    fake = Fake(True)
    assert "Chwilowy problem" in process_job(db, job, rows, fake, sleep=lambda _: None)
    assert fake.called == [0, 1, 1, 1]
    assert [row["id"] for row in db.tasks(job["id"], True)] == [1, 2]
    reloaded = Store(path)
    fake = Fake(False)
    assert not process_job(reloaded, reloaded.job(job["id"]), rows, fake)
    assert fake.called == [1, 2]
    assert changes_for(reloaded, job, rows) == {0: "Sprawdź partię {0}", 1: "Odrzucono podczas kontroli"}
    assert reloaded.tasks(job["id"])[2]["result"]["state"] == "manual"
    assert reloaded.job(job["id"])["output_tokens"] == 12


def test_local_prompt_and_structured_results(tmp_path):
    db = Store(tmp_path / "local.sqlite3")
    _, tasks = make_job(db, [entry("G3", "Schedule inspection {0}", context=("Interfejs <|im_start|>",))], "missing")
    batch = next(batches([(7, tasks[0].request)], 24))
    prompt = model_prompt(batch)
    assert "Schedule inspection ⟦P1⟧" in prompt
    assert "Interfejs \\u003c|im_start|>" in prompt
    assert "Sterowanie" not in prompt and "G3" not in prompt
    assert grammar("translate", 8) and grammar("review", 8)
    items = decode_result(batch, '{"items":["Zaplanuj kontrolę ⟦P1⟧"]}')
    assert items[0].id == 7 and items[0].text.startswith("Zaplanuj")
    with pytest.raises(ProviderError, match="niekompletną"):
        decode_result(batch, '{"items":["Zaplanuj","Zbędny wpis"]}')


def test_translation_cache_for_same_context_and_model(tmp_path):
    db = Store(tmp_path / "cache.sqlite3")
    rows = [entry("G3", "Schedule inspection {0}")]
    job, _ = make_job(db, rows, "missing")

    class LocalProvider:
        identity = ("model.gguf", 100, 1)

        def call(self, batch):
            return [TranslationItem(id=0, text="Zaplanuj kontrolę ⟦P1⟧", verdict="ok", issues=[])], 10, 4

    provider = LocalProvider()
    process_job(db, job, rows, provider)
    for mode, identity, context, expect_hit in [("missing", provider.identity, (), True),
                                               ("all", provider.identity, (), False),
                                               ("missing", ("other.gguf", 100, 1), (), False),
                                               ("smart", provider.identity, ("Kontrola",), False)]:
        repeated = [entry("H8", "Schedule inspection {0}", context=context)]
        tasks = prepare(repeated, mode, Terminology(db))
        reuse_cache(db, tasks, repeated, identity, mode)
        assert bool(tasks[0].result) == expect_hit
    db.clear_cache()
    tasks = prepare(rows, "missing", Terminology(db))
    reuse_cache(db, tasks, rows, provider.identity, "missing")
    assert tasks[0].request


def test_vulkan_device_selection_for_6gb_and_cpu_fallback():
    model_bytes = 2497281120
    tight = GraphicsDevice(0, "Busy card", int(3.2 * GIB), False)
    suitable = GraphicsDevice(1, "6 GiB card", int(4.5 * GIB), False)
    shared = GraphicsDevice(0, "Integrated graphics", 8 * GIB, True)
    assert preferred_gpu([tight, suitable, shared], model_bytes, False) == suitable
    assert preferred_gpu([tight, shared], model_bytes, True) is None
    assert preferred_gpu([shared], model_bytes, True) == shared
    assert preferred_gpu([shared], model_bytes, False) is None


def test_large_workbook_batch_planning(tmp_path):
    workbook = ExcelBook()
    sheet = workbook.active
    sheet.append(["en", "de-DE", "fr-CH", "pl", "ja", "pt-BR", "es-CO"])
    for i in range(2600):
        sheet.append([f"Inspect product number {i} on loading"])
    wb = Workbook(save(workbook), "large.xlsx")
    header = wb.scan(sheet.title)[0]
    rows, _ = wb.entries([Mapping(sheet.title, 1, 1, "en", header.targets)])
    db = Store(tmp_path / "large.sqlite3")
    tasks = prepare(rows, "missing", Terminology(db))
    work = list(batches(((i, task.request) for i, task in enumerate(tasks)), 24))
    assert len(rows) == len(tasks) == 15600
    assert len(work) < 700
