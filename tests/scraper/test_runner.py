"""run_scrape end to end against MemoryJobStore, with mocked sources and no real network."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from app.scraper import runner, utils
from app.scraper.config import SCRAPER_CONFIG
from app.scraper.dedup import prepare_rows
from app.scraper.runner import Source, run_forever, run_scrape
from app.scraper.types import ScraperResult
from app.store.base import JobQuery
from app.store.memory import MemoryJobStore

from .conftest import iso_ago, make_job
from .test_sources import remoteok_payload


def fake_source(name: str, jobs: list[dict], error: str | None = None, timeout_ms: int = 0) -> Source:
    async def fn(client: httpx.AsyncClient) -> ScraperResult:
        return ScraperResult(source=name, jobs=[dict(j) for j in jobs], duration_ms=7, error=error)

    return Source(name, fn, timeout_ms)


def raising_source(name: str) -> Source:
    async def fn(client: httpx.AsyncClient) -> ScraperResult:
        raise RuntimeError("boom")

    return Source(name, fn, 0)


@pytest.fixture(autouse=True)
def _reset_loop_state(monkeypatch):
    monkeypatch.setattr(runner, "_tick_count", 0)
    for state in (runner._running, runner._error_counts, runner._last_attempt_tick):
        state.clear()


@pytest.fixture
def two_sources(monkeypatch):
    alpha = fake_source(
        "alpha",
        [
            make_job("Backend Engineer", "Acme", "Austin, TX"),
            make_job("Data Scientist", "Acme", "Toronto, ON"),
            make_job("Account Executive", "Acme", "Austin, TX"),  # dropped by the safety-net filter
        ],
    )
    beta = fake_source("beta", [make_job("QA Engineer", "Globex", "Remote")])
    monkeypatch.setattr(runner, "SOURCES", [alpha, beta])


async def test_jobs_land_in_store_and_second_run_skips_them(two_sources):
    store = MemoryJobStore()

    first = await run_scrape(store)

    assert [{k: v for k, v in s.items() if k != "duration_ms"} for s in first] == [
        {"name": "alpha", "fetched": 3, "inserted": 2, "skipped": 0, "error": None},
        {"name": "beta", "fetched": 1, "inserted": 1, "skipped": 0, "error": None},
    ]
    assert all(isinstance(s["duration_ms"], int) and s["duration_ms"] >= 0 for s in first)
    assert set(first[0]) == {"name", "fetched", "inserted", "skipped", "duration_ms", "error"}
    assert await store.count_jobs() == 3
    rows, total = await store.query_jobs(JobQuery())
    assert total == 3
    assert sorted(r["title"] for r in rows) == ["Backend Engineer", "Data Scientist", "QA Engineer"]
    assert all(r["dedup_hash"] and r["id"] and r["is_active"] for r in rows)

    second = await run_scrape(store)

    assert [(s["name"], s["inserted"], s["skipped"]) for s in second] == [("alpha", 0, 2), ("beta", 0, 1)]
    assert await store.count_jobs() == 3


async def test_ingestion_is_logged_through_the_store(two_sources):
    store = MemoryJobStore()

    await run_scrape(store)
    await run_scrape(store)

    entries = [{k: e[k] for k in ("source", "jobs_fetched", "jobs_inserted", "jobs_skipped", "error")} for e in store.ingestion_log]
    assert sorted(entries, key=lambda e: (e["source"], -e["jobs_inserted"])) == [
        {"source": "alpha", "jobs_fetched": 3, "jobs_inserted": 2, "jobs_skipped": 0, "error": None},
        {"source": "alpha", "jobs_fetched": 3, "jobs_inserted": 0, "jobs_skipped": 2, "error": None},
        {"source": "beta", "jobs_fetched": 1, "jobs_inserted": 1, "jobs_skipped": 0, "error": None},
        {"source": "beta", "jobs_fetched": 1, "jobs_inserted": 0, "jobs_skipped": 1, "error": None},
    ]


async def test_a_failing_source_does_not_stop_the_others(monkeypatch):
    monkeypatch.setattr(
        runner,
        "SOURCES",
        [
            raising_source("explodes"),
            fake_source("partial", [make_job("iOS Developer", "Initech", "NYC")], error="page 2 failed"),
            fake_source("healthy", [make_job("QA Engineer", "Globex", "Remote")]),
        ],
    )
    store = MemoryJobStore()

    logs = {s["name"]: s for s in await run_scrape(store)}

    assert logs["explodes"]["error"] == "boom" and logs["explodes"]["fetched"] == 0 and logs["explodes"]["inserted"] == 0
    assert logs["partial"]["error"] == "page 2 failed" and logs["partial"]["inserted"] == 1  # partial results are still stored
    assert logs["healthy"]["error"] is None and logs["healthy"]["inserted"] == 1
    assert await store.count_jobs() == 2
    assert {e["source"]: e["error"] for e in store.ingestion_log} == {"explodes": "boom", "partial": "page 2 failed", "healthy": None}


async def test_a_source_that_exceeds_its_timeout_is_reported(monkeypatch):
    async def hangs(client: httpx.AsyncClient) -> ScraperResult:
        await asyncio.sleep(30)
        raise AssertionError("unreachable")

    monkeypatch.setattr(runner, "SOURCES", [Source("slowpoke", hangs, 20), fake_source("healthy", [make_job()])])

    logs = await run_scrape(MemoryJobStore())

    assert logs[0]["error"] == "slowpoke timed out after 0.02s"
    assert logs[1]["inserted"] == 1


async def test_a_store_failure_is_reported_for_that_source_only(two_sources):
    class FlakyStore(MemoryJobStore):
        async def upsert_jobs(self, jobs):
            if any(j["company"] == "Globex" for j in jobs):
                raise RuntimeError("store unavailable")
            return await super().upsert_jobs(jobs)

    store = FlakyStore()
    logs = {s["name"]: s for s in await run_scrape(store)}

    assert logs["alpha"]["inserted"] == 2 and logs["alpha"]["error"] is None
    assert logs["beta"]["error"] == "store unavailable" and logs["beta"]["inserted"] == 0


async def test_sources_argument_selects_a_subset(two_sources):
    store = MemoryJobStore()

    logs = await run_scrape(store, sources=["beta"])

    assert [s["name"] for s in logs] == ["beta"]
    assert await store.count_jobs() == 1
    with pytest.raises(ValueError, match="Unknown source"):
        await run_scrape(store, sources=["nope"])


async def test_cleanup_steps_run_after_scraping(two_sources, monkeypatch):
    store = MemoryJobStore()
    await store.upsert_jobs(
        prepare_rows(
            [
                make_job("Old Posting Engineer", posted_at=iso_ago(24 * 10)),  # stale by posted_at
                make_job("Vanished Engineer"),  # stale by ingested_at (set below)
                make_job("Office Manager"),  # not a technical role
                make_job("Software Engineer", location="Berlin, Germany"),  # outside US/CA
                make_job("Kept Engineer"),
            ]
        )
    )
    rows, _ = await store.query_jobs(JobQuery(page_size=100))
    next(r for r in rows if r["title"] == "Vanished Engineer")["ingested_at"] = iso_ago(24 * 10)

    await run_scrape(store)

    rows, _ = await store.query_jobs(JobQuery(page_size=100))
    assert sorted(r["title"] for r in rows) == ["Backend Engineer", "Data Scientist", "Kept Engineer", "QA Engineer"]

    monkeypatch.setattr(SCRAPER_CONFIG.db, "max_total_jobs", 2)  # the hard cap trims the oldest
    await run_scrape(store)
    assert await store.count_jobs() == 2


async def test_run_log_is_written(two_sources):
    await run_scrape(MemoryJobStore())

    (line,) = (utils.LOGS_DIR / "scraper.jsonl").read_text().splitlines()
    entry = json.loads(line)
    assert entry["mode"] == "once" and entry["totalFetched"] == 4 and entry["totalInserted"] == 3
    assert [s["name"] for s in entry["sources"]] == ["alpha", "beta"]


def test_default_registry_matches_the_typescript_order():
    assert [(s.name, s.timeout_ms) for s in runner.SOURCES] == [
        ("workable", 300_000),
        ("arbeitnow", 300_000),
        ("remoteok", 300_000),
        ("ashby", 300_000),
        ("smartrecruiters", 300_000),
        ("lever", 300_000),
        ("greenhouse", 300_000),
        ("workday", 0),
    ]


async def test_real_source_through_the_runner_with_mocked_http(respx_mock):
    """The real remoteok source, wired through the registry, with the runner creating its own client."""
    respx_mock.get("https://remoteok.com/api").respond(json=remoteok_payload(iso_ago(3)))
    store = MemoryJobStore()

    logs = await run_scrape(store, sources=["remoteok"])

    assert [(s["name"], s["fetched"], s["inserted"], s["error"]) for s in logs] == [("remoteok", 1, 1, None)]
    rows, _ = await store.query_jobs(JobQuery())
    assert [(r["title"], r["company"], r["source"], r["external_id"]) for r in rows] == [("Senior Python Developer", "Acme", "remoteok", "rok-1093001")]


async def test_discord_webhook_is_a_noop_without_the_env_var(two_sources, respx_mock):
    hook = respx_mock.post("https://discord.example/hook").respond(204)

    await run_scrape(MemoryJobStore())

    assert not hook.called


async def test_discord_webhook_is_posted_when_configured(two_sources, respx_mock, monkeypatch):
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example/hook")
    hook = respx_mock.post("https://discord.example/hook").respond(204)

    await run_scrape(MemoryJobStore())

    content = json.loads(hook.calls.last.request.content)["content"]
    assert content.startswith("**Scraper Run**")
    assert "✅ **alpha**: 3 matched, 2 new" in content
    assert "**Total**: 3 new, **3 jobs in DB**" in content


# ─── Loop mode ───────────────────────────────────


def test_backoff_doubles_up_to_six_ticks():
    runner._error_counts["flaky"] = 1
    runner._last_attempt_tick["flaky"] = 10
    assert runner._should_skip_due_to_backoff("flaky", 10) is True
    assert runner._should_skip_due_to_backoff("flaky", 11) is False  # 1 error: wait 1 tick
    runner._error_counts["flaky"] = 3
    assert runner._should_skip_due_to_backoff("flaky", 13) is True  # 3 errors: wait 4 ticks
    assert runner._should_skip_due_to_backoff("flaky", 14) is False
    runner._error_counts["flaky"] = 10
    assert runner._should_skip_due_to_backoff("flaky", 15) is True  # capped at 6 ticks
    assert runner._should_skip_due_to_backoff("flaky", 16) is False
    assert runner._should_skip_due_to_backoff("healthy", 16) is False


async def test_run_forever_ticks_until_cancelled_and_backs_off_failing_sources(monkeypatch):
    calls = {"good": 0, "bad": 0}

    async def good(client: httpx.AsyncClient) -> ScraperResult:
        calls["good"] += 1
        return ScraperResult(source="good", jobs=[make_job()], duration_ms=1)

    async def bad(client: httpx.AsyncClient) -> ScraperResult:
        calls["bad"] += 1
        raise RuntimeError("down")

    monkeypatch.setattr(runner, "SOURCES", [Source("good", good, 0), Source("bad", bad, 0)])
    monkeypatch.setattr(SCRAPER_CONFIG, "poll_interval_ms", 20)
    store = MemoryJobStore()

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(run_forever(store), timeout=0.5)

    status = runner.get_scraper_status()
    assert status["tick_count"] >= 6 and status["running"] is False
    assert calls["good"] == status["tick_count"]
    assert 1 <= calls["bad"] < calls["good"]  # exponential backoff skipped some ticks
    assert await store.count_jobs() == 1
    modes = [json.loads(line)["mode"] for line in (utils.LOGS_DIR / "scraper.jsonl").read_text().splitlines()]
    assert set(modes) == {"tick"}


# ─── CLI ─────────────────────────────────────────


def test_cli_once_writes_to_data_jobs_json(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    with respx.mock:
        respx.get("https://remoteok.com/api").respond(json=remoteok_payload(iso_ago(3)))
        runner.main(["--once", "--sources", "remoteok"])

    assert "remoteok: fetched 1, inserted 1, skipped 0" in capsys.readouterr().out
    stored = json.loads((tmp_path / "data" / "jobs.json").read_text())
    assert [j["external_id"] for j in stored] == ["rok-1093001"]


def test_cli_rejects_unknown_sources(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        runner.main(["--once", "--sources", "nope"])
    assert "Unknown source(s): nope" in capsys.readouterr().err
    assert not (tmp_path / "data").exists()
