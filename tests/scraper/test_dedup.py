from __future__ import annotations

import pytest

from app.scraper import dedup
from app.scraper.config import SCRAPER_CONFIG
from app.scraper.dedup import generate_dedup_hash, normalize_for_hash, prepare_rows
from app.store.base import JobQuery
from app.store.memory import MemoryJobStore

from .conftest import iso_ago, make_job

# Derived from dedup.ts by hand: each field is lowercased, stripped of everything except a-z, 0-9 and
# whitespace, whitespace-collapsed and trimmed; the fields are joined with "|" and sha256-hexed.
#   printf 'senior software engineer|acme corp|san francisco ca' | shasum -a 256
HASH_1 = "0930a7b0ad5919e673f28bb1e1c67469d6c908e7fd0e9875b211152bbef2e324"
#   printf 'c developer rd|caf 42|remote' | shasum -a 256
HASH_2 = "99bbca79aee3b0b90d517ead7b70cf472d2a9af25ff46944a63e5d82ef2e6da3"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Senior Software Engineer!", "senior software engineer"),
        ("  ACME,   Corp. ", "acme corp"),
        ("C++ Developer (R&D)", "c developer rd"),
        ("Café 42", "caf 42"),  # non-ASCII letters are dropped, not transliterated
        ("Remote \n", "remote"),  # JS whitespace, including NBSP
        ("New-York", "newyork"),
    ],
)
def test_normalize_for_hash(text, expected):
    assert normalize_for_hash(text) == expected


def test_hash_is_stable():
    assert generate_dedup_hash("Senior Software Engineer!", "ACME, Corp.", "San Francisco, CA") == HASH_1
    assert generate_dedup_hash("C++ Developer (R&D)", " Café 42 ", "Remote ") == HASH_2


def test_hash_ignores_case_punctuation_and_spacing():
    assert generate_dedup_hash("senior  software ENGINEER", "acme corp", "san francisco ca") == HASH_1


def test_hash_changes_with_each_hashed_field():
    base = generate_dedup_hash("Engineer", "Acme", "Austin")
    assert generate_dedup_hash("Engineer II", "Acme", "Austin") != base
    assert generate_dedup_hash("Engineer", "Acme Labs", "Austin") != base
    assert generate_dedup_hash("Engineer", "Acme", "Dallas") != base


def test_rows_differing_only_outside_the_hash_collide():
    first = make_job(description="one", source="greenhouse", url="https://a.example/1", external_id="gh-1", salary_min=100000)
    second = make_job(description="two", source="lever", url="https://b.example/2", external_id="lever-2", posted_at=iso_ago(5))
    rows = prepare_rows([first, second])
    assert len(rows) == 1  # the second is dropped within the batch
    assert rows[0]["description"] == "one"
    assert prepare_rows([first])[0]["dedup_hash"] == prepare_rows([second])[0]["dedup_hash"]


def test_prepare_rows_shape_and_truncation(monkeypatch):
    monkeypatch.setattr(SCRAPER_CONFIG.content, "max_description_length", 5)
    job = make_job(description="abcdefghij")
    (row,) = prepare_rows([job])
    assert row["description"] == "abcde"
    assert row["is_active"] is True
    assert row["ingested_at"].endswith("Z")
    assert row["dedup_hash"] == generate_dedup_hash(job["title"], job["company"], job["location"])
    assert set(row) == set(job) | {"dedup_hash", "is_active", "ingested_at"}


async def test_upsert_jobs_counts_and_batches(monkeypatch):
    monkeypatch.setattr(SCRAPER_CONFIG.db, "batch_size", 2)
    store = MemoryJobStore()
    batch_sizes: list[int] = []
    original = store.upsert_jobs

    async def spy(rows):
        batch_sizes.append(len(rows))
        return await original(rows)

    monkeypatch.setattr(store, "upsert_jobs", spy)
    jobs = [make_job(f"Engineer {i}") for i in range(5)] + [make_job("Engineer 0")]  # one in-batch duplicate

    assert await dedup.upsert_jobs(store, jobs) == (5, 1)
    assert batch_sizes == [2, 2, 1]
    assert await dedup.upsert_jobs(store, jobs) == (0, 6)
    assert await dedup.upsert_jobs(store, []) == (0, 0)
    assert await store.count_jobs() == 5


async def _seed(store: MemoryJobStore, job: dict, ingested_at: str | None = None) -> None:
    await store.upsert_jobs(prepare_rows([job]))
    if ingested_at:
        rows, _ = await store.query_jobs(JobQuery(page_size=1000))
        next(r for r in rows if r["title"] == job["title"])["ingested_at"] = ingested_at


async def test_delete_stale_jobs_uses_both_criteria():
    store = MemoryJobStore()
    await _seed(store, make_job("Fresh Engineer"))
    await _seed(store, make_job("Old Posting Engineer", posted_at=iso_ago(72)))
    await _seed(store, make_job("Vanished Engineer"), ingested_at=iso_ago(72))  # fresh posted_at, not seen for 3 days

    assert await dedup.delete_stale_jobs(store, 2) == 2
    rows, _ = await store.query_jobs(JobQuery())
    assert [r["title"] for r in rows] == ["Fresh Engineer"]


async def test_trim_excess_jobs():
    store = MemoryJobStore()
    for i in range(5):
        await _seed(store, make_job(f"Engineer {i}", posted_at=iso_ago(i + 1)))

    assert await dedup.trim_excess_jobs(store, 0) == 0  # 0 disables the cap
    assert await dedup.trim_excess_jobs(store, 10) == 0
    assert await dedup.trim_excess_jobs(store, 3) == 2
    rows, _ = await store.query_jobs(JobQuery())
    assert sorted(r["title"] for r in rows) == ["Engineer 0", "Engineer 1", "Engineer 2"]  # the newest three


async def test_cleanup_non_relevant_jobs_and_count():
    store = MemoryJobStore()
    await _seed(store, make_job("Software Engineer", location="Austin, TX"))
    await _seed(store, make_job("Software Engineer", location="Berlin, Germany"))
    await _seed(store, make_job("Account Executive", location="Austin, TX"))

    assert await dedup.get_job_count(store) == 3
    assert await dedup.cleanup_non_relevant_jobs(store) == 2
    assert await dedup.get_job_count(store) == 1


async def test_get_job_count_returns_minus_one_on_failure():
    class Broken(MemoryJobStore):
        async def count_jobs(self) -> int:
            raise RuntimeError("down")

    assert await dedup.get_job_count(Broken()) == -1
    assert await dedup.trim_excess_jobs(Broken(), 5) == 0
