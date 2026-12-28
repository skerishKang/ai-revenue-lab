"""Official KMA short-term forecast evidence for weather questions.

The region grid table comes from the data.go.kr guide workbook and is stored
with only region names and X/Y grid values. Requests use one fixed endpoint
and never expose the service key in evidence, errors, logs or screen data.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote, urlencode

from padiem_ai_core.contracts import Evidence
from padiem_ai_core.dispatch_preinstruction import ASIA_SEOUL, server_wall_clock
from padiem_ai_core.grounding_runtime import (
    GroundingPolicy,
    GroundingRuntimeError,
    PreparedGrounding,
    prepare_combined_grounding_context,
)
from padiem_ai_core.search_decision import NOUN_PARTICLES, asks_weather_forecast

from . import httpx_compat as httpx
from .native_calendar_when import days_in

KMA_SERVICE_KEY_ENV = "PADIEM_CHAT_KMA_SERVICE_KEY"
KMA_ENDPOINT = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"
KMA_SOURCE_URL = "https://www.data.go.kr/data/15084084/openapi.do"
KMA_REQUEST_TIMEOUT_SECONDS = 4.0  # tier-limit-keep: 4 물리 보호 공식 예보 요청 전체 제한 시간
_PUBLICATION_HOURS = (2, 5, 8, 11, 14, 17, 20, 23)
_PUBLICATION_DELAY = timedelta(minutes=10)
_MISSING_NUMBER = 900
_PROVINCE_SUFFIXES = ("특별자치시", "특별자치도", "특별시", "광역시", "도")
_LEVEL2_SUFFIXES = ("도", "시", "군", "구")
_NEEDED_CATEGORIES = frozenset({"TMN", "TMX", "SKY", "PTY", "POP"})
_SKY_TEXT = {"1": "맑음", "3": "구름많음", "4": "흐림"}
_PTY_TEXT = {"0": "없음", "1": "비", "2": "비/눈", "3": "눈", "4": "소나기"}
_WEEKDAYS = "월화수목금토일"
_SECRET_LOGGERS = ("httpx", "httpx._client", "httpcore")


class _SecretFilter(logging.Filter):
    def __init__(self, secret: str) -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            return True
        if self._secret and self._secret in message:
            record.msg = message.replace(self._secret, "[redacted]")
            record.args = ()
        return True


@dataclass(frozen=True, slots=True)
class ResolvedRegion:
    sido: str
    sigungu: str
    dong: str
    x: int
    y: int
    label: str


@dataclass(frozen=True, slots=True)
class _RegionUnit:
    level: int
    region: ResolvedRegion
    variants: tuple[str, ...]
    kind: str
    right_mode: str


@dataclass(frozen=True, slots=True)
class _AliasUnit:
    region: ResolvedRegion
    variants: tuple[str, ...]
    is_province: bool


@dataclass(frozen=True, slots=True)
class _RegionTable:
    units: tuple[_RegionUnit, ...]
    aliases: tuple[_AliasUnit, ...]


@dataclass(frozen=True, slots=True)
class _Match:
    region: ResolvedRegion
    variant: str
    kind: str
    level: int


@dataclass(frozen=True, slots=True)
class _Reading:
    category: str
    date: str
    time: str
    value: Any


@dataclass(frozen=True, slots=True)
class _Page:
    readings: tuple[_Reading, ...]
    total_count: int
    item_count: int


_REGION_TABLE: _RegionTable | None = None
_FORECAST_CACHE: dict[tuple[int, int, str, str], tuple[_Reading, ...]] = {}
_CACHE_BASE: tuple[str, str] | None = None


def clear_weather_cache() -> None:
    global _CACHE_BASE
    _FORECAST_CACHE.clear()
    _CACHE_BASE = None


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text.casefold())


def _has_two_chars(value: str) -> bool:
    return bool(value[1:])


def _more_than_one(values: list[Any]) -> bool:
    return bool(values[1:])


def _compact_with_positions(text: str) -> tuple[str, tuple[int, ...]]:
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        if not char.isspace():
            chars.append(char)
            positions.append(index)
    return "".join(chars), tuple(positions)


def _province_variants(name: str) -> tuple[str, ...]:
    variants = {name}
    for suffix in _PROVINCE_SUFFIXES:
        if name.endswith(suffix):
            trimmed = name.removesuffix(suffix)
            if _has_two_chars(trimmed):
                variants.add(trimmed)
            break
    return tuple(v for v in variants if v)


def _alias_short(name: str) -> str:
    for suffix in _PROVINCE_SUFFIXES:
        if name.endswith(suffix):
            trimmed = name.removesuffix(suffix)
            if _has_two_chars(trimmed):
                return trimmed
            break
    return name


def _sigungu_variants(name: str) -> tuple[str, ...]:
    variants = {name}
    split = re.match(r"^(.+?시)(.+구)$", name)
    if split:
        city, rest = split.group(1), split.group(2)
        variants.add(city.removesuffix("시") + rest)
        variants.add(rest)
        rest_short = rest.removesuffix("구")
        if _has_two_chars(rest_short):
            variants.add(rest_short)
    for suffix in ("시", "군", "구"):
        if name.endswith(suffix):
            short = name.removesuffix(suffix)
            if _has_two_chars(short):
                variants.add(short)
            break
    return tuple(v for v in variants if _has_two_chars(v))


def _load_regions() -> _RegionTable:
    global _REGION_TABLE
    if _REGION_TABLE is not None:
        return _REGION_TABLE
    path = Path(__file__).with_name("kma_grid_regions.tsv")
    alias_rows: list[tuple[tuple[str, ...], str, str, str]] = []
    raw_rows: list[tuple[str, str, str, int, int]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# 별칭:"):
            parts = line.split(":", 1)[1].lstrip().split("\t")
            if parts[1:]:
                names = tuple(part.strip() for part in parts[0].split(",") if part.strip())
                sigungu = parts[2].strip() if parts[2:] else ""
                dong = parts[3].strip() if parts[3:] else ""
                if names:
                    alias_rows.append((names, parts[1].strip(), sigungu, dong))
            continue
        if line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 5:
            continue
        sido, sigungu, dong = parts[0].strip(), parts[1].strip(), parts[2].strip()
        raw_rows.append((sido, sigungu, dong, int(parts[3]), int(parts[4])))

    row_lookup = {
        (sido, sigungu, dong): (x, y)
        for sido, sigungu, dong, x, y in raw_rows
    }
    units: list[_RegionUnit] = []
    for sido, sigungu, dong, x, y in raw_rows:
        if not sigungu and not dong:
            region = ResolvedRegion(sido, "", "", x, y, sido)
            unit = _RegionUnit(1, region, _province_variants(sido), "explicit", "loose")
        elif sigungu and not dong:
            region = ResolvedRegion(sido, sigungu, "", x, y, f"{sido} {sigungu}")
            unit = _RegionUnit(2, region, _sigungu_variants(sigungu), "explicit", "level2")
        else:
            variants = (dong,) if _has_two_chars(dong) else ()
            if not variants:
                continue
            region = ResolvedRegion(sido, sigungu, dong, x, y, f"{sido} {sigungu} {dong}")
            unit = _RegionUnit(3, region, variants, "explicit", "dong")
        units.append(unit)

    explicit_cities = {
        (sido, sigungu) for sido, sigungu, dong, _x, _y in raw_rows
        if sigungu and not dong
    }
    split_groups: dict[tuple[str, str], list[tuple[str, str, str, int, int]]] = {}
    for sido, sigungu, dong, x, y in raw_rows:
        if dong or not sigungu:
            continue
        found = re.match(r"^(.+?시)(.+구)$", sigungu)
        if not found:
            continue
        city = found.group(1)
        if (sido, city) in explicit_cities:
            continue
        split_groups.setdefault((sido, city), []).append((sido, sigungu, "", x, y))
    for (sido, city), children in split_groups.items():
        avg_x = sum(child[3] for child in children) / len(children)
        avg_y = sum(child[4] for child in children) / len(children)
        best = sorted(children, key=lambda child: (
            (child[3] - avg_x) * (child[3] - avg_x) + (child[4] - avg_y) * (child[4] - avg_y),
            child[3], child[4], child[1],
        ))[0]
        region = ResolvedRegion(sido, city, "", best[3], best[4], f"{sido} {city}")
        units.append(_RegionUnit(
            2, region, _sigungu_variants(city), "synthetic", "level2",
        ))

    aliases: list[_AliasUnit] = []
    for names, target_sido, target_sigungu, target_dong in alias_rows:
        target = row_lookup.get((target_sido, target_sigungu, target_dong))
        if target is None:
            continue
        x, y = target
        is_province = not target_sigungu and not target_dong
        if is_province:
            label = target_sido
        else:
            label = f"{_alias_short(names[0])}({target_sido})"
        region = ResolvedRegion(target_sido, target_sigungu, target_dong, x, y, label)
        variants: set[str] = set()
        for name in names:
            variants.update(_province_variants(name))
        aliases.append(_AliasUnit(region, tuple(variants), is_province))
    _REGION_TABLE = _RegionTable(tuple(units), tuple(aliases))
    return _REGION_TABLE


def _suffix_boundary(remainder: str, suffixes: tuple[str, ...]) -> bool:
    for suffix in sorted(suffixes, key=len, reverse=True):
        if remainder.startswith(suffix):
            rest = remainder[len(suffix):]
            if not rest or not rest[0].isalnum():
                return True
    return False


def _left_ok(text: str, original_index: int) -> bool:
    if original_index == 0:
        return True
    return not text[original_index - 1].isalnum()


def _right_ok(text: str, next_index: int, mode: str) -> bool:
    if next_index >= len(text):
        return True
    char = text[next_index]
    if not char.isalnum():
        return True
    if mode == "loose":
        return True
    remainder = text[next_index:]
    if mode == "level2" and _suffix_boundary(remainder, _LEVEL2_SUFFIXES):
        return True
    return _suffix_boundary(remainder, NOUN_PARTICLES)


def _match_variant(
    variants: tuple[str, ...], text: str, normalized: str,
    positions: tuple[int, ...], right_mode: str,
) -> str | None:
    best = None
    for variant in variants:
        candidate = _normalize(variant)
        if not candidate:
            continue
        start = 0
        while True:
            index = normalized.find(candidate, start)
            if index < 0:
                break
            last = index + len(candidate) - 1
            if (_left_ok(text, positions[index])
                    and _right_ok(text, positions[last] + 1, right_mode)):
                if best is None or len(candidate) > len(best):
                    best = candidate
                break
            start = index + 1
    return best


def _collect_matches(
    table: _RegionTable, text: str, normalized: str, positions: tuple[int, ...],
) -> tuple[list[_Match], list[_Match], list[_Match], list[_Match]]:
    provinces: list[_Match] = []
    level2: list[_Match] = []
    level3: list[_Match] = []
    for unit in table.units:
        variant = _match_variant(unit.variants, text, normalized, positions, unit.right_mode)
        if variant is None:
            continue
        match = _Match(unit.region, variant, unit.kind, unit.level)
        if unit.level == 1:
            provinces.append(match)
        elif unit.level == 2:
            level2.append(match)
        else:
            level3.append(match)
    alias_provinces: list[_Match] = []
    alias_places: list[_Match] = []
    for alias in table.aliases:
        variant = _match_variant(alias.variants, text, normalized, positions, "alias")
        if variant is None:
            continue
        kind = "alias_province" if alias.is_province else "alias_place"
        match = _Match(alias.region, variant, kind, 1 if alias.is_province else 3)
        if alias.is_province:
            alias_provinces.append(match)
        else:
            alias_places.append(match)
    return provinces + alias_provinces, level2, level3, alias_places


def _unique_matches(matches: list[_Match]) -> list[_Match]:
    found: dict[tuple[str, str, str, int, int, str], _Match] = {}
    for match in matches:
        region = match.region
        key = (region.sido, region.sigungu, region.dong, region.x, region.y, region.label)
        previous = found.get(key)
        if previous is None or len(match.variant) > len(previous.variant):
            found[key] = match
    return list(found.values())


def _drop_synthetic(matches: list[_Match]) -> list[_Match]:
    explicit = [match for match in matches if match.kind != "synthetic"]
    kept = []
    for match in matches:
        if match.kind == "synthetic":
            has_child = any(
                other.region.sido == match.region.sido
                and other.region.sigungu != match.region.sigungu
                and other.region.sigungu.startswith(match.region.sigungu)
                for other in explicit
            )
            if has_child:
                continue
        kept.append(match)
    return _unique_matches(kept)


def _choose_explicit(level2: list[_Match], level3: list[_Match]) -> ResolvedRegion | None:
    level2 = _drop_synthetic(_unique_matches(level2))
    level3 = _unique_matches(level3)
    if level3:
        if level2:
            pairs = {(match.region.sido, match.region.sigungu) for match in level2}
            sidos = {match.region.sido for match in level2}
            related = [
                match for match in level3
                if (match.region.sido, match.region.sigungu) in pairs
                or match.region.sido in sidos
            ]
            if not related:
                return None
            level3 = related
        unique = _unique_matches(level3)
        return unique[0].region if len(unique) == 1 else None
    if level2:
        unique = _unique_matches(level2)
        return unique[0].region if len(unique) == 1 else None
    return None


def resolve_region(question: str) -> ResolvedRegion | None:
    if not isinstance(question, str) or not question.strip():
        return None
    table = _load_regions()
    text = " ".join(question.casefold().split())
    normalized, positions = _compact_with_positions(text)
    provinces, level2, level3, alias_spec = _collect_matches(
        table, text, normalized, positions,
    )
    provinces = _unique_matches(provinces)
    level2 = _unique_matches(level2)
    level3 = _unique_matches(level3)
    alias_spec = _unique_matches(alias_spec)

    if provinces:
        if _more_than_one(provinces):
            return None
        province = provinces[0]
        province_sido = province.region.sido
        level2_in = [match for match in level2 if match.region.sido == province_sido]
        level3_in = [match for match in level3 if match.region.sido == province_sido]
        outside = [
            match for match in level2 + level3
            if match.region.sido != province_sido
        ]
        alias_same = [match for match in alias_spec if match.region.sido == province_sido]
        alias_other = [match for match in alias_spec if match.region.sido != province_sido]
        if level2_in or level3_in:
            inside_variants = {
                _normalize(match.variant) for match in level2_in + level3_in
            }
            if any(_normalize(match.variant) not in inside_variants for match in outside):
                return None
            if any(_normalize(match.variant) not in inside_variants for match in alias_other):
                return None
            if level2_in and not level3_in:
                province_variant = _normalize(province.variant)
                if all(_normalize(match.variant) == province_variant for match in level2_in):
                    return province.region
            chosen = _choose_explicit(level2_in, level3_in)
            if chosen is not None:
                return chosen
            if alias_same:
                unique_alias = _unique_matches(alias_same)
                if len(unique_alias) == 1:
                    return unique_alias[0].region
                return None
            return province.region
        if outside or alias_other:
            return None
        if alias_same:
            unique_alias = _unique_matches(alias_same)
            if len(unique_alias) == 1:
                return unique_alias[0].region
            return None
        return province.region

    level2 = _drop_synthetic(level2)
    if alias_spec:
        unique_aliases = _unique_matches(alias_spec)
        if _more_than_one(unique_aliases):
            return None
        alias = unique_aliases[0]
        target_sido = alias.region.sido
        explicit = level2 + level3
        inside = [match for match in explicit if match.region.sido == target_sido]
        outside = [match for match in explicit if match.region.sido != target_sido]
        if inside:
            chosen = _choose_explicit(
                [match for match in level2 if match.region.sido == target_sido],
                [match for match in level3 if match.region.sido == target_sido],
            )
            if chosen is None:
                return None
            inside_variants = {_normalize(match.variant) for match in inside}
            alias_variant = _normalize(alias.variant)
            outside_other = [
                match for match in outside
                if _normalize(match.variant) != alias_variant
            ]
            if any(_normalize(match.variant) not in inside_variants
                   for match in outside_other):
                return None
            return chosen
        if explicit:
            if all(_normalize(match.variant) == _normalize(alias.variant)
                   for match in explicit):
                return alias.region
            return None
        return alias.region
    return _choose_explicit(level2, level3)


def latest_forecast_base(now: datetime | None = None) -> tuple[str, str]:
    moment = now or server_wall_clock()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(ASIA_SEOUL)
    published = local - _PUBLICATION_DELAY
    hours = [hour for hour in _PUBLICATION_HOURS if hour <= published.hour]
    if hours:
        base_hour = hours[-1]
        base_day = published.date()
    else:
        base_hour = _PUBLICATION_HOURS[-1]
        base_day = published.date() - timedelta(days=1)
    return base_day.strftime("%Y%m%d"), f"{base_hour:02d}00"


def _target_dates(question: str, today: date) -> tuple[date, ...] | None:
    said, days = days_in(question, today)
    if said and not days:
        return None
    if not days:
        return (today,)
    out: list[date] = []
    for day in days:
        current = day.start
        while current <= day.end:
            if current not in out:
                out.append(current)
            current += timedelta(days=1)
    return tuple(sorted(out))


def _parse_payload(payload: Any, nx: int, ny: int) -> _Page | None:
    if not isinstance(payload, dict):
        return None
    response = payload.get("response")
    if not isinstance(response, dict):
        return None
    header = response.get("header")
    if isinstance(header, dict):
        code = header.get("resultCode")
        if str(code).strip() not in {"00", "0"}:
            return None
    body = response.get("body")
    if not isinstance(body, dict):
        return None
    items = body.get("items")
    if isinstance(items, dict):
        items = items.get("item")
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or not items:
        return None
    readings: list[_Reading] = []
    for raw in items:
        if not isinstance(raw, dict):
            return None
        category = raw.get("category")
        if not isinstance(category, str) or not category.strip():
            return None
        if "nx" in raw and raw.get("nx") not in (None, "", nx, str(nx)):
            return None
        if "ny" in raw and raw.get("ny") not in (None, "", ny, str(ny)):
            return None
        if category not in _NEEDED_CATEGORIES:
            continue
        fcst_date = str(raw.get("fcstDate") or "").strip()
        fcst_time = str(raw.get("fcstTime") or "").strip()
        if not re.fullmatch(r"\d{8}", fcst_date) or not re.fullmatch(r"\d{4}", fcst_time):
            return None
        readings.append(_Reading(category, fcst_date, fcst_time, raw.get("fcstValue")))
    if not readings:
        return None
    total_raw = body.get("totalCount")
    if total_raw in (None, ""):
        total_count = len(items)
    else:
        try:
            total_count = int(total_raw)
        except (TypeError, ValueError):
            return None
        if total_count < 0:
            return None
    return _Page(tuple(readings), total_count, len(items))


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if not math.isfinite(number) or abs(number) >= _MISSING_NUMBER:
        return None
    return number


def _format_number(number: float) -> str:
    if number.is_integer():
        return str(int(number))
    return f"{number:.10f}".rstrip("0").rstrip(".")


def _code_text(value: Any, mapping: dict[str, str]) -> str | None:
    if value is None:
        return None
    text = str(value).strip().removesuffix(".0")
    return mapping.get(text)


def _day_slots(readings: tuple[_Reading, ...], key: str) -> dict[str, dict[str, Any]]:
    slots: dict[str, dict[str, Any]] = {}
    for item in readings:
        if item.date == key and item.category in {"SKY", "PTY", "POP"}:
            slots.setdefault(item.time, {})[item.category] = item.value
    return slots


def _day_lines(day: date, readings: tuple[_Reading, ...]) -> list[str] | None:
    key = day.strftime("%Y%m%d")
    day_readings = [item for item in readings if item.date == key]
    if not day_readings:
        return None
    tmn = None
    tmx = None
    for item in day_readings:
        if item.category == "TMN" and tmn is None:
            tmn = _number(item.value)
        elif item.category == "TMX" and tmx is None:
            tmx = _number(item.value)
    slots = _day_slots(readings, key)
    lines = [
        f"날짜: {day.isoformat()} ({_WEEKDAYS[day.weekday()]})",
        f"최저 기온: {_format_number(tmn) + '℃' if tmn is not None else '없음'}",
        f"최고 기온: {_format_number(tmx) + '℃' if tmx is not None else '없음'}",
        "시간대별 예보:",
    ]
    usable = tmn is not None or tmx is not None
    for time_key in sorted(slots):
        values = slots[time_key]
        sky = _code_text(values.get("SKY"), _SKY_TEXT)
        pty = _code_text(values.get("PTY"), _PTY_TEXT)
        pop = _number(values.get("POP"))
        if sky is not None or pty is not None or pop is not None:
            usable = True
        hour, minute = divmod(int(time_key), 100)
        lines.append(
            f"- {hour:02d}:{minute:02d} | 하늘: {sky or '없음'} | 비나 눈: {pty or '없음'} | "
            f"강수확률: {_format_number(pop) + '%' if pop is not None else '없음'}"
        )
    if not slots:
        lines.append("- 없음")
    return lines if usable else None


def _partial_end_note(
    day: date, readings: tuple[_Reading, ...],
) -> str | None:
    key = day.strftime("%Y%m%d")
    last_date = max(item.date for item in readings)
    if key != last_date:
        return None
    day_times = sorted(_day_slots(readings, key))
    if not day_times:
        return None
    other_times = [
        time_key for item in readings
        if item.date != key and item.category in {"SKY", "PTY", "POP"}
        for time_key in (item.time,)
    ]
    compare_max = max(other_times) if other_times else "2400"
    if int(day_times[-1]) >= int(compare_max):
        return None
    hour, _minute = divmod(int(day_times[-1]), 100)
    return f"이 날짜는 {hour}시까지만 예보가 있음"


def _build_snippet(
    region: ResolvedRegion,
    base_date: str,
    base_time: str,
    readings: tuple[_Reading, ...],
    targets: tuple[date, ...],
) -> str | None:
    try:
        base_day = datetime.strptime(base_date, "%Y%m%d").date()
    except ValueError:
        base_day = None
    if base_day is not None and base_time.isdigit():
        base_hour, base_minute = divmod(int(base_time), 100)
        base_display = f"{base_day.isoformat()} {base_hour:02d}:{base_minute:02d}"
    else:
        base_display = f"{base_date} {base_time}"
    lines = [
        "기상청 단기예보",
        f"지역: {region.label}",
        f"발표 시각: {base_display} ({base_time}, KST)",
    ]
    for day in targets:
        day_lines = _day_lines(day, readings)
        if day_lines is None:
            return None
        lines.append("")
        lines.extend(day_lines)
        note = _partial_end_note(day, readings)
        if note is not None:
            lines.append(note)
    lines.append("")
    lines.append(f"출처: 기상청 단기예보 ({KMA_SOURCE_URL})")
    return "\n".join(lines)


async def _stream_get_json(url: str, timeout_seconds: float) -> Any:
    async with httpx.AsyncClient(
        timeout=timeout_seconds, follow_redirects=False,
    ) as client:
        async with client.stream("GET", url) as response:
            if response.status_code != 200:
                return None
            chunks = []
            async for chunk in response.aiter_bytes():
                chunks.append(chunk)
    return json.loads(b"".join(chunks).decode("utf-8"))


async def _get_json(url: str, timeout_seconds: float, service_key: str) -> Any:
    filters = []
    for name in _SECRET_LOGGERS:
        logger = logging.getLogger(name)
        secret_filter = _SecretFilter(service_key)
        logger.addFilter(secret_filter)
        filters.append((logger, secret_filter))
    try:
        return await asyncio.wait_for(
            _stream_get_json(url, timeout_seconds), timeout=timeout_seconds,
        )
    except (asyncio.TimeoutError, httpx.HTTPError, ValueError, OSError, TypeError):
        return None
    finally:
        for logger, secret_filter in filters:
            logger.removeFilter(secret_filter)


def _request_url(
    region: ResolvedRegion, base_date: str, base_time: str,
    service_key: str, page_no: int,
) -> str:
    params = {
        "numOfRows": "1000",
        "pageNo": str(page_no),
        "dataType": "JSON",
        "base_date": base_date,
        "base_time": base_time,
        "nx": str(region.x),
        "ny": str(region.y),
    }
    return KMA_ENDPOINT + "?serviceKey=" + quote(service_key, safe="%") + "&" + urlencode(params)


async def _fetch_readings(
    region: ResolvedRegion, base_date: str, base_time: str,
    service_key: str, timeout_seconds: float,
) -> tuple[_Reading, ...] | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    page_no = 1
    readings: list[_Reading] = []
    received = 0
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return None
        url = _request_url(region, base_date, base_time, service_key, page_no)
        payload = await _get_json(url, remaining, service_key)
        if payload is None:
            return None
        page = _parse_payload(payload, region.x, region.y)
        if page is None:
            return None
        readings.extend(page.readings)
        received += page.item_count
        if received >= page.total_count:
            break
        if not page.item_count:
            return None
        page_no += 1
    return tuple(readings) if readings else None


async def _load_readings(
    region: ResolvedRegion, base_date: str, base_time: str, service_key: str,
) -> tuple[_Reading, ...] | None:
    global _CACHE_BASE
    base = (base_date, base_time)
    if _CACHE_BASE != base:
        _FORECAST_CACHE.clear()
        _CACHE_BASE = base
    key = (region.x, region.y, base_date, base_time)
    if key in _FORECAST_CACHE:
        return _FORECAST_CACHE[key]
    timeout_seconds = KMA_REQUEST_TIMEOUT_SECONDS
    readings = await _fetch_readings(
        region, base_date, base_time, service_key, timeout_seconds,
    )
    if readings is not None:
        _FORECAST_CACHE[key] = readings
    return readings


def weather_region_note(label: str) -> str:
    return (
        f"[날씨 지역] 이 예보는 질문의 말을 '{label}'으로 읽어 가져왔습니다. "
        "답의 첫머리에 이 지역 이름을 밝히세요. "
        "질문이 이 지역을 가리킨 것이 아니면(예: 운동 '수영', 사람 수 '이천 명') "
        "이 예보를 쓰지 말고 어느 지역인지 물으세요."
    )


async def prepare_weather_grounding(
    question: str,
    *,
    additional_system_context: str | None,
    max_total_context_chars: int | None,
    now: datetime | None = None,
    service_key: str | None = None,
) -> PreparedGrounding | None:
    if not isinstance(question, str) or not question.strip():
        return None
    moment = now or server_wall_clock()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(ASIA_SEOUL)
    said, days = days_in(question, local.date())
    if not asks_weather_forecast(question, dated=bool(said and days)):
        return None
    region = resolve_region(question)
    if region is None:
        return None
    targets = _target_dates(question, local.date())
    if not targets:
        return None
    key = (service_key if service_key is not None else os.getenv(KMA_SERVICE_KEY_ENV, "")).strip()
    if not key:
        return None
    base_date, base_time = latest_forecast_base(moment)
    readings = await _load_readings(region, base_date, base_time, key)
    if readings is None:
        return None
    snippet = _build_snippet(region, base_date, base_time, readings, targets)
    if snippet is None:
        return None
    evidence = Evidence(
        id=f"kma-forecast-{region.x}-{region.y}-{base_date}-{base_time}",
        title=f"기상청 단기예보 - {region.label}",
        snippet=snippet,
        retrieved_at=local.isoformat(),
        provider="kma",
        source_type="fetch",
        url=KMA_SOURCE_URL,
    )
    region_note = weather_region_note(region.label)
    context_with_region = (
        f"{additional_system_context}\n\n{region_note}"
        if additional_system_context else region_note
    )
    try:
        return prepare_combined_grounding_context(
            [evidence],
            additional_system_context=context_with_region,
            max_total_context_chars=max_total_context_chars,
            policy=GroundingPolicy(),
        )
    except GroundingRuntimeError:
        return None


__all__ = [
    "KMA_SERVICE_KEY_ENV",
    "KMA_SOURCE_URL",
    "clear_weather_cache",
    "latest_forecast_base",
    "prepare_weather_grounding",
    "resolve_region",
    "weather_region_note",
]
