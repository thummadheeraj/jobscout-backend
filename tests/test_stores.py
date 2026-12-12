import json
import time
from urllib.parse import parse_qsl, urlparse

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import ec

from app import auth
from app.config import Settings
from app.plans import StaticPlans, SupabasePlans
from app.store.base import JobQuery
from app.store.memory import MemoryJobStore
from app.store.supabase import SupabaseError, SupabaseJobStore, sanitize_filter
from app.usage import UsageLimits
from tests.conftest import iso, job_row

BASE = "https://proj.supabase.co"
REST = f"{BASE}/rest/v1"


# ── memory store ──
async def test_upsert_skips_duplicates_and_refreshes_them():
    store = MemoryJobStore()
    assert await store.upsert_jobs([job_row(1), job_row(2)]) == (2, 0)
    first_seen = (await store.get_job("job-1"))["ingested_at"]
    time.sleep(0.01)
    assert await store.upsert_jobs([job_row(1, title="Changed"), job_row(3)]) == (1, 1)
    job = await store.get_job("job-1")
    assert job["title"] == "Engineer 1" and job["ingested_at"] > first_seen  # duplicate kept as-is, timestamp refreshed
    assert await store.count_jobs() == 3


async def test_cleanup_operations():
    store = MemoryJobStore()
    await store.upsert_jobs([job_row(i, posted_at=iso(hours_ago=i * 24 - 12)) for i in range(1, 11)])  # ages 0.5 to 9.5 days
    assert await store.delete_stale_jobs(max_age_days=7) == 3  # days 8, 9, 10
    assert await store.trim_excess_jobs(5) == 2 and await store.count_jobs() == 5
    assert await store.trim_excess_jobs(50) == 0
    assert await store.delete_where(lambda j: j["id"] == "job-1") == 1
    newest = (await store.query_jobs(JobQuery()))[0][0]
    assert newest["id"] == "job-2"


async def test_memory_store_persists_to_disk(tmp_path):
    path = tmp_path / "nested" / "jobs.json"
    store = MemoryJobStore(path)
    await store.upsert_jobs([job_row(1)])
    await store.log_ingestion("lever", 1, 1, 0, None, 12)
    assert (await MemoryJobStore(path).get_job("job-1"))["title"] == "Engineer 1"
    path.write_text("{corrupt")
    assert await MemoryJobStore(path).count_jobs() == 0  # a damaged file starts empty instead of crashing


async def test_unparseable_dates_sort_last():
    store = MemoryJobStore()
    await store.upsert_jobs([job_row(1, posted_at="garbage"), job_row(2, posted_at=None), job_row(3)])
    assert [j["id"] for j in (await store.query_jobs(JobQuery()))[0]][0] == "job-3"


# ── supabase store (request shapes, mocked HTTP) ──
def params(request: httpx.Request) -> dict:
    return dict(parse_qsl(urlparse(str(request.url)).query))


@pytest.fixture
async def supa():
    store = SupabaseJobStore(BASE, "service-key", batch_size=2)
    yield store
    await store.aclose()


@respx.mock
async def test_supabase_query_builds_the_same_filters_as_jobnudge(supa):
    route = respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[job_row(1)], headers={"content-range": "0-0/137"}))
    q = JobQuery(keyword="machine learning", location="Berlin%_,(x)", types=["remote", "contract"], sources=["lever"], role="devops OR sre",
                 salary_min=100, salary_max=200, date_posted="24h", sort="salary-high", page=3, page_size=10, experience_levels=["senior"])
    rows, total = await supa.query_jobs(q)
    assert total == 137 and rows[0]["id"] == "job-1"
    req = route.calls[0].request
    p = params(req)
    assert req.headers["apikey"] == "service-key" and req.headers["authorization"] == "Bearer service-key" and req.headers["prefer"] == "count=exact"
    assert p["is_active"] == "eq.true" and p["search_vector"] == "wfts.machine learning"
    assert p["location"] == "ilike.*Berlinx*"  # filter metacharacters stripped
    assert p["type"] == 'in.("remote","contract")' and p["source"] == 'in.("lever")' and p["experience_level"] == 'in.("senior")'
    assert p["or"] == "(title.ilike.*devops*,title.ilike.*sre*)"
    assert p["salary_max"] == "gte.100" and p["salary_min"] == "lte.200" and p["posted_at"].startswith("gte.20")
    assert p["order"] == "salary_max.desc.nullslast" and p["offset"] == "20" and p["limit"] == "10"


@respx.mock
async def test_supabase_single_role_term_and_default_sort(supa):
    route = respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[], headers={"content-range": "*/0"}))
    assert await supa.query_jobs(JobQuery(role="designer")) == ([], 0)
    p = params(route.calls[0].request)
    assert p["title"] == "ilike.*designer*" and p["order"] == "posted_at.desc" and "or" not in p and "search_vector" not in p


def test_sanitize_filter_blocks_injection():
    assert sanitize_filter("x),or=(id.gt.0") == "xor=idgt0"
    assert sanitize_filter("a*b%c_d") == "abcd"


@respx.mock
async def test_supabase_upsert_batches_and_refreshes_existing(supa):
    posts = respx.post(f"{REST}/jobs").mock(side_effect=[
        httpx.Response(201, json=[{"dedup_hash": "hash-1"}]),  # batch 1: one new, one existing
        httpx.Response(201, json=[{"dedup_hash": "hash-3"}]),  # batch 2: one new
    ])
    patch = respx.patch(f"{REST}/jobs").mock(return_value=httpx.Response(204))
    assert await supa.upsert_jobs([job_row(1), job_row(2), job_row(3)]) == (2, 1)
    assert len(posts.calls) == 2
    first = posts.calls[0].request
    assert params(first)["on_conflict"] == "dedup_hash" and first.headers["prefer"] == "resolution=ignore-duplicates,return=representation"
    assert [j["dedup_hash"] for j in json.loads(first.content)] == ["hash-1", "hash-2"]
    assert len(patch.calls) == 1 and params(patch.calls[0].request)["dedup_hash"] == 'in.("hash-2")'
    assert "ingested_at" in json.loads(patch.calls[0].request.content)


@respx.mock
async def test_supabase_cleanup_and_logging(supa):
    delete = respx.delete(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[{"id": "a"}, {"id": "b"}]))
    assert await supa.delete_stale_jobs(30) == 2
    assert params(delete.calls[0].request)["posted_at"].startswith("lt.20")

    respx.get(f"{REST}/jobs").mock(side_effect=[
        httpx.Response(200, json=[{"id": "x"}], headers={"content-range": "0-0/12"}),  # count
        httpx.Response(200, json=[{"posted_at": "2026-01-01T00:00:00+00:00"}]),  # cutoff row
    ])
    assert await supa.trim_excess_jobs(10) == 2
    assert params(delete.calls[1].request)["posted_at"] == "lt.2026-01-01T00:00:00+00:00"

    log = respx.post(f"{REST}/ingestion_log").mock(return_value=httpx.Response(201))
    await supa.log_ingestion("lever", 5, 3, 2, None, 40)
    assert json.loads(log.calls[0].request.content) == {"source": "lever", "jobs_fetched": 5, "jobs_inserted": 3, "jobs_skipped": 2, "error": None, "duration_ms": 40}


@respx.mock
async def test_supabase_delete_where_pages_then_deletes_by_id(supa):
    respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[job_row(1), job_row(2, title="Sales Rep")]))
    delete = respx.delete(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[{"id": "job-2"}]))
    assert await supa.delete_where(lambda j: "Sales" in j["title"]) == 1
    assert params(delete.calls[0].request)["id"] == 'in.("job-2")'


@respx.mock
async def test_supabase_errors_are_wrapped(supa):
    respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(500, text="pg exploded: secret"))
    with pytest.raises(SupabaseError) as e:
        await supa.query_jobs(JobQuery())
    assert "secret" not in str(e.value)
    respx.get(f"{REST}/jobs").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(SupabaseError):
        await supa.count_jobs()


@respx.mock
async def test_supabase_search_does_not_download_the_search_index(supa):
    route = respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[], headers={"content-range": "*/0"}))
    await supa.query_jobs(JobQuery())
    await supa.get_job("job-1")
    for call in route.calls:
        select = params(call.request)["select"]
        assert select != "*" and "search_vector" not in select and "dedup_hash" not in select
        assert {"id", "title", "description", "posted_at", "url", "is_active"} <= set(select.split(","))


@respx.mock
async def test_supabase_not_seen_cleanup_is_one_filtered_delete(supa):
    gets = respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[]))
    delete = respx.delete(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[{"id": "a"}]))
    assert await supa.delete_not_seen_since(7) == 1
    assert not gets.called  # no table scan
    assert params(delete.calls[0].request)["ingested_at"].startswith("lt.20")


@respx.mock
async def test_supabase_delete_where_fetches_only_the_named_columns(supa):
    get = respx.get(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[{"id": "job-1", "title": "Chef", "location": "Paris"}]))
    respx.delete(f"{REST}/jobs").mock(return_value=httpx.Response(200, json=[{"id": "job-1"}]))
    assert await supa.delete_where(lambda j: j["title"] == "Chef", columns=["title", "location"]) == 1
    assert params(get.calls[0].request)["select"] == "id,title,location"


async def test_memory_not_seen_cleanup():
    store = MemoryJobStore()
    await store.upsert_jobs([job_row(1), job_row(2), job_row(3)])
    (await store.get_job("job-1"))["ingested_at"] = iso(hours_ago=24 * 10)
    (await store.get_job("job-2"))["ingested_at"] = None  # unknown: never treated as stale
    assert await store.delete_not_seen_since(7) == 1
    assert {j["id"] for j in (await store.query_jobs(JobQuery()))[0]} == {"job-2", "job-3"}


async def test_scraper_cleanup_never_scans_whole_rows():
    """Every scrape run cleans up. It must not download the full jobs table to do it."""
    from app.scraper import dedup

    calls = []

    class Spy(MemoryJobStore):
        async def delete_where(self, should_delete, columns=None):
            calls.append(("delete_where", columns))
            return await super().delete_where(should_delete, columns)

        async def delete_not_seen_since(self, max_age_days):
            calls.append(("delete_not_seen_since", max_age_days))
            return 0

        async def delete_stale_jobs(self, max_age_days):  # a filtered delete in a real database, not a scan
            calls.append(("delete_stale_jobs", max_age_days))
            return 0

    store = Spy()
    await store.upsert_jobs([job_row(1, title="Software Engineer", location="Austin, TX"), job_row(2, title="Chef", location="Paris, France")])
    await dedup.delete_stale_jobs(store, 7)
    assert await dedup.cleanup_non_relevant_jobs(store) == 1
    assert ("delete_not_seen_since", 7) in calls
    assert [c for c in calls if c[0] == "delete_where"] == [("delete_where", ["title", "location"])]


async def test_store_is_chosen_from_settings(tmp_path):
    from app.store import build_job_store

    memory = build_job_store(Settings(jobs_file=str(tmp_path / "jobs.json")))
    assert isinstance(memory, MemoryJobStore)
    # Both the URL and the key are needed: a half-configured project must not silently pick Supabase.
    assert isinstance(build_job_store(Settings(supabase_url=BASE)), MemoryJobStore)
    supabase = build_job_store(Settings(supabase_url=BASE, supabase_service_role_key="k"))
    assert isinstance(supabase, SupabaseJobStore)
    await supabase.aclose()


def test_scraper_cli_reads_an_env_file_and_rejects_a_missing_one(monkeypatch, tmp_path, capsys):
    from app import config
    from app.scraper import runner

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("JOBS_FILE", raising=False)
    (tmp_path / "test.env").write_text("JOBS_FILE=custom/jobs.json\n")
    config.get_settings.cache_clear()
    with respx.mock:
        respx.get("https://remoteok.com/api").respond(json=[{"legal": "notice"}])
        runner.main(["--once", "--sources", "remoteok", "--env-file", "test.env"])
    assert "MemoryJobStore" in capsys.readouterr().out
    assert config.get_settings().jobs_file == "custom/jobs.json"

    with pytest.raises(SystemExit):
        runner.main(["--once", "--env-file", "missing.env"])
    assert "could not read missing.env" in capsys.readouterr().err
    monkeypatch.delenv("JOBS_FILE", raising=False)
    config.get_settings.cache_clear()


# ── plans ──
@respx.mock
async def test_supabase_plans_reads_entitlements_and_caches():
    settings = Settings(supabase_url=BASE, supabase_service_role_key="service-key")
    route = respx.get(f"{REST}/entitlements").mock(return_value=httpx.Response(200, json=[{"plan": "pro"}]))
    plans = SupabasePlans(settings)
    assert await plans.get_plan("u1") == "pro" and await plans.get_plan("u1") == "pro"
    assert len(route.calls) == 1  # second answer came from the cache
    p = params(route.calls[0].request)
    assert p["user_id"] == "eq.u1" and p["select"] == "plan"
    assert route.calls[0].request.headers["apikey"] == "service-key"


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, json=[]), httpx.Response(200, json=[{"plan": "free"}]), httpx.Response(200, json=[{"plan": "enterprise"}]),
     httpx.Response(500), httpx.Response(200, text="not json"), httpx.Response(404)],
)
@respx.mock
async def test_anything_but_a_clear_pro_row_is_free(response):
    respx.get(f"{REST}/entitlements").mock(return_value=response)
    assert await SupabasePlans(Settings(supabase_url=BASE, supabase_service_role_key="k")).get_plan("u") == "free"


@respx.mock
async def test_plan_lookup_failure_never_grants_pro():
    respx.get(f"{REST}/entitlements").mock(side_effect=httpx.ConnectTimeout("slow"))
    assert await SupabasePlans(Settings(supabase_url=BASE, supabase_service_role_key="k")).get_plan("u") == "free"


@respx.mock
async def test_supabase_plans_reuse_one_http_client():
    respx.get(f"{REST}/entitlements").mock(return_value=httpx.Response(200, json=[{"plan": "pro"}]))
    plans = SupabasePlans(Settings(supabase_url=BASE, supabase_service_role_key="k"), ttl_seconds=0)
    client = plans._client
    assert await plans.get_plan("a") == "pro" and await plans.get_plan("b") == "pro"
    assert plans._client is client and not client.is_closed
    await plans.aclose()
    assert client.is_closed


async def test_static_plans():
    plans = StaticPlans("free", {"vip": "pro"})
    assert await plans.get_plan("vip") == "pro" and await plans.get_plan("x") == "free"


# ── JWKS verification (current Supabase projects) ──
def test_asymmetric_tokens_verify_against_the_project_jwks(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    other = ec.generate_private_key(ec.SECP256R1())

    class FakeJwks:
        def get_signing_key_from_jwt(self, token):
            return type("K", (), {"key": key.public_key()})()

    monkeypatch.setattr(auth, "_jwks_client", lambda url: FakeJwks())
    settings = Settings(supabase_url=BASE)
    claims = {"sub": "u-9", "aud": "authenticated", "exp": int(time.time()) + 60, "role": "authenticated"}
    assert auth.verify_token(jwt.encode(claims, key, algorithm="ES256"), settings).id == "u-9"
    with pytest.raises(auth.AuthError):
        auth.verify_token(jwt.encode(claims, other, algorithm="ES256"), settings)  # signed by someone else
    with pytest.raises(auth.AuthError):
        auth.verify_token(jwt.encode(claims, "x" * 40, algorithm="HS256"), settings)  # algorithm confusion attempt


def test_key_server_outage_is_a_503_not_a_bad_session(monkeypatch):
    class Down:
        def get_signing_key_from_jwt(self, token):
            raise jwt.PyJWKClientConnectionError("certificate verify failed")

    monkeypatch.setattr(auth, "_jwks_client", lambda url: Down())
    token = jwt.encode({"sub": "u", "aud": "authenticated", "exp": int(time.time()) + 60}, "x" * 40, algorithm="HS256")
    with pytest.raises(auth.AuthUnavailable, match="try again"):
        auth.verify_token(token, Settings(supabase_url=BASE))

    from fastapi.testclient import TestClient

    from app.main import create_app

    client = TestClient(create_app(Settings(auth_mode="supabase", supabase_url=BASE), jobs_store=MemoryJobStore()))
    res = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 503 and "try again" in res.json()["detail"]


def test_jwks_client_uses_a_real_certificate_bundle():
    auth._jwks_client.cache_clear()
    client = auth._jwks_client("https://example.supabase.co/auth/v1/.well-known/jwks.json")
    assert client.ssl_context is not None and client.ssl_context.cert_store_stats()["x509_ca"] > 50


# ── usage ──
def test_usage_counts_are_per_user_action_and_period():
    u = UsageLimits()
    u.record("a", "tailor", "month")
    u.record("a", "tailor", "month")
    u.record("a", "extract", "day")
    assert u.used("a", "tailor", "month") == 2 and u.used("a", "extract", "day") == 1 and u.used("b", "tailor", "month") == 0
    assert u.remaining("a", "tailor", "month", 2) == 0 and u.remaining("a", "tailor", "month", 5) == 3


def test_burst_window():
    u = UsageLimits()
    assert [u.allow_burst("a", "tailor", 2) for _ in range(3)] == [True, True, False]
    assert u.allow_burst("b", "tailor", 2) is True
