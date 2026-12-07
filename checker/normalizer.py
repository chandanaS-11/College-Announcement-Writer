"""Rule-based extraction of required event facts from an announcement draft."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from schemas import EventRecord

_MONTH = (
    r"January|February|March|April|May|June|July|August|September|October|"
    r"November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec"
)
_DATE_PATTERNS = (
    re.compile(rf"\b(\d{{1,2}})\s+({_MONTH})\s*,?\s*((?:19|20)\d{{2}})\b", re.I),
    re.compile(rf"\b({_MONTH})\s+(\d{{1,2}}),?\s*((?:19|20)\d{{2}})\b", re.I),
    re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b"),
)
_TIME = r"\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)"
_TIME_RANGE = re.compile(rf"\b({_TIME})\s*(?:to|until|through|[-\u2013\u2014])\s*({_TIME})\b", re.I)
_TIME_TOKEN = re.compile(rf"\b({_TIME})\b", re.I)


def normalize_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _canonical_date(day: str, month: str, year: str) -> str | None:
    for pattern in ("%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(f"{day} {month} {year}", pattern).date().isoformat()
        except ValueError:
            continue
    return None


def _date_matches(text: str) -> list[tuple[int, int, str]]:
    matches: list[tuple[int, int, str]] = []
    for pattern in _DATE_PATTERNS:
        for match in pattern.finditer(text):
            if pattern is _DATE_PATTERNS[0]:
                canonical = _canonical_date(match.group(1), match.group(2), match.group(3))
            elif pattern is _DATE_PATTERNS[1]:
                canonical = _canonical_date(match.group(2), match.group(1), match.group(3))
            else:
                try:
                    canonical = datetime.strptime(match.group(0), "%Y-%m-%d").date().isoformat()
                except ValueError:
                    canonical = None
            if canonical:
                matches.append((match.start(), match.end(), canonical))
    return sorted(matches)


def normalize_date(value: str) -> str | None:
    matches = _date_matches(value)
    return matches[0][2] if matches else None


def normalize_time(value: str) -> str | None:
    match = _TIME_TOKEN.search(value)
    if not match:
        return None
    token = re.sub(r"\s+", "", match.group(1)).replace(".", "").upper()
    hour_text = re.match(r"\d{1,2}", token)
    if not hour_text:
        return None
    hour = int(hour_text.group())
    suffix = "AM" if "AM" in token else "PM"
    minute_match = re.search(r":(\d{2})", token)
    minute = int(minute_match.group(1)) if minute_match else 0
    if not 1 <= hour <= 12 or not 0 <= minute <= 59:
        return None
    return f"{hour:02d}:{minute:02d} {suffix}"


def normalize_time_range(value: str) -> str | None:
    match = _TIME_RANGE.search(value)
    if not match:
        return None
    start = normalize_time(match.group(1))
    end = normalize_time(match.group(2))
    if not start or not end:
        return None
    return f"{start} - {end}"


def normalize_fee(value: str) -> str | None:
    text = normalize_text(value).replace(",", "")
    if re.search(r"\bfree\b|\bno\s+(?:entry\s+)?fee\b|\bwithout\s+(?:any\s+)?charge\b", text):
        return "Free"
    amount = re.search(r"(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d{1,2})?)", text, re.I)
    if amount:
        try:
            number = float(amount.group(1))
        except ValueError:
            return None
        return "Free" if number == 0 else f"₹{amount.group(1)}"
    return None


def extract_facts(draft: str, record: EventRecord) -> dict[str, str | None]:
    """Extract canonical fact values; labels are preferred over prose heuristics."""
    text = re.sub(r"[*_`]", "", unicodedata.normalize("NFKC", draft))
    name_match = re.search(r"^\s*#{1,6}\s*(.+?)\s*$", text, re.M)
    if not name_match:
        name_match = re.search(r"\bevent(?:\s+name)?\s*[:\-]\s*([^\n,;.]+)", text, re.I)
    event_name = normalize_text(name_match.group(1).strip()) if name_match else None
    if not event_name and normalize_text(record.event_name) in normalize_text(text):
        event_name = normalize_text(record.event_name)
    date_matches = _date_matches(text)

    deadline_match: tuple[int, int, str] | None = None
    for match in date_matches:
        preceding = text[max(0, match[0] - 45) : match[0]].casefold()
        if re.search(r"register(?:ed|ing)?|registration|deadline|sign\s*up", preceding):
            deadline_match = match
    main_date = next((match for match in date_matches if match != deadline_match), None)

    range_match = _TIME_RANGE.search(text)
    time_range = normalize_time_range(range_match.group(0)) if range_match else None
    if not time_range:
        times = [normalize_time(match.group(0)) for match in _TIME_TOKEN.finditer(text)]
        times = [item for item in times if item]
        if len(times) >= 2:
            time_range = f"{times[0]} - {times[1]}"

    venue: str | None = None
    venue_match = re.search(r"\bvenue\s*[:\-]\s*([^\n,;.]+)", text, re.I)
    if venue_match:
        venue = venue_match.group(1).strip(" *_`")
    else:
        at_matches = list(re.finditer(r"\bat\s+([^\n,;.]+)", text, re.I))
        for at_match in reversed(at_matches):
            candidate = at_match.group(1).strip()
            if candidate and not re.fullmatch(_TIME, candidate, re.I):
                venue = candidate.strip(" *_`")
                break

    fee_patterns = (
        re.compile(
            r"\b(?:entry\s+fee|registration\s+fee|fee|admission|entry)\s*"
            r"(?:(?:is|:|will\s+be)\s*)?"
            r"(free|no\s+(?:entry\s+)?fee|(?:₹|rs\.?|inr)?\s*\d+(?:\.\d{1,2})?)",
            re.I,
        ),
        re.compile(r"\bfree\s+entry\b|\bno\s+(?:entry\s+)?fee\b", re.I),
    )
    fee: str | None = None
    for pattern in fee_patterns:
        fee_match = pattern.search(text)
        if fee_match:
            fee = normalize_fee(fee_match.group(0))
            if fee:
                break

    # A deadline is only recognized when its text is explicitly attached to
    # registration language, not merely because the event date is present.
    deadline = deadline_match[2] if deadline_match else None

    return {
        "event_name": event_name,
        "date": main_date[2] if main_date else None,
        "time_range": time_range,
        "venue": normalize_text(venue) if venue else None,
        "entry_fee": fee,
        "registration_deadline": deadline,
    }


def expected_facts(record: EventRecord) -> dict[str, str]:
    expected_time_range = (
        f"{normalize_time(record.start_time)} - {normalize_time(record.end_time)}"
    )
    start_date = normalize_date(record.date)
    deadline = normalize_date(record.registration_deadline)
    if not start_date or not deadline or "None" in expected_time_range:
        raise ValueError("The official event record contains an unsupported date or time format.")
    return {
        "event_name": normalize_text(record.event_name),
        "date": start_date,
        "time_range": expected_time_range,
        "venue": normalize_text(record.venue),
        "entry_fee": normalize_fee(record.entry_fee) or record.entry_fee,
        "registration_deadline": deadline,
    }


def extract_candidate_record_from_draft(
    draft: str,
    fallback: EventRecord,
) -> EventRecord:
    """Extract structured candidate event fields from edited draft text."""
    text = re.sub(r"[*_`]", "", unicodedata.normalize("NFKC", draft))

    labeled_name = re.search(r"\bevent(?:\s+name)?\s*[:\-]\s*([^\n]+)", text, re.I)
    heading_name = re.search(r"^\s*#{1,6}\s*(.+?)\s*$", text, re.M)
    event_name = (
        labeled_name.group(1).strip()
        if labeled_name and labeled_name.group(1).strip()
        else (
            heading_name.group(1).strip()
            if heading_name and heading_name.group(1).strip()
            else fallback.event_name
        )
    )

    date_matches = _date_matches(text)
    deadline_match: tuple[int, int, str] | None = None
    for match in date_matches:
        preceding = text[max(0, match[0] - 45) : match[0]].casefold()
        if re.search(r"register(?:ed|ing)?|registration|deadline|sign\s*up", preceding):
            deadline_match = match
    main_date = next((match for match in date_matches if match != deadline_match), None)

    event_date = (
        text[main_date[0] : main_date[1]].strip()
        if main_date
        else fallback.date
    )
    deadline_date = (
        text[deadline_match[0] : deadline_match[1]].strip()
        if deadline_match
        else fallback.registration_deadline
    )

    range_match = _TIME_RANGE.search(text)
    if range_match:
        start_time = normalize_time(range_match.group(1)) or fallback.start_time
        end_time = normalize_time(range_match.group(2)) or fallback.end_time
    else:
        tokens = [normalize_time(m.group(0)) for m in _TIME_TOKEN.finditer(text)]
        tokens = [t for t in tokens if t]
        if len(tokens) >= 2:
            start_time, end_time = tokens[0], tokens[1]
        else:
            start_time, end_time = fallback.start_time, fallback.end_time

    venue_match = re.search(r"\bvenue\s*[:\-]\s*([^\n]+)", text, re.I)
    if venue_match and venue_match.group(1).strip():
        venue = venue_match.group(1).strip().rstrip(".,;")
    else:
        venue = fallback.venue
        for at_match in reversed(list(re.finditer(r"\bat\s+([^\n,;.]+)", text, re.I))):
            candidate_venue = at_match.group(1).strip()
            if candidate_venue and not re.fullmatch(_TIME, candidate_venue, re.I):
                venue = candidate_venue
                break

    fee_label = re.search(
        r"\b(?:entry\s+fee|registration\s+fee|fee|admission)\s*[:\-]\s*([^\n]+)",
        text,
        re.I,
    )
    entry_fee = fallback.entry_fee
    if fee_label and fee_label.group(1).strip():
        raw_fee = fee_label.group(1).strip().rstrip(".,;")
        normalized = normalize_fee(raw_fee)
        entry_fee = normalized if normalized == "Free" else raw_fee
    else:
        extracted = extract_facts(draft, fallback)
        if extracted["entry_fee"]:
            entry_fee = extracted["entry_fee"]

    candidate = EventRecord(
        event_name=event_name,
        date=event_date,
        start_time=start_time,
        end_time=end_time,
        venue=venue,
        entry_fee=entry_fee,
        registration_deadline=deadline_date,
    )
    expected_facts(candidate)
    return candidate
