"""Declarative special-date and holiday calendar resolver."""

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
import logging
import re
import tomllib
from typing import Any

WEEKDAY_NAMES: dict[str, int] = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

VALID_RULES = frozenset({"fixed", "nth_weekday", "easter", "weekday_on_day"})


def gregorian_easter(year: int) -> date:
    """Return Gregorian Easter Sunday for ``year`` (Anonymous Gregorian algorithm)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month = (h + ell - 7 * m + 114) // 31
    day = ((h + ell - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _parse_weekday(raw: Any) -> int:
    if isinstance(raw, int) and 0 <= raw <= 6:
        return raw
    if isinstance(raw, str):
        key = raw.strip().lower()
        if key in WEEKDAY_NAMES:
            return WEEKDAY_NAMES[key]
    raise ValueError(f"Invalid weekday {raw!r}; expected monday..sunday or 0..6.")


@dataclass(frozen=True)
class SpecialDate:
    """Single themed calendar entry loaded from special_dates.toml."""

    name: str
    rule: str
    category: str
    topic: str | None = None
    article: str | None = None
    difficulty: int | str = "easy"
    month: int | None = None
    day: int | None = None
    weekday: int | None = None
    nth: int | None = None
    offset_days: int = 0

    @property
    def slug(self) -> str:
        cleaned = re.sub(r"[^a-z0-9]+", "_", self.name.lower()).strip("_")
        return cleaned or "special"

    def matches(self, target_date: date) -> bool:
        """Return True if ``target_date`` satisfies this special date's rule."""
        if self.rule == "fixed":
            return target_date.month == self.month and target_date.day == self.day

        if self.rule == "nth_weekday":
            if target_date.month != self.month or target_date.weekday() != self.weekday:
                return False
            if self.nth is None or self.nth == 0:
                return False
            if self.nth > 0:
                return ((target_date.day - 1) // 7) + 1 == self.nth
            days_in_month = calendar.monthrange(target_date.year, target_date.month)[1]
            return ((days_in_month - target_date.day) // 7) + 1 == abs(self.nth)

        if self.rule == "easter":
            return target_date == gregorian_easter(target_date.year) + timedelta(
                days=self.offset_days
            )

        if self.rule == "weekday_on_day":
            if target_date.weekday() != self.weekday or target_date.day != self.day:
                return False
            if self.month is not None and target_date.month != self.month:
                return False
            return True

        return False

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SpecialDate":
        name = str(raw.get("name") or "").strip()
        rule = str(raw.get("rule") or "").strip().lower()
        topic = str(raw.get("topic")).strip() if raw.get("topic") is not None else None
        article = (
            str(raw.get("article")).strip() if raw.get("article") is not None else None
        )
        category = str(raw.get("category") or f"Holiday Special — {name}").strip()
        difficulty = raw.get("difficulty", "easy")

        if not name:
            raise ValueError("Special date entry is missing 'name'.")
        if rule not in VALID_RULES:
            raise ValueError(
                f"Special date '{name}' has unsupported rule '{rule}'. "
                f"Valid rules: {', '.join(sorted(VALID_RULES))}"
            )
        if not topic and not article:
            raise ValueError(
                f"Special date '{name}' must define either 'topic' or 'article'."
            )
        if topic and article:
            raise ValueError(
                f"Special date '{name}' cannot define both 'topic' and 'article'."
            )

        month: int | None = None
        day: int | None = None
        weekday: int | None = None
        nth: int | None = None
        offset_days = 0

        if rule == "fixed":
            month = int(raw["month"])
            day = int(raw["day"])
            if not (1 <= month <= 12 and 1 <= day <= 31):
                raise ValueError(
                    f"Special date '{name}' has invalid fixed date {month}/{day}."
                )
        elif rule == "nth_weekday":
            month = int(raw["month"])
            weekday = _parse_weekday(raw["weekday"])
            nth = int(raw["nth"])
            if not (1 <= month <= 12) or nth == 0 or abs(nth) > 5:
                raise ValueError(
                    f"Special date '{name}' has invalid nth_weekday parameters."
                )
        elif rule == "easter":
            offset_days = int(raw.get("offset_days", 0))
        elif rule == "weekday_on_day":
            weekday = _parse_weekday(raw["weekday"])
            day = int(raw["day"])
            if not (1 <= day <= 31):
                raise ValueError(
                    f"Special date '{name}' has invalid day {day} for weekday_on_day."
                )
            if raw.get("month") is not None:
                month = int(raw["month"])
                if not (1 <= month <= 12):
                    raise ValueError(
                        f"Special date '{name}' has invalid month {month}."
                    )

        return cls(
            name=name,
            rule=rule,
            category=category,
            topic=topic,
            article=article,
            difficulty=difficulty,
            month=month,
            day=day,
            weekday=weekday,
            nth=nth,
            offset_days=offset_days,
        )


class DateSchedule:
    """Ordered collection of SpecialDate rules; first match wins."""

    def __init__(self, entries: list[SpecialDate] | None = None):
        self.entries: list[SpecialDate] = list(entries or [])

    def match(self, target_date: date) -> SpecialDate | None:
        for entry in self.entries:
            if entry.matches(target_date):
                return entry
        return None

    def list_matches_for_year(self, year: int) -> list[tuple[date, SpecialDate]]:
        matches: list[tuple[date, SpecialDate]] = []
        current = date(year, 1, 1)
        end = date(year, 12, 31)
        while current <= end:
            matched = self.match(current)
            if matched is not None:
                matches.append((current, matched))
            current += timedelta(days=1)
        return matches

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "DateSchedule":
        entries: list[SpecialDate] = []
        for raw in data.get("special_date", []):
            try:
                entries.append(SpecialDate.from_dict(raw))
            except (KeyError, TypeError, ValueError) as exc:
                logging.error("Skipping invalid special_date entry %r: %s", raw, exc)
        return cls(entries)

    @classmethod
    def from_toml(cls, path: str) -> "DateSchedule":
        with open(path, "rb") as file:
            data = tomllib.load(file)
        return cls.from_dict(data)
