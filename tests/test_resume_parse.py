from app.services.resume_parse import parse_resume, resume_to_text


def test_parses_a_standard_resume(resume_text):
    r = parse_resume(resume_text)
    assert r.name == "Priya Sharma"
    assert "priya@example.com" in r.contact
    assert r.summary == "Backend engineer with 6 years building payment systems."
    assert r.skills == ["Go", "SQL", "Python", "AWS", "Docker"]
    assert [(x.role, x.company, x.period) for x in r.experience] == [
        ("Backend Engineer", "Acme Corp", "2021 - Present"),
        ("Software Engineer", "Beta Labs", "2018 - 2021"),
    ]
    assert r.experience[0].bullets[2] == "Cut p95 latency by 38% with caching on AWS"
    assert r.education == ["B.S. Computer Science, UT Austin, 2018"]
    assert r.sections[0].title == "PROJECTS" and r.sections[0].lines == ["Resume Matcher - open-source ATS scorer"]


def test_header_variants():
    text = (
        "A B\na@b.co\n\nWORK EXPERIENCE:\n"
        "Acme Corp — Senior Engineer  Jan 2021 - Present\n- Led things\n"
        "Beta Labs\nSoftware Engineer | Jun 2018 – Dec 2020\n• Shipped\n"
        "Data Analyst\nGamma Inc, 2016 - 2018\n* Built dashboards\n"
    )
    got = [(x.role, x.company, x.period) for x in parse_resume(text).experience]
    assert got == [
        ("Senior Engineer", "Acme Corp", "Jan 2021 - Present"),
        ("Software Engineer", "Beta Labs", "Jun 2018 – Dec 2020"),
        ("Data Analyst", "Gamma Inc", "2016 - 2018"),
    ]


def test_skill_labels_are_dropped_and_duplicates_removed():
    r = parse_resume("X Y\n\nSKILLS\nLanguages: Python, Go\nCloud: AWS | Docker\n- python\n")
    assert r.skills == ["Python", "Go", "AWS", "Docker"]


def test_wrapped_bullet_lines_are_joined():
    r = parse_resume("X Y\n\nEXPERIENCE\nEngineer, Acme (2020 - 2021)\n- Built a thing that\n  spans two lines\n")
    assert r.experience[0].bullets == ["Built a thing that spans two lines"]


def test_text_without_headings_is_kept_not_dropped():
    r = parse_resume("Jane Doe\njane@x.io\nI built many things over ten years in several companies.\nMore details here about the work I did.")
    assert r.name == "Jane Doe"
    assert r.sections and "ten years" in " ".join(r.sections[0].lines)


def test_round_trip_keeps_every_fact(resume_text):
    text = resume_to_text(parse_resume(resume_text))
    for fact in ("Priya Sharma", "Acme Corp", "2021 - Present", "38%", "2M requests", "UT Austin", "Resume Matcher", "Docker"):
        assert fact in text


def test_empty_input_does_not_crash():
    r = parse_resume("")
    assert r.name == "" and r.experience == []
