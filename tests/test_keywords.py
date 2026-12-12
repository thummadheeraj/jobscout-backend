from datetime import datetime

import pytest

from app.services.keywords import check_experience, check_resume, count_term

JOB = (
    "We need a Machine Learning Engineer. Strong Python, PyTorch and AWS skills. Kubernetes and CI/CD required. "
    "Experience with REST APIs, Docker, and strong communication. Java is a plus. Mentoring junior engineers. "
    "Kafka pipelines, kafka streaming."
)
RESUME = "ML engineer. Built Python and PyTorch models on AWS with Docker. Wrote JavaScript services and REST API endpoints. Mentored two engineers. Excellent communication."


def test_matches_the_browser_checker_exactly():
    # Expected values were produced by running src/components/ats/keywords.js in jobscout-frontend on the same input.
    r = check_resume(RESUME, JOB)
    assert r["score"] == 67
    assert r["matched"] == ["python", "aws", "docker", "machine learning", "pytorch", "rest", "api", "communication", "mentoring"]
    assert r["missing"] == ["kafka", "java", "kubernetes", "ci/cd"]
    assert r["total"] == 13


def test_java_does_not_match_javascript():
    assert count_term("i write javascript", "java") == 0
    assert count_term("i write java and c++", "java") == 1
    assert count_term("c++ and c# and .net", "c++") == 1


def test_acronym_and_full_term_are_one_keyword():
    r = check_resume("I use k8s daily", "Kubernetes experience required")
    assert r["matched"] == ["kubernetes"] and r["score"] == 100


def test_categories_report_weighted_coverage():
    r = check_resume(RESUME, JOB)
    cats = {c["name"]: c for c in r["categories"]}
    assert cats["Languages"] == {"name": "Languages", "matched": 1, "total": 2, "pct": 50}
    assert cats["AI & Data"]["pct"] == 100


def test_no_keywords_gives_zero_not_an_error():
    r = check_resume("anything", "the and of to")
    assert r == {"score": 0, "categories": [], "matched": [], "missing": [], "total": 0, "experience": None}


def test_repeated_plain_words_count_as_other_keywords():
    r = check_resume("I know salesforce well", "Salesforce admin needed. Salesforce flows. Zendesk and zendesk macros.")
    assert "salesforce" in r["matched"] and "zendesk" in r["missing"]


# Expected values were produced by running checkExperience from keywords.js on the same inputs with the same date.
NOW = datetime(2026, 12, 7)
EXPERIENCE_CASES = [
    ("Jane\n\nEXPERIENCE\nEngineer, Acme (Jan 2025 - Present)\n- did things\n\nEDUCATION\nBS, 2020 - 2024", "Requirements: 3 years experience required in Python.", {"required": 3, "found": 2, "meets": False}),
    ("Backend engineer with 6 years of experience.", "Must have 3+ yrs experience.", {"required": 3, "found": 6, "meets": True}),
    ("X\n\nWork Experience\nA, B (2021 - Present)\n- x\nC, D (2018 - 2021)\n- y\n\nEducation\nBS 2014 - 2018", "3-5 years of experience. 1 year AWS.", {"required": 3, "found": 9, "meets": True}),
    ("anything 2020 - 2022", "Great job with snacks.", None),
    ("I like computers.", "Five years of experience needed.", {"required": 5, "found": None, "meets": None}),
    ("X\n\nEXPERIENCE\nA (Jan 2020 - Dec 2022)\nB (Jun 2021 - Jun 2023)\n", "4 years required", {"required": 4, "found": 3.5, "meets": False}),
    ("X\n\nEXPERIENCE\nA 06/2018 - 12/2020\n", "2 years", {"required": 2, "found": 2.6, "meets": True}),
    ("X\n\nEDUCATION\nBS 2022 - 2026\n\nPROJECTS\nthing", "3 years experience", {"required": 3, "found": None, "meets": None}),
    ("Engineer with 4 years of experience", "We have been 15 years in business. You need 3 years of experience.", {"required": 3, "found": 4, "meets": True}),
    ("4 yrs experience", "Minimum 2 years. Great team.", {"required": 2, "found": 4, "meets": True}),
]


@pytest.mark.parametrize("resume, job, expected", EXPERIENCE_CASES)
def test_experience_check_matches_the_browser_checker(resume, job, expected):
    assert check_experience(resume, job, NOW) == expected


def test_education_dates_are_not_counted_as_experience():
    resume = "X\n\nEXPERIENCE\nIntern, Acme (Jun 2025 - Aug 2025)\n\nEDUCATION\nBS 2016 - 2025"
    assert check_experience(resume, "5 years of experience required", NOW) == {"required": 5, "found": 0.3, "meets": False}


def test_check_resume_includes_the_experience_result():
    r = check_resume("Engineer with 2 years of experience in Python", "Python developer, 3 years of experience required. Python.")
    assert r["experience"] == {"required": 3, "found": 2, "meets": False}
