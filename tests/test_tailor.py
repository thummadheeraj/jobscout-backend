import json

import httpx
import pytest
import respx

from app.config import Settings
from app.models import Resume
from app.services.llm import LLMError, parse_json_object
from app.services.resume_parse import parse_resume, resume_to_text
from app.services.tailor import enforce_facts, infer_level, tailor, tailor_with_rules

AI = Settings(llm_base_url="https://llm.test/v1", llm_api_key="k", llm_model="m")
URL = "https://llm.test/v1/chat/completions"


def reply(content) -> httpx.Response:
    body = content if isinstance(content, str) else json.dumps(content)
    return httpx.Response(200, json={"choices": [{"message": {"content": body}}]})


GOOD = {
    "summary": "Backend engineer with 6 years building Python payment systems on AWS.",
    "skills": ["Python", "AWS", "Docker", "Go", "SQL"],
    "experience": [
        {"role": "Backend Engineer", "company": "Acme Corp", "period": "2021 - Present", "bullets": [
            "Engineered Python payment APIs handling 2M requests a day",
            "Reduced p95 latency by 38% through caching on AWS",
            "Mentored 3 junior engineers",
        ]},
        {"role": "Software Engineer", "company": "Beta Labs", "period": "2018 - 2021", "bullets": [
            "Migrated 12 services to Docker",
            "Wrote SQL reports for the finance team",
        ]},
    ],
}


# ── rules engine ──
async def test_rules_engine_reorders_but_never_rewords(resume_text, job_text):
    out = await tailor(Settings(), resume_text, job_text)
    assert out["engine"] == "rules"
    original = parse_resume(resume_text)
    resume = out["resume"]
    assert resume.skills[:2] == ["Python", "AWS"] and sorted(resume.skills) == sorted(original.skills)
    for before, after in zip(original.experience, resume.experience):
        assert sorted(before.bullets) == sorted(after.bullets)
    assert resume.experience[0].bullets[-1] == "Mentored 3 junior engineers"  # least relevant goes last
    assert resume.summary == original.summary
    assert "not set up" in out["warnings"][0]


async def test_score_reports_missing_keywords_without_adding_them(resume_text, job_text):
    out = await tailor(Settings(), resume_text, job_text)
    assert "kubernetes" in out["missing_keywords"] and "kafka" in out["missing_keywords"]
    text = resume_to_text(out["resume"]).lower()
    assert "kubernetes" not in text and "kafka" not in text
    assert 0 < out["match_score"] < 100


def test_rules_engine_is_stable_for_equal_relevance(resume_text):
    r = parse_resume(resume_text)
    out = tailor_with_rules(r, resume_text, "A job about gardening and plants and soil and gardening.")
    assert out.skills == r.skills and out.experience[0].bullets == r.experience[0].bullets


# ── AI engine ──
@respx.mock
async def test_ai_rewrite_is_used_when_it_sticks_to_the_facts(resume_text, job_text):
    route = respx.post(URL).mock(return_value=reply(GOOD))
    out = await tailor(AI, resume_text, job_text)
    assert out["engine"] == "ai" and out["warnings"] == []
    assert out["resume"].summary == GOOD["summary"]
    assert out["resume"].experience[0].bullets[0].startswith("Engineered Python payment APIs")
    # Identity, education and extra sections always come from the original, never from the model.
    assert out["resume"].name == "Priya Sharma" and out["resume"].education == ["B.S. Computer Science, UT Austin, 2018"]
    assert out["resume"].sections[0].title == "PROJECTS"
    sent = json.loads(route.calls[0].request.content)
    assert sent["model"] == "m" and sent["response_format"] == {"type": "json_object"}
    assert route.calls[0].request.headers["authorization"] == "Bearer k"
    assert "Do NOT invent" in sent["messages"][0]["content"] and job_text in sent["messages"][1]["content"]


@respx.mock
async def test_ai_inventions_are_stripped(resume_text, job_text):
    bad = {
        "summary": "Backend engineer with deep Kubernetes and Kafka expertise.",
        "skills": ["Kubernetes", "Python", "AWS"],
        "experience": [
            {"role": "Staff Engineer", "company": "Acme Corp", "period": "2015 - Present", "bullets": [
                "Built Python payment APIs handling 2M requests a day",
                "Cut p95 latency by 45% with caching on AWS",
                "Deployed services on Kubernetes",
            ]},
            {"role": "CTO", "company": "Fake Inc", "period": "2010", "bullets": ["Ran everything"]},
        ],
    }
    respx.post(URL).mock(return_value=reply(bad))
    out = await tailor(AI, resume_text, job_text)
    resume, text = out["resume"], resume_to_text(out["resume"])
    assert out["engine"] == "ai"
    assert "Kubernetes" not in text and "Kafka" not in text and "45%" not in text and "Fake Inc" not in text
    assert resume.summary == "Backend engineer with 6 years building payment systems."
    # Title and dates are restored from the original, and dropped jobs and skills come back.
    assert (resume.experience[0].role, resume.experience[0].period) == ("Backend Engineer", "2021 - Present")
    assert [x.company for x in resume.experience] == ["Acme Corp", "Beta Labs"]
    assert sorted(resume.skills) == ["AWS", "Docker", "Go", "Python", "SQL"]
    # The real 38% achievement survives even though its rewrite was dropped.
    assert "38%" in text and "Mentored 3 junior engineers" in text
    assert any("45%" in w for w in out["warnings"]) and any("Fake Inc" in w for w in out["warnings"])


@pytest.mark.parametrize(
    "response",
    [httpx.Response(500), httpx.Response(429), reply("not json at all"), httpx.Response(200, json={"choices": []}), reply("[1, 2]")],
)
@respx.mock
async def test_provider_failure_falls_back_to_rules(response, resume_text, job_text):
    respx.post(URL).mock(return_value=response)
    out = await tailor(AI, resume_text, job_text)
    assert out["engine"] == "rules"
    assert "reordered" in out["warnings"][0]
    assert sorted(out["resume"].skills) == ["AWS", "Docker", "Go", "Python", "SQL"]


@respx.mock
async def test_network_error_falls_back_to_rules(resume_text, job_text):
    respx.post(URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    out = await tailor(AI, resume_text, job_text)
    assert out["engine"] == "rules" and "Could not reach" in out["warnings"][0]


@respx.mock
async def test_wrong_shape_from_ai_falls_back_to_rules(resume_text, job_text):
    respx.post(URL).mock(return_value=reply({"summary": "ok", "experience": "not a list"}))
    out = await tailor(AI, resume_text, job_text)
    assert out["engine"] == "rules"


@respx.mock
async def test_resume_without_experience_skips_the_ai(job_text):
    route = respx.post(URL).mock(return_value=reply(GOOD))
    out = await tailor(AI, "Jane Doe\njane@x.io\nI have built many things across a long and varied career in software.", job_text)
    assert not route.called and out["engine"] == "rules"


def test_guard_matches_jobs_even_when_the_ai_reorders_them(resume_text, job_text):
    original = parse_resume(resume_text)
    swapped = {"experience": [GOOD["experience"][1], GOOD["experience"][0]]}
    cleaned, warnings = enforce_facts(Resume.model_validate(swapped), original, resume_text, job_text)
    assert warnings == []
    assert [x.company for x in cleaned.experience] == ["Acme Corp", "Beta Labs"]  # original order kept
    assert cleaned.experience[0].bullets == GOOD["experience"][0]["bullets"]  # and each job keeps its own bullets
    assert cleaned.experience[1].bullets == GOOD["experience"][1]["bullets"]


def test_guard_handles_two_stints_at_the_same_company(job_text):
    text = (
        "A B\na@b.co\n\nEXPERIENCE\n"
        "Senior Engineer, Acme (2022 - Present)\n- Led the payments team\n"
        "Engineer, Acme (2019 - 2022)\n- Built the billing service\n"
    )
    original = parse_resume(text)
    candidate = Resume.model_validate({"experience": [
        {"role": "Engineer", "company": "Acme", "bullets": ["Engineered the billing service"]},
        {"role": "Senior Engineer", "company": "Acme", "bullets": ["Directed the payments team"]},
    ]})
    cleaned, _ = enforce_facts(candidate, original, text, job_text)
    assert [(x.role, x.period, x.bullets) for x in cleaned.experience] == [
        ("Senior Engineer", "2022 - Present", ["Directed the payments team"]),
        ("Engineer", "2019 - 2022", ["Engineered the billing service"]),
    ]


# ── guard, level, json parsing ──
def test_guard_keeps_original_bullets_when_most_rewrites_fail(resume_text, job_text):
    original = parse_resume(resume_text)
    candidate = Resume.model_validate({"experience": [{"company": "Acme Corp", "bullets": ["Scaled Kafka to 9000 nodes", "Led Kubernetes migration"]}]})
    cleaned, warnings = enforce_facts(candidate, original, resume_text, job_text)
    assert cleaned.experience[0].bullets == original.experience[0].bullets
    assert any("original bullets" in w for w in warnings)


def test_guard_allows_the_jobs_wording_but_not_new_hard_skills(resume_text):
    job = "Backend engineer. You will own services end to end. Services must be reliable. Communication matters. Terraform required."
    original = parse_resume(resume_text)
    candidate = Resume.model_validate({"experience": [{"company": "Acme Corp", "bullets": [
        "Owned payment services in Python handling 2M requests a day",  # echoes "services": fine
        "Improved communication by mentoring 3 junior engineers",  # soft skill wording: fine
        "Cut p95 latency by 38% with caching on AWS, provisioned with Terraform",  # new tool: not fine
    ]}]})
    cleaned, warnings = enforce_facts(candidate, original, resume_text, job)
    bullets = cleaned.experience[0].bullets
    assert bullets[0].startswith("Owned payment services") and bullets[1].startswith("Improved communication")
    assert not any("Terraform" in b for b in bullets) and any("38%" in b for b in bullets)
    # One warning for the dropped tool, one because the candidate left Beta Labs out and it was restored.
    assert "terraform" in warnings[0] and "Restored" in warnings[1] and len(warnings) == 2


def test_guard_passes_clean_input_untouched(resume_text, job_text):
    original = parse_resume(resume_text)
    cleaned, warnings = enforce_facts(Resume.model_validate(GOOD), original, resume_text, job_text)
    assert warnings == [] and cleaned.experience[1].bullets == GOOD["experience"][1]["bullets"]


def test_infer_level(resume_text):
    r = parse_resume(resume_text)
    assert infer_level(r, "Senior Staff Engineer wanted") == "senior"
    assert infer_level(r, "Graduate internship programme") == "entry"
    assert infer_level(r, "Backend engineer for payments") == "mid"
    assert infer_level(Resume(), "Backend engineer for payments") == "entry"


def test_parse_json_object_tolerates_fences_and_chatter():
    assert parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Here you go: {"a": {"b": 2}} hope it helps') == {"a": {"b": 2}}
    with pytest.raises(LLMError):
        parse_json_object("nope")
