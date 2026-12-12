from __future__ import annotations

import pytest

from app.scraper.companies_loader import get_companies_for_scraping, is_valid_discovered_entry, merge_discovered


@pytest.mark.parametrize(
    "entry, expected",
    [
        ({"platform": "lever", "id": "acme", "name": "Acme", "jobs": 3}, True),
        ({"platform": "lever", "id": "", "name": "Acme", "jobs": 3}, False),
        ({"platform": "lever", "id": "acme", "name": "", "jobs": 3}, False),
        ({"platform": "lever", "id": "acme", "name": "Acme", "jobs": 0}, False),
        ({"platform": "lever", "id": "acme", "name": "Acme", "jobs": "12"}, False),  # Number.isFinite rejects strings
        ({"platform": "lever", "id": "acme", "name": "Acme"}, False),
        ({"platform": "lever", "id": "ab", "name": "Ab", "jobs": 3}, False),  # too short
        ({"platform": "lever", "id": "acme corp", "name": "Acme", "jobs": 3}, False),  # invalid character
        ({"platform": "lever", "id": " Help ", "name": "Help", "jobs": 3}, False),  # blocked id
    ],
)
def test_is_valid_discovered_entry(entry, expected):
    assert is_valid_discovered_entry(entry) is expected


def test_merge_discovered_orders_by_jobs_and_skips_known_ids():
    base = [{"id": "Acme", "name": "Acme"}]
    discovered = [
        {"platform": "lever", "id": "small", "name": "Small", "jobs": 2},
        {"platform": "lever", "id": "acme", "name": "acme again", "jobs": 500},  # already in base (case-insensitive)
        {"platform": "lever", "id": " big ", "name": " Big ", "jobs": 90},
        {"platform": "lever", "id": "big", "name": "Big dup", "jobs": 1},
        {"platform": "ashby", "id": "other", "name": "Other", "jobs": 9},
        {"platform": "lever", "id": "new", "name": "blocked", "jobs": 9},
    ]
    assert merge_discovered("lever", base, discovered) == [
        {"id": "Acme", "name": "Acme"},
        {"id": "big", "name": "Big"},
        {"id": "small", "name": "Small"},
    ]


def test_bundled_company_lists_load():
    companies = get_companies_for_scraping()
    assert set(companies) == {"greenhouse", "lever", "workday", "smartrecruiters", "ashby", "workable"}
    assert all(len(companies[k]) > 0 for k in companies)
    assert {"name", "subdomain", "instance", "site"} <= set(companies["workday"][0])
    ids = [c["id"].lower() for c in companies["greenhouse"]]
    assert "airbnb" in ids
    assert get_companies_for_scraping() is companies  # cached
