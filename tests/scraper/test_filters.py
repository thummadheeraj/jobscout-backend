from __future__ import annotations

import pytest

from app.scraper.filters import filter_jobs, is_technical_role, is_us_or_canada

from .conftest import make_job


@pytest.mark.parametrize(
    "location, expected",
    [
        ("", True),  # nothing to filter on
        # passthrough prefixes
        ("Remote", True),
        ("remote - EMEA", True),
        ("Hybrid - London", True),
        ("Not specified", True),
        ("Multiple locations", True),
        # country names
        ("United States", True),
        ("Berlin or USA", True),
        ("U.S. only", True),
        ("Toronto, Canada", True),
        # exact parts: country code, state/province codes and names, cities
        ("US", True),
        ("us", True),
        ("San Francisco, CA", True),
        ("Raleigh; NC", True),
        ("Somewhere | tx", True),
        ("Vancouver, BC", True),
        ("New York", True),
        ("Ontario", True),
        ("NYC", True),
        ("  Seattle  ", True),
        ("Washington D.C.", True),
        ("Waterloo", True),
        # outside US/CA
        ("London, UK", False),
        ("Berlin, Germany", False),
        ("Paris", False),
        ("Sydney, Australia", False),
        ("Unknown", False),
        # Quirks kept from the TS: two-letter codes and names are ambiguous
        ("Bengaluru, IN", True),  # read as Indiana
        ("Lima, PE", True),  # read as Prince Edward Island
        ("Tbilisi, Georgia", True),
    ],
)
def test_is_us_or_canada(location, expected):
    assert is_us_or_canada(location) is expected


@pytest.mark.parametrize(
    "title, expected",
    [
        ("", False),
        ("Software Engineer", True),
        ("Senior Web Developer", True),
        ("COBOL Programmer", True),
        ("Embedded Firmware Specialist", True),
        ("Full-Stack Wizard", True),
        ("Frontend Lead", True),
        ("Back End Specialist", True),
        ("DevOps Specialist", True),
        ("SRE", True),
        ("Data Scientist", True),
        ("Machine Learning Researcher", True),
        ("ML Ops Lead", True),
        ("QA Analyst", True),
        ("Testing Automation Lead", True),
        ("iOS Lead", True),
        ("Cloud Architect", True),
        ("Security Analyst", True),
        ("Cybersecurity Lead", True),
        ("Systems Administrator", True),
        ("Database Administrator", True),
        ("Technical Lead", True),
        ("CTO", True),
        ("Product Manager", True),
        ("Technical Writer", True),
        ("Scrum Master", True),
        ("UX Researcher", True),
        ("Product Designer", True),
        ("Applied Scientist", True),
        ("Robotics Technician", True),
        ("IT Specialist", True),
        ("Account Executive", False),
        ("Recruiter", False),
        ("Marketing Manager", False),
        ("Data Entry Clerk", False),
        ("Product Marketing Manager", False),
        ("Graphic Designer", False),
        ("Quality Control Inspector", False),
        ("Registered Nurse", False),
        # Quirk kept from the TS: any title containing "engineer" counts
        ("Sales Engineer", True),
    ],
)
def test_is_technical_role(title, expected):
    assert is_technical_role(title) is expected


def test_filter_jobs_keeps_only_technical_us_ca_jobs():
    jobs = [
        make_job("Software Engineer", location="Austin, TX"),
        make_job("Software Engineer", location="Berlin, Germany"),
        make_job("Account Executive", location="Austin, TX"),
        make_job("Data Engineer", location="Remote"),
    ]
    kept = filter_jobs(jobs, "test")
    assert [(j["title"], j["location"]) for j in kept] == [("Software Engineer", "Austin, TX"), ("Data Engineer", "Remote")]
