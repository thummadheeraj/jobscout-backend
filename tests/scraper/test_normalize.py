from __future__ import annotations

import pytest

from app.scraper.jscompat import now_ms, parse_date_ms
from app.scraper.normalize import clean_text, extract_tags, html_to_text, infer_experience_level, infer_job_type, is_job_fresh, parse_salary, sanitize_date

from .conftest import iso_ago


@pytest.mark.parametrize(
    "text, expected",
    [
        (None, "full-time"),
        ("", "full-time"),
        ("Software Engineer", "full-time"),
        ("Part-time barista", "part-time"),
        ("part time", "part-time"),
        ("Parttime", "part-time"),
        ("PT nurse", "part-time"),
        ("Contract developer", "contract"),
        ("Freelance writer", "contract"),
        ("Temporary cover", "contract"),
        ("Software Engineering Intern", "internship"),
        ("Summer internship", "internship"),
        ("Co-op student", "internship"),
        ("coop placement", "internship"),
        ("Remote Software Engineer", "remote"),
        ("You can work from home", "remote"),
        ("WFH friendly", "remote"),
        ("A distributed team", "remote"),
        ("Full-time, permanent", "full-time"),
        # order: the first pattern in the list wins
        ("Part-time contract, remote", "part-time"),
        ("Remote contract role", "contract"),
        ("Remote internship", "internship"),
        # word boundaries
        ("International contractor options", "full-time"),
    ],
)
def test_infer_job_type(text, expected):
    assert infer_job_type(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        (None, "mid"),
        ("", "mid"),
        ("Software Engineer", "mid"),
        ("VP of Engineering", "executive"),
        ("Vice President, Product", "executive"),
        ("Chief Technology Officer", "executive"),
        ("CTO", "executive"),
        ("Engineering Manager", "lead"),
        ("Tech Lead", "lead"),
        ("Head of Data", "lead"),
        ("Director of Platform", "lead"),
        ("Senior Engineer", "senior"),
        ("Sr. Engineer", "senior"),
        ("Sr Engineer", "senior"),
        ("Staff Engineer", "senior"),
        ("Principal Architect", "senior"),
        ("Junior Developer", "entry"),
        ("Jr. Developer", "entry"),
        ("Entry-level analyst", "entry"),
        ("entry level analyst", "entry"),
        ("New Grad Software Engineer", "entry"),
        ("Graduate programme", "entry"),
        # order: the first pattern in the list wins
        ("Senior Engineering Manager", "lead"),
        ("VP, Senior Staff", "executive"),
        ("Junior member of staff", "senior"),
        # word boundaries
        ("Misleading leadership seniority", "mid"),
    ],
)
def test_infer_experience_level(text, expected):
    assert infer_experience_level(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("", (None, None)),
        (None, (None, None)),
        ("$120k - $180k", (120000, 180000)),
        ("Pay: $120,000 - $180,000 a year", (120000, 180000)),
        ("$120K–$180K", (120000, 180000)),  # en dash
        ("$120k — 180k", (120000, 180000)),  # em dash, second $ optional
        ("3 to 5 years", (None, None)),
        ("3 - 5 years", (None, None)),  # no $ sign
        ("$150k", (150000, 150000)),
        ("$15 K", (15000, 15000)),
        ("$5k", (None, None)),  # below the $10k sanity floor
        ("$1500k", (None, None)),  # 1500 is not scaled and fails the floor
        ("$5 - $8", (None, None)),
        ("$2,000,000 - $3,000,000", (None, None)),  # above the $1M ceiling
        ("Earn $200k-$2,500k", (200000, 200000)),  # range rejected, single value still matches
        ("$, - $,", (None, None)),  # captures with no digits (NaN in the TS)
        # Quirks of the TS, kept as they are:
        ("$150,000", (None, None)),  # a single value needs a k suffix
        ("$50 - $70 per hour", (50000, 70000)),  # hourly rates are read as thousands
    ],
)
def test_parse_salary(text, expected):
    assert parse_salary(text) == {"min": expected[0], "max": expected[1]}


@pytest.mark.parametrize(
    "title, description, expected",
    [
        (None, None, []),
        ("React Developer", "TypeScript and Node.js on AWS", ["React", "TypeScript", "Node.js", "AWS"]),
        ("C++ / C# developer", ".NET shop", ["C++", "C#", ".NET"]),
        # Quirk kept from the TS: plain substring matching
        ("Googler", "", ["Go"]),
        ("JavaScript", None, ["JavaScript", "Java"]),
        (
            "Engineer",
            "react typescript javascript python go rust node.js next.js vue angular django rails",
            ["React", "TypeScript", "JavaScript", "Python", "Java", "Go", "Rust", "Node.js", "Next.js", "Vue"],  # capped at 10
        ),
    ],
)
def test_extract_tags(title, description, expected):
    assert extract_tags(title, description) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        (None, ""),
        ("", ""),
        ("  a \n\t b  ", "a b"),
        ("a  b", "a b"),  # JS \s covers the no-break space
    ],
)
def test_clean_text(text, expected):
    assert clean_text(text) == expected


@pytest.mark.parametrize(
    "html, expected",
    [
        (None, ""),
        ("", ""),
        ("<p>Hello</p><p>World</p>", "Hello\n\nWorld"),
        ("Line1<br>Line2<br/>Line3<BR />Line4", "Line1\nLine2\nLine3\nLine4"),
        ("<ul><li>One</li><li class='x'>Two</li></ul>", "• One\n\n• Two"),
        ("<span>a</span><b>b</b>", "a b"),  # inline tags become spaces
        ("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;", "Hi & bye"),  # double-encoded (Greenhouse)
        ("A&nbsp;B &#8217;s &#x2019; &quot;q&quot; &#39;s&#39; &#x200b;z", "A B s \"q\" 's' z"),
        ("<div>  x  </div>\n\n\n\n<div>y</div>", "x\n\ny"),
        ("<H2>Title</H2>text", "Title\ntext"),
        # Quirk kept from the TS: decoded &lt; ... &gt; pairs are then stripped as if they were a tag
        ("1 &lt; 2 &amp;&amp; 3 &gt; 2", "1 2"),
    ],
)
def test_html_to_text(html, expected):
    assert html_to_text(html) == expected


@pytest.mark.parametrize(
    "date_str, expected",
    [
        ("2024-01-01T12:00:00-05:00", "2024-01-01T17:00:00.000Z"),
        ("2024-01-01T12:00:00.123456Z", "2024-01-01T12:00:00.123Z"),
        ("2024-03-05", "2024-03-05T00:00:00.000Z"),  # date-only is UTC in JS
        ("Mon, 01 Jan 2024 12:00:00 GMT", "2024-01-01T12:00:00.000Z"),
    ],
)
def test_sanitize_date_valid(date_str, expected):
    assert sanitize_date(date_str) == expected


@pytest.mark.parametrize("date_str", [None, "", "not a date"])
def test_sanitize_date_falls_back_to_now(date_str):
    result = sanitize_date(date_str)
    assert result.endswith("Z")
    assert abs(parse_date_ms(result) - now_ms()) < 5000


@pytest.mark.parametrize(
    "posted_at, expected",
    [
        (iso_ago(1), True),
        (iso_ago(47), True),
        (iso_ago(49), False),
        (iso_ago(24 * 30), False),
        ("not a date", True),  # unparseable dates are kept
    ],
)
def test_is_job_fresh(posted_at, expected):
    assert is_job_fresh(posted_at, 2) is expected
