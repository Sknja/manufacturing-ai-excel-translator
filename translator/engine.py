import math
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from threading import Event, Thread

from .local_model import ISSUES, MODEL_ORIGIN, ProviderError, cache_key
from .storage import json_text
from .text_rules import protect, restore, valid_target
from .workflow import glossary_mismatches, result, term_key, unexpected_script


def estimate_tokens(value):
    # A cheap heuristic for scheduling. The native tokenizer verifies the actual context size.
    return max(1, math.ceil(len(value.encode("utf-8")) / 3))


@dataclass(frozen=True)
class Batch:
    locale: str
    name: str
    operation: str
    requests: tuple

    def payload(self):
        items = []
        for task_id, request in self.requests:
            item = {key: value for key, value in request.items()
                    if key not in {"target_locale", "target_name", "operation"}}
            items.append(dict(item, id=task_id))
        return {"target_locale": self.locale, "target_name": self.name, "operation": self.operation, "items": items}

    def output_estimate(self):
        allowance = 45 if self.operation == "review" else 8
        return 12 + sum(allowance + math.ceil(estimate_tokens(req["source"]) * 1.65) for _, req in self.requests)

    def output_limit(self):
        return max(192, min(6000, self.output_estimate() * 2))


def batches(records, batch_size):
    grouped = defaultdict(list)
    for task_id, request in records:
        if request:
            grouped[(request["target_locale"], request["target_name"], request["operation"])].append((task_id, request))
    for info, items in grouped.items():
        pending, tokens = [], 0
        for task_id, request in items:
            weight = estimate_tokens(json_text(request)) + estimate_tokens(request["source"])
            if pending and (len(pending) >= batch_size or tokens + weight > 5300):
                yield Batch(*info, tuple(pending))
                pending, tokens = [], 0
            pending.append((task_id, request))
            tokens += weight
        if pending:
            yield Batch(*info, tuple(pending))


def reuse_cache(store, tasks, entries, identity, mode):
    if not identity or mode not in {"missing", "smart"}:
        return
    ready = [(task, cache_key(task.request, identity)) for task in tasks
             if task.request and task.request["operation"] == "translate"]
    hits = store.cached([key for _, key in ready])
    for task, key in ready:
        value = hits.get(key)
        if value and valid_target(entries[task.indices[0]].source, value):
            task.request = None
            task.result = result("auto", value, origin="Wynik zapisany lokalnie")


def call_with_retry(provider, batch, sleep):
    for attempt in range(3):
        try:
            return provider.call(batch)
        except ProviderError as error:
            if not error.transient or attempt == 2:
                raise
            sleep(2 ** attempt)


def interpret(item, entry, request, mode):
    operation = request["operation"]
    issues = [ISSUES[code] for code in item.issues if code in ISSUES]
    if mode == "review" and operation == "translate":
        issues.append("Brak tłumaczenia")
    if operation == "review" and item.verdict == "ok" and not item.text and not issues:
        if not valid_target(entry.source, entry.target):
            return result("manual", issues=["Istniejące tłumaczenie ma niezgodne znaczniki."], origin=MODEL_ORIGIN)
        if unexpected_script(entry.target, entry.language) or term_key(entry.source) == term_key(entry.target):
            return result("manual", issues=["Sprawdź język istniejącego tłumaczenia."], origin=MODEL_ORIGIN)
        return result("pass", origin=MODEL_ORIGIN)
    if not item.text.strip():
        return result("manual", issues=issues or ["Model lokalny nie znalazł pewnego tłumaczenia."], origin=MODEL_ORIGIN)
    try:
        value = restore(item.text, protect(entry.source)[1])
    except ValueError:
        value = ""
    if not valid_target(entry.source, value):
        return result("manual", issues=[*issues, "Propozycja modelu nie zachowała treści technicznej."], origin=MODEL_ORIGIN)
    if term_key(entry.source) == term_key(value) and len(entry.source.split()) > 1:
        issues.append("Propozycja identyczna ze źródłem angielskim")
    if unexpected_script(value, entry.language):
        issues.append("Pismo w propozycji nie pasuje do języka docelowego")
    if glossary_mismatches(value, (term["preferred"] for term in request["glossary"])):
        issues.append("Sprawdź odmianę lub użycie terminu z glosariusza w propozycji")
    if item.verdict == "uncertain":
        issues.append("Model oznaczył propozycję jako niepewną")
    if mode == "review" or operation == "review" or item.verdict != "ok" or issues:
        return result("proposal", value, issues or ["Korekta zaproponowana przez model lokalny."], MODEL_ORIGIN)
    return result("auto", value, origin=MODEL_ORIGIN)


def process_job(store, job, entries, provider, progress=lambda *_: None, sleep=time.sleep, batch_size=None):
    lease = store.claim(job["id"])
    if not lease:
        return "Zadanie jest już przetwarzane."
    state, message = "interrupted", "Przetwarzanie przerwano. Zapisane partie można wznowić."
    groups = job["config"]["groups"]
    done = 0
    heartbeat = Event()
    identity = getattr(provider, "identity", None)
    pending = []

    def renew_lease():
        while not heartbeat.wait(24):
            try:
                store.renew(job["id"], lease)
            except sqlite3.OperationalError:
                # Another database update can hold the write lock during this renewal.
                continue

    worker = Thread(target=renew_lease, daemon=True)
    worker.start()

    def process(batch):
        nonlocal done
        try:
            items, input_tokens, output_tokens = call_with_retry(provider, batch, sleep)
        except ProviderError as error:
            if not error.split:
                raise
            if len(batch.requests) > 1:
                half = len(batch.requests) // 2
                for part in (batch.requests[:half], batch.requests[half:]):
                    process(Batch(batch.locale, batch.name, batch.operation, part))
                return
            items, input_tokens, output_tokens = [], 0, 0
        ids = Counter(item.id for item in items)
        returned = {item.id: item for item in items if ids[item.id] == 1}
        results, cache_rows = {}, []
        for task_id, request in batch.requests:
            item = returned.get(task_id)
            entry = entries[groups[task_id][0]]
            outcome = (interpret(item, entry, request, job["mode"]) if item else
                       result("manual", issues=["Brak jednoznacznego wyniku modelu dla tej pozycji."], origin=MODEL_ORIGIN))
            results[task_id] = outcome
            if outcome["state"] == "auto" and identity and request["operation"] == "translate":
                cache_rows.append((cache_key(request, identity), outcome["value"]))
        store.checkpoint(job["id"], lease, results, input_tokens, output_tokens, cache_rows)
        done += len(results)
        progress(done, len(pending))

    try:
        pending = store.tasks(job["id"], pending_only=True)
        size = batch_size or job["config"]["settings"]["batch_size"]
        for batch in batches(((row["id"], row["request"]) for row in pending), size):
            process(batch)
        state, message = "complete", ""
    except ProviderError as error:
        message = str(error)
    finally:
        heartbeat.set()
        worker.join(timeout=1)
        store.finish(job["id"], lease, state, message)
    if identity:
        store.prune_cache()
    return message
