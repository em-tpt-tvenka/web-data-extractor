"""LLM review sentiment (app/sentiment): normalization, batching/validation,
and the job pipeline -- with a scripted fake LLM provider and an in-memory
repository, so no MongoDB, Redis or network is needed."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re

import pytest

from app.core.config import settings
from app.reporting.llm.base import BaseLLMProvider, LLMError
from app.sentiment import sources
from app.sentiment.llm_batch import BatchClassifier, RateLimiter, parse_results
from app.sentiment.service import SentimentService, product_stats


# ── fakes ────────────────────────────────────────────────────────────────

class FakeProvider(BaseLLMProvider):
    """Labels by keyword. ``fail`` = raise LLMError on every call;
    ``drop`` = indices to leave out of the first response."""

    name = "fake"
    model = "fake-1"

    def __init__(self, *, fail: bool = False, drop: set[int] | None = None) -> None:
        self.fail, self.drop, self.calls, self.prompts = fail, set(drop or ()), 0, []

    async def generate_structured(self, prompt, response_schema):
        self.calls += 1
        self.prompts.append(prompt)
        if self.fail:
            raise LLMError("HTTP 429: quota")
        if "summarise customer feedback" in prompt:
            return {"summary": "Customers like the battery.", "top_positives": ["battery"],
                    "top_negatives": [], "insights": ["Keep battery messaging."]}
        items = [json.loads(line) for line in prompt.split("Items:\n", 1)[1].splitlines() if line.startswith("{")]
        out = []
        for it in items:
            if self.calls == 1 and it["i"] in self.drop:
                continue
            t = it["t"].lower()
            s = "mixed" if "but" in t else "negative" if re.search(r"bad|worst|broke", t) else "positive"
            out.append({"i": it["i"], "s": s, "c": 0.9, "p": ["battery life"] if s != "negative" else [],
                        "n": ["heating"] if s != "positive" else [],
                        "a": [{"aspect": "Battery", "sentiment": "positive"}]})
        return {"results": out}


class FakeRepo:
    def __init__(self, docs: dict[str, list[dict]], job: dict | None) -> None:
        self.docs, self.job, self.results, self.jobs, self.summaries = docs, job, {}, {}, {}

    async def ensure_indexes(self): ...

    async def get_scrape_job(self, job_id):
        return self.job

    async def get_job(self, job_id):
        return self.jobs.get(job_id)

    async def start_job(self, job_id, *, platform, collections, continuation, force):
        j = self.jobs.setdefault(job_id, {"_id": job_id, "attempts": 0, "history": []})
        j.update(status="processing", platform=platform, collections=collections)
        if not continuation:
            j.update(force=force, cursor={"collection": collections[0] if collections else None, "last_id": None},
                     counts={}, llm={})
            j["attempts"] += 1
        return dict(j)

    async def update_job(self, job_id, *, set_fields=None, inc=None, history=None):
        j = self.jobs[job_id]
        j.update(set_fields or {})
        for k, v in (inc or {}).items():
            group, key = k.split(".")
            j.setdefault(group, {})
            j[group][key] = j[group].get(key, 0) + v
        if history:
            j["history"].append(history)

    async def source_page(self, collection, job_id, after_id, limit, projection):
        rows = sorted((d for d in self.docs.get(collection, []) if d.get("last_collection_run_id") == job_id),
                      key=lambda d: d["_id"])
        return [d for d in rows if after_id is None or d["_id"] > after_id][:limit]

    async def existing(self, ids):
        return {i: self.results[i] for i in ids if i in self.results}

    async def cached_by_hash(self, hashes):
        out = {}
        for r in self.results.values():
            if r.get("input_hash") in hashes and r.get("status") == "ok" and r.get("method") == "llm":
                out.setdefault(r["input_hash"], r)
        return out

    async def upsert_results(self, rows, previous):
        for row in rows:
            row = dict(row)
            inc = row.pop("_inc_attempts", 0)
            cur = self.results.setdefault(row["_id"], {})
            prev_hash, prev_status = cur.get("input_hash"), cur.get("status")
            if prev_status == "ok" and prev_hash and prev_hash != row.get("input_hash"):
                cur.setdefault("history", []).append({"sentiment": cur.get("sentiment")})
            cur.update(row)
            cur["attempts"] = cur.get("attempts", 0) + inc
        return len(rows)

    async def touched_products(self, job_id):
        return sorted({r["product_key"] for r in self.results.values()
                       if r.get("last_job_id") == job_id and r.get("product_key")})

    async def product_results(self, key):
        return [r for r in self.results.values() if r.get("product_key") == key and r.get("status") == "ok"]

    async def get_product_summary(self, key):
        return self.summaries.get(key)

    async def upsert_product_summary(self, doc):
        self.summaries[doc["_id"]] = doc


@contextlib.asynccontextmanager
async def no_lock(job_id, ttl):
    yield True


def review(i, text, rating=5, job="job-1", product="P1"):
    return {"_id": f"amazon:{product}:review:R{i}", "platform": "amazon", "product_id": product,
            "review_id": f"R{i}", "review_text": text, "title": None, "rating": rating,
            "tenant_id": "t", "project_id": "p", "last_collection_run_id": job}


def make_service(repo, provider, batch_size=25):
    clf = BatchClassifier([provider], RateLimiter(rpm=10_000, use_redis=False), batch_size=batch_size, concurrency=4)
    return SentimentService(repo, clf, lock=no_lock)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setattr(settings, "sentiment_page_size", 500)
    monkeypatch.setattr(settings, "sentiment_max_text_chars", 1200)
    monkeypatch.setattr(settings, "sentiment_product_summary_enabled", True)
    monkeypatch.setattr(settings, "sentiment_task_budget_seconds", 480)
    monkeypatch.setattr(settings, "sentiment_max_attempts", 5)


# ── sources ──────────────────────────────────────────────────────────────

def test_rating_normalization():
    assert sources.normalize_rating(4) == (4.0, "4/5", 0.8)
    assert sources.normalize_rating("8") == (8.0, "8/10", 0.8)
    assert sources.normalize_rating(90) == (90.0, "90/100", 0.9)
    for bad in (None, "", "abc", 0, -1, 1000, float("nan")):
        assert sources.normalize_rating(bad) == (None, None, None)


def test_normalize_combines_title_and_truncates_keeping_both_ends():
    spec = sources.spec_for("reviews")
    doc = {**review(1, "x" * 2000 + " FINAL VERDICT"), "title": "Great <b>phone</b>"}
    inp = sources.normalize(doc, spec, 300)
    assert inp.text.startswith("Great phone. xxx")
    assert inp.text.endswith("FINAL VERDICT") and len(inp.text) <= 300
    assert inp.rating_display == "5/5" and inp.product_key == "amazon:P1"


def test_title_repeated_in_body_is_not_duplicated():
    assert sources.combine(["Great", "Great phone overall"]) == "Great phone overall"
    assert sources.combine(["Bad", "Battery died"]) == "Bad. Battery died"


def test_hash_changes_only_with_text_or_rating():
    spec = sources.spec_for("reviews")
    a = sources.normalize(review(1, "Nice phone"), spec, 1200)
    b = sources.normalize(review(2, "  nice   PHONE "), spec, 1200)
    c = sources.normalize(review(1, "Nice phone", rating=2), spec, 1200)
    assert a.input_hash == b.input_hash != c.input_hash


def test_triage_rules():
    spec = sources.spec_for("reviews")
    assert sources.triage(sources.normalize(review(1, "", rating=None), spec, 1200))["method"] == "empty"
    r = sources.triage(sources.normalize(review(1, "...", rating=1), spec, 1200))
    assert r == {"sentiment": "negative", "method": "rating_only", "confidence": None}
    assert sources.triage(sources.normalize(review(1, "👍", rating=None), spec, 1200)) is None  # emoji -> LLM
    assert sources.triage(sources.normalize(review(1, "बहुत अच्छा", rating=None), spec, 1200)) is None


def test_social_comment_mapping_and_platform_collections():
    spec = sources.spec_for("instagram_comments")
    inp = sources.normalize({"_id": "instagram:P:C1", "platform": "instagram", "post_id": "P",
                             "comment_id": "C1", "text": "love it"}, spec, 1200)
    assert (inp.parent_id, inp.rating_norm, inp.product_key) == ("P", None, None)
    assert sources.collections_for_platform("amazon") == ["reviews", "youtube_comments"]
    assert sources.collections_for_platform("twitter") == ["twitter_comments"]
    assert sources.collections_for_platform("google_news") == []


# ── llm batch ────────────────────────────────────────────────────────────

def test_parse_results_drops_invalid_entries():
    raw = {"results": [
        {"i": 0, "s": "positive", "c": 3, "p": ["a", "A", "b", "c", "d"], "a": [{"aspect": "X", "sentiment": "bad"}]},
        {"i": 0, "s": "negative"},          # duplicate index
        {"i": 1, "s": "great"},             # unknown label
        {"i": 7, "s": "neutral"},           # out of range
        {"i": "2", "s": "neutral"},
    ]}
    out = parse_results(raw, 3)
    assert sorted(out) == [0, 2]
    assert out[0]["confidence"] == 1.0 and out[0]["positives"] == ["a", "b", "c"] and out[0]["aspects"] == []
    assert parse_results("not json", 3) == {}


def test_classifier_batches_and_resends_only_missing_items():
    spec = sources.spec_for("reviews")
    items = [sources.normalize(review(i, f"good {i}"), spec, 1200) for i in range(10)]
    provider = FakeProvider(drop={2, 5})
    out = asyncio.run(BatchClassifier([provider], RateLimiter(rpm=10_000, use_redis=False), batch_size=10)
                      .classify(items))
    assert len(out.results) == 10 and not out.errors
    assert provider.calls == 2  # one batch + one re-send of the 2 missing items
    assert provider.prompts[1].split("Items:\n", 1)[1].count('"i":') == 2


def test_classifier_falls_back_to_next_provider():
    spec = sources.spec_for("reviews")
    items = [sources.normalize(review(1, "good"), spec, 1200)]
    primary, backup = FakeProvider(fail=True), FakeProvider()
    backup.name = "backup"
    out = asyncio.run(BatchClassifier([primary, backup], RateLimiter(rpm=10_000, use_redis=False)).classify(items))
    assert out.results[items[0].source_id]["provider"] == "backup" and not out.exhausted


# ── pipeline ─────────────────────────────────────────────────────────────

def test_job_end_to_end_then_rerun_is_free():
    docs = {"reviews": [review(1, "Battery is good"), review(2, "Worst phone, broke", rating=1),
                        review(3, "Good but heats", rating=4), review(4, "", rating=5),
                        review(5, "Battery is good"),                 # duplicate text -> one LLM answer
                        review(6, "other job", job="job-2")]}
    repo, provider = FakeRepo(docs, {"job_id": "job-1", "platform": "amazon"}), FakeProvider()
    svc = make_service(repo, provider)

    assert asyncio.run(svc.process_job("job-1")) == {"status": "completed", "continue": False}
    r = repo.results
    assert "amazon:P1:review:R6" not in r                              # other job untouched
    assert r["amazon:P1:review:R1"]["sentiment"] == "positive" and r["amazon:P1:review:R1"]["method"] == "llm"
    assert r["amazon:P1:review:R5"]["method"] == "cache"
    assert r["amazon:P1:review:R2"]["sentiment"] == "negative"
    assert r["amazon:P1:review:R3"]["sentiment"] == "mixed"
    assert r["amazon:P1:review:R4"]["method"] == "rating_only"
    counts = repo.jobs["job-1"]["counts"]
    assert counts == {"selected": 5, "rule_based": 1, "cache_hits": 1, "llm_ok": 3}
    summary = repo.summaries["amazon:P1"]
    assert summary["llm_status"] == "ok" and summary["counts"]["positive"] == 3
    calls_after_first = provider.calls

    asyncio.run(svc.process_job("job-1"))
    assert provider.calls == calls_after_first                         # nothing new: no LLM call
    assert repo.jobs["job-1"]["counts"]["unchanged"] == 5


def test_changed_review_is_reprocessed_with_history():
    docs = {"reviews": [review(1, "Battery is good"), review(2, "Nice screen")]}
    repo, provider = FakeRepo(docs, {"job_id": "job-1", "platform": "amazon"}), FakeProvider()
    svc = make_service(repo, provider)
    asyncio.run(svc.process_job("job-1"))
    docs["reviews"][0]["review_text"] = "Phone broke after a week"
    docs["reviews"][0]["rating"] = 1
    asyncio.run(svc.process_job("job-1"))
    r1 = repo.results["amazon:P1:review:R1"]
    assert r1["sentiment"] == "negative" and r1["history"] == [{"sentiment": "positive"}]
    assert repo.jobs["job-1"]["counts"]["unchanged"] == 1


def test_provider_outage_leaves_items_for_retry():
    docs = {"reviews": [review(i, f"good {i}") for i in range(3)]}
    repo = FakeRepo(docs, {"job_id": "job-1", "platform": "amazon"})
    result = asyncio.run(make_service(repo, FakeProvider(fail=True)).process_job("job-1"))
    assert result["status"] == "failed"
    assert repo.jobs["job-1"]["next_retry_at"] is not None
    assert repo.results == {}                                          # nothing half-written

    asyncio.run(make_service(repo, FakeProvider()).process_job("job-1"))
    assert repo.jobs["job-1"]["status"] == "completed" and len(repo.results) == 3


def test_time_budget_continues_from_cursor(monkeypatch):
    monkeypatch.setattr(settings, "sentiment_page_size", 2)
    docs = {"reviews": [review(i, f"good {i}") for i in range(5)]}
    repo, provider = FakeRepo(docs, {"job_id": "job-1", "platform": "amazon"}), FakeProvider()
    ticks = iter(range(0, 10_000, 1000))
    svc = SentimentService(repo, BatchClassifier([provider], RateLimiter(rpm=10_000, use_redis=False)),
                           lock=no_lock, clock=lambda: next(ticks))
    first = asyncio.run(svc.process_job("job-1", budget_seconds=1))
    assert first["continue"] and len(repo.results) == 2
    while (res := asyncio.run(svc.process_job("job-1", continuation=True, budget_seconds=1)))["continue"]:
        pass
    # 3 pages -> 3 review batches, + 1 product-summary call at the end
    assert res["status"] == "completed" and len(repo.results) == 5 and provider.calls == 4


def test_no_provider_configured_fails_without_retry():
    repo = FakeRepo({"reviews": [review(1, "good")]}, {"job_id": "job-1", "platform": "amazon"})
    svc = SentimentService(repo, BatchClassifier([], RateLimiter(use_redis=False)), lock=no_lock)
    assert asyncio.run(svc.process_job("job-1"))["status"] == "failed"
    assert repo.jobs["job-1"]["next_retry_at"] is None


def test_missing_scrape_job_is_skipped():
    repo = FakeRepo({}, None)
    assert asyncio.run(make_service(repo, FakeProvider()).process_job("nope"))["status"] == "skipped"


def test_product_stats_net_sentiment():
    rows = [{"sentiment": "positive", "positives": ["Battery"]}, {"sentiment": "positive", "positives": ["battery"]},
            {"sentiment": "negative", "negatives": ["heat"]}, {"sentiment": "unclassified"}]
    s = product_stats(rows)
    assert s["classified"] == 3 and s["net_sentiment"] == 33.3
    assert s["top_positive_points"] == [{"point": "battery", "count": 2}]


def test_enqueue_is_noop_when_disabled(monkeypatch):
    from app.sentiment import dispatch

    monkeypatch.setattr(settings, "sentiment_llm_enabled", False)
    assert dispatch.enqueue("job-1") is False
