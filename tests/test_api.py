import io
import json
import time

import httpx
import jwt
import pytest
import respx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.plans import StaticPlans
from app.services.export import render
from app.services.extract import sniff
from app.services.resume_parse import parse_resume
from app.store.memory import MemoryJobStore
from tests.conftest import JOB, RESUME, job_row, make_client

SECRET = "test-secret-that-is-long-enough-for-hs256"


def token(sub="user-1", secret=SECRET, aud="authenticated", exp=3600, **extra) -> str:
    claims = {"sub": sub, "aud": aud, "exp": int(time.time()) + exp, "role": "authenticated", "email": "u@example.com", **extra}
    return jwt.encode(claims, secret, algorithm="HS256")


def real_auth_client(plans=None) -> TestClient:
    cfg = Settings(auth_mode="supabase", supabase_jwt_secret=SECRET)
    return TestClient(create_app(cfg, jobs_store=MemoryJobStore(), plans=plans or StaticPlans("pro")))


def bearer(t: str) -> dict:
    return {"Authorization": f"Bearer {t}"}


# ── authentication ──
def test_health_is_public(pro):
    body = pro.get("/health").json()
    assert body["status"] == "ok" and body["ai"] == "rules-only" and body["jobs"] == 0


@pytest.mark.parametrize("path, method", [("/api/me", "get"), ("/api/jobs", "get"), ("/api/tailor", "post"), ("/api/ats/check", "post"), ("/api/resume/extract", "post")])
def test_every_api_route_needs_a_login(path, method):
    res = getattr(real_auth_client(), method)(path)
    assert res.status_code == 401 and res.json()["detail"] == "Please log in first."


def test_valid_token_is_accepted_and_identifies_the_user():
    res = real_auth_client().get("/api/me", headers=bearer(token(sub="abc")))
    assert res.status_code == 200 and res.json()["id"] == "abc" and res.json()["email"] == "u@example.com"


@pytest.mark.parametrize(
    "bad",
    [
        token(secret="another-secret-of-sufficient-length-000"),  # forged signature
        token(exp=-10),  # expired
        token(aud="anon"),  # wrong audience
        token(role="service_role"),  # not an end-user token
        "not.a.jwt",
        jwt.encode({"sub": "x", "aud": "authenticated"}, SECRET, algorithm="HS256"),  # no expiry
        jwt.encode({"sub": "x", "aud": "authenticated", "exp": int(time.time()) + 60}, "", algorithm="none"),  # unsigned
    ],
)
def test_bad_tokens_are_rejected(bad):
    res = real_auth_client().get("/api/me", headers=bearer(bad))
    assert res.status_code == 401 and "log in again" in res.json()["detail"]


def test_dev_header_is_ignored_when_real_auth_is_on():
    res = real_auth_client().get("/api/me", headers={"X-Dev-User": "attacker"})
    assert res.status_code == 401


def test_dev_auth_cannot_be_enabled_in_production(monkeypatch):
    from app import config

    monkeypatch.setenv("ENV", "production")
    monkeypatch.setenv("AUTH_MODE", "dev")
    config.get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="not allowed"):
        config.get_settings()
    config.get_settings.cache_clear()


def test_unconfigured_auth_says_so_instead_of_letting_people_in():
    client = TestClient(create_app(Settings(auth_mode="supabase"), jobs_store=MemoryJobStore()))
    res = client.get("/api/me", headers=bearer(token()))
    assert res.status_code == 503


# ── plans ──
@pytest.mark.parametrize(
    "method, path, kwargs",
    [
        ("get", "/api/jobs", {}),
        ("get", "/api/jobs/job-1", {}),
        ("post", "/api/tailor", {"json": {"job_description": JOB, "resume_text": RESUME}}),
        ("post", "/api/tailor/export?format=pdf", {"json": {"name": "A"}}),
    ],
)
def test_free_plan_is_blocked_from_pro_features(free, method, path, kwargs):
    res = getattr(free, method)(path, **kwargs)
    assert res.status_code == 402 and "Pro" in res.json()["detail"]


def test_free_plan_can_use_the_ats_check_and_see_its_plan(free):
    res = free.post("/api/ats/check", json={"job_description": JOB, "resume_text": RESUME})
    assert res.status_code == 200 and "kubernetes" in res.json()["missing"]
    me = free.get("/api/me").json()
    assert me["plan"] == "free" and me["features"] == {"ats_check": True, "jobs": False, "tailor": False, "templates": False, "export": False}


def test_plan_is_looked_up_per_user():
    client = real_auth_client(StaticPlans("free", {"payer": "pro"}))
    assert client.get("/api/jobs", headers=bearer(token(sub="payer"))).status_code == 200
    assert client.get("/api/jobs", headers=bearer(token(sub="other"))).status_code == 402


# ── jobs ──
async def seed(store, rows):
    await store.upsert_jobs(rows)


async def test_jobs_list_shape_and_paging(store, pro):
    await seed(store, [job_row(i) for i in range(1, 31)])
    body = pro.get("/api/jobs?page=2&pageSize=20").json()
    assert body["total"] == 30 and body["totalPages"] == 2 and body["page"] == 2 and len(body["jobs"]) == 10
    job = pro.get("/api/jobs?pageSize=1").json()["jobs"][0]
    assert job["id"] == "job-1"  # newest first
    assert set(job) == {"id", "title", "company", "location", "type", "experienceLevel", "salary", "description", "requirements", "tags", "postedAt", "source", "url", "logo"}
    assert job["salary"] == {"min": 0, "max": 0, "currency": "USD"} and "dedup_hash" not in job


async def test_jobs_filters(store, pro):
    await seed(store, [
        job_row(1, title="Machine Learning Engineer", location="Berlin, Germany", source="lever", type="remote", experience_level="senior", salary_min=120000, salary_max=160000),
        job_row(2, title="DevOps Engineer", description="Kubernetes and machine learning infra", location="Remote, US"),
        job_row(3, title="Site Reliability Engineer (SRE)", company="Learning Machines Inc", salary_min=90000, salary_max=110000, posted_at=job_row(0)["posted_at"]),
        job_row(4, title="Sales Lead", is_active=False),
        job_row(5, title="Old Role", posted_at="2020-01-01T00:00:00+00:00"),
    ])
    ids = lambda q: [j["id"] for j in pro.get(f"/api/jobs?{q}").json()["jobs"]]  # noqa: E731
    assert set(ids("")) == {"job-1", "job-2", "job-3", "job-5"}  # inactive jobs never show
    assert set(ids("keyword=machine learning")) == {"job-1", "job-2", "job-3"}
    assert ids("keyword=machine learning&sort=relevance")[0] == "job-1"  # title match outranks description
    assert ids("location=berlin") == ["job-1"]
    assert ids("sources=lever") == ["job-1"] and ids("type=remote,contract") == ["job-1"] and ids("experienceLevel=senior") == ["job-1"]
    assert set(ids("role=devops OR sre")) == {"job-2", "job-3"}
    assert ids("salaryMin=150000") == ["job-1"] and ids("salaryMax=100000") == ["job-3"]
    assert ids("sort=salary-high")[0] == "job-1" and ids("sort=salary-low")[0] == "job-3"
    assert "job-5" not in ids("datePosted=3d") and "job-5" in ids("datePosted=any")
    assert ids("ids=job-2,job-5") == ["job-2", "job-5"]
    assert ids("keyword=nothingmatches") == []


async def test_job_detail_and_missing(store, pro):
    await seed(store, [job_row(1), job_row(2, is_active=False)])
    assert pro.get("/api/jobs/job-1").json()["title"] == "Engineer 1"
    assert pro.get("/api/jobs/job-2").status_code == 404
    assert pro.get("/api/jobs/nope").status_code == 404


@pytest.mark.parametrize("q", ["page=0", "pageSize=51", "pageSize=0", "salaryMin=-1", "page=abc"])
def test_jobs_rejects_bad_paging(pro, q):
    res = pro.get(f"/api/jobs?{q}")
    assert res.status_code == 422 and isinstance(res.json()["detail"], str)


# ── tailor ──
def test_tailor_returns_what_the_frontend_reads(pro):
    res = pro.post("/api/tailor", json={"job_description": JOB, "resume_text": RESUME, "template": "modern"})
    body = res.json()
    assert res.status_code == 200
    assert set(body) == {"resume", "match_score", "matched_keywords", "missing_keywords", "template", "engine", "warnings"}
    assert body["template"] == "modern" and body["engine"] == "rules" and isinstance(body["match_score"], int)
    r = body["resume"]
    assert r["name"] == "Priya Sharma" and r["skills"][0] == "Python"
    assert set(r["experience"][0]) == {"role", "company", "period", "bullets"}


@pytest.mark.parametrize(
    "payload, phrase",
    [
        ({"job_description": "short", "resume_text": RESUME}, "job description is too short"),
        ({"job_description": JOB, "resume_text": "tiny"}, "resume text is too short"),
        ({"job_description": JOB}, "resume text is missing"),
        ({"job_description": JOB, "resume_text": "x" * 30_001}, "too long"),
        ({"job_description": JOB, "resume_text": RESUME, "template": "fancy"}, "template is not valid"),
    ],
)
def test_tailor_validation_messages_are_sentences(pro, payload, phrase):
    res = pro.post("/api/tailor", json=payload)
    assert res.status_code == 422 and phrase in res.json()["detail"]


def test_tailor_burst_limit():
    client = make_client(tailor_per_minute=2)
    body = {"job_description": JOB, "resume_text": RESUME}
    assert [client.post("/api/tailor", json=body).status_code for _ in range(3)] == [200, 200, 429]


@respx.mock
def test_monthly_allowance_counts_ai_rewrites_only():
    respx.post("https://llm.test/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"summary": "", "skills": [], "experience": []})}}]})
    )
    client = make_client(tailor_monthly_limit=2, tailor_per_minute=50, llm_base_url="https://llm.test/v1", llm_api_key="k", llm_model="m")
    body = {"job_description": JOB, "resume_text": RESUME}
    assert [client.post("/api/tailor", json=body).status_code for _ in range(3)] == [200, 200, 429]
    assert client.get("/api/me").json()["usage"]["tailor"] == {"used": 2, "limit": 2, "period": "month"}
    # Another user is unaffected.
    assert client.post("/api/tailor", json=body, headers={"X-Dev-User": "someone-else"}).status_code == 200


def test_rule_based_tailoring_does_not_use_the_allowance():
    client = make_client(tailor_monthly_limit=1, tailor_per_minute=50)
    body = {"job_description": JOB, "resume_text": RESUME}
    assert [client.post("/api/tailor", json=body).status_code for _ in range(3)] == [200, 200, 200]


# ── export ──
@pytest.mark.parametrize("fmt, media", [("docx", "wordprocessingml"), ("pdf", "application/pdf")])
def test_export_downloads_a_real_file(pro, fmt, media):
    resume = pro.post("/api/tailor", json={"job_description": JOB, "resume_text": RESUME}).json()["resume"]
    res = pro.post(f"/api/tailor/export?format={fmt}&template=compact", json=resume)
    assert res.status_code == 200 and media in res.headers["content-type"]
    assert res.headers["content-disposition"] == f'attachment; filename="priya_sharma_resume.{fmt}"'
    assert sniff(res.content) == fmt


def test_export_rejects_bad_format_and_empty_resume(pro):
    assert pro.post("/api/tailor/export?format=exe", json={"name": "A"}).status_code == 422
    assert pro.post("/api/tailor/export?template=fancy", json={"name": "A"}).status_code == 422
    res = pro.post("/api/tailor/export?format=pdf", json={})
    assert res.status_code == 400 and "nothing to export" in res.json()["detail"]


def test_export_filename_cannot_inject_headers(pro):
    res = pro.post("/api/tailor/export?format=pdf", json={"name": 'x"\r\nSet-Cookie: a=b', "summary": "s"})
    assert res.status_code == 200 and res.headers["content-disposition"] == 'attachment; filename="x_set_cookie_a_b_resume.pdf"'


# ── resume upload ──
def upload(client, data: bytes, name="resume.pdf"):
    return client.post("/api/resume/extract", files={"file": (name, io.BytesIO(data), "application/octet-stream")})


def test_extract_reads_pdf_and_docx(free):
    resume = parse_resume(RESUME)
    for fmt in ("pdf", "docx"):
        res = upload(free, render(resume, fmt), f"cv.{fmt}")
        assert res.status_code == 200 and "Acme Corp" in res.json()["text"] and res.json()["chars"] == len(res.json()["text"])


def test_extract_trusts_content_not_the_filename(free):
    res = upload(free, b"<html>not a pdf</html>", "resume.pdf")
    assert res.status_code == 400 and res.json()["detail"] == "Upload a PDF or DOCX file."


def test_extract_rejects_oversized_files():
    client = make_client(plans=StaticPlans("free"), max_upload_bytes=1000)
    res = upload(client, b"%PDF-" + b"0" * 5000)
    assert res.status_code == 400 and "larger than" in res.json()["detail"]


def test_extract_daily_limit_depends_on_plan_and_failures_are_free():
    data = render(parse_resume(RESUME), "pdf")
    free = make_client(plans=StaticPlans("free"), extract_daily_limit_free=2)
    assert upload(free, b"garbage").status_code == 400  # a failed upload does not use the allowance
    assert [upload(free, data).status_code for _ in range(3)] == [200, 200, 429]
    pro = make_client(plans=StaticPlans("pro"), extract_daily_limit_free=2, extract_daily_limit_pro=3)
    assert [upload(pro, data).status_code for _ in range(4)] == [200, 200, 200, 429]


def test_extract_needs_a_file(free):
    assert free.post("/api/resume/extract").status_code == 422


# ── admin + misc ──
def test_admin_is_disabled_without_a_key_and_rejects_wrong_keys():
    assert make_client().post("/api/admin/scrape").status_code == 503
    client = make_client(service_api_key="a-long-enough-admin-key")
    assert client.post("/api/admin/scrape").status_code == 401
    assert client.post("/api/admin/scrape", headers=bearer("wrong")).status_code == 401
    assert client.post("/api/admin/scrape", headers={"X-Dev-User": "dev"}).status_code == 401  # a user session is not an admin key


async def test_job_lists_are_compressed(store, pro):
    await seed(store, [job_row(i, description="Build reliable services. " * 200) for i in range(1, 21)])
    res = pro.get("/api/jobs", headers={"Accept-Encoding": "gzip"})
    assert res.status_code == 200 and res.headers["content-encoding"] == "gzip" and len(res.json()["jobs"]) == 20
    assert int(res.headers["content-length"]) < len(res.content) / 5  # sent size is a fraction of the JSON


def test_cors_allows_the_frontend_only(pro):
    ok = pro.options("/api/jobs", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
    other = pro.options("/api/jobs", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
    assert "access-control-allow-origin" not in other.headers


def test_unexpected_errors_do_not_leak_details():
    class Broken(MemoryJobStore):
        async def query_jobs(self, q):
            raise RuntimeError("secret database password in a stack trace")

    client = TestClient(create_app(Settings(auth_mode="dev"), jobs_store=Broken(), plans=StaticPlans("pro")), raise_server_exceptions=False)
    res = client.get("/api/jobs")
    assert res.status_code == 500 and "secret" not in res.text and res.json()["detail"].startswith("Something went wrong")
