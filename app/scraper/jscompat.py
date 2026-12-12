"""Small shims that reproduce JavaScript behaviour the TypeScript scraper relies on.

Not a port of any TS module: regex flags, `String.trim`, `new Date(...)` and `toISOString`
have no exact Python equivalent, so the differences are handled once here.
"""
from __future__ import annotations

import math
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# Characters JS treats as whitespace in `\s` and `String.prototype.trim`.
JS_WHITESPACE = (
    "\t\n\v\f\r              "
    "    　﻿"
)
_JS_WS_CLASS = r"\t\n\v\f\r    -     　﻿"

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MAX_TIME_MS = 8.64e15  # JS Date range limit


def js_regex(pattern: str, flags: str = "") -> re.Pattern[str]:
    """Compile a JS regex source so it matches like JS does without the `u` flag.

    `\\b`, `\\w`, `\\d` and case-insensitivity are ASCII-only (re.ASCII); `\\s` is expanded to the
    JS whitespace set, which is wider than ASCII. The `g` flag is the caller's job (sub vs search).
    """
    out: list[str] = []
    in_class = False
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "\\" and i + 1 < len(pattern):
            nxt = pattern[i + 1]
            if nxt == "s":
                out.append(_JS_WS_CLASS if in_class else f"[{_JS_WS_CLASS}]")
            else:
                out.append(ch + nxt)
            i += 2
            continue
        if ch == "[" and not in_class:
            in_class = True
        elif ch == "]" and in_class:
            in_class = False
        out.append(ch)
        i += 1
    return re.compile("".join(out), re.ASCII | (re.IGNORECASE if "i" in flags else 0))


def js_trim(text: str) -> str:
    """`String.prototype.trim`."""
    return text.strip(JS_WHITESPACE)


def now_ms() -> int:
    """`Date.now()`."""
    return time.time_ns() // 1_000_000


def ms_to_iso(ms: float) -> str:
    """`new Date(ms).toISOString()`: UTC, millisecond precision, `Z` suffix. Raises on an invalid time."""
    if not math.isfinite(ms) or abs(ms) > _MAX_TIME_MS:
        raise ValueError("Invalid time value")  # JS throws RangeError here
    dt = _EPOCH + timedelta(milliseconds=math.trunc(ms))
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def now_iso() -> str:
    """`new Date().toISOString()`."""
    return ms_to_iso(now_ms())


_ISO_DATE = re.compile(
    r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?"
    r"(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?)?"
    r"\s*(Z|[+-]\d{2}:?\d{2})?$",
    re.ASCII,
)


def _to_ms(dt: datetime) -> int:
    return (dt - _EPOCH) // timedelta(milliseconds=1)


def parse_date_ms(value: object) -> float | None:
    """`new Date(value).getTime()`; None stands for NaN (an invalid date).

    Numbers are epoch milliseconds. Strings are parsed as ISO 8601 the way V8 does (date-only means
    UTC, date-time without an offset means local time), then as an RFC 2822 date. V8's looser
    fallback formats ("Jan 1, 2024") are not reproduced and count as invalid. A JSON null also
    counts as invalid here, whereas `new Date(null)` is the epoch.
    """
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) and abs(value) <= _MAX_TIME_MS else None
    if not isinstance(value, str):
        return None

    text = js_trim(value)
    match = _ISO_DATE.match(text)
    if match:
        year, month, day, hour, minute, second, fraction, offset = match.groups()
        try:
            dt = datetime(
                int(year), int(month or 1), int(day or 1),
                int(hour or 0), int(minute or 0), int(second or 0),
                int((fraction or "0")[:3].ljust(3, "0")) * 1000,
            )
            if offset in ("Z", "z"):
                dt = dt.replace(tzinfo=timezone.utc)
            elif offset:
                sign = -1 if offset[0] == "-" else 1
                digits = offset[1:].replace(":", "")
                dt = dt.replace(tzinfo=timezone(sign * timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))))
            elif hour is None:
                dt = dt.replace(tzinfo=timezone.utc)  # date-only forms are UTC in JS
            else:
                dt = dt.astimezone()  # no offset: local time, as in JS
            return _to_ms(dt)
        except (ValueError, OverflowError):
            return None
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return _to_ms(dt)
