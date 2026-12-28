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
from padiem_ai_core.search_decision import asks_weather_forecast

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


@dataclass(frozen=True, slots=True)
class _RegionTable:
    units: tuple[_RegionUnit, ...]
    aliases: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Reading:
    category: str
    date: str
    time: str
    value: Any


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


def _province_variants(name: str) -> tuple[str, ...]:
    variants = {name}
    for suffix in _PROVINCE_SUFFIXES:
        if name.endswith(suffix):
            trimmed = name.removesuffix(suffix)
            if _has_two_chars(trimmed):
                variants.add(trimmed)
            break
    return tuple(v for v in variants if v)


def _sigungu_variants(name: str) -> tuple[str, ...]:
    variants = {name}
    split = re.match(r"^(.+?시)(.+)$", name)
    if split:
        city, rest = split.group(1), split.group(2)
        variants.add(city.removesuffix("시") + rest)
    if name.endswith(("구", "군")):
        short = name.removesuffix("구").removesuffix("군")
        if _has_two_chars(short):
            variants.add(short)
    return tuple(v for v in variants if _has_two_chars(v))


def _load_regions() -> _RegionTable:
    global _REGION_TABLE
    if _REGION_TABLE is not None:
        return _REGION_TABLE
    path = Path(__file__).with_name("kma_grid_regions.tsv")
    aliases: dict[str, str] = {}
    raw_rows: list[tuple[str, str, str, int, int]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# 별칭:"):
            parts = line.split(":", 1)[1].strip().split("\t")
            if parts[1:]:
                aliases[parts[0].strip()] = parts[1].strip()
            continue
        if line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 5:
            continue
        sido, sigungu, dong = parts[0].strip(), parts[1].strip(), parts[2].strip()
        raw_rows.append((sido, sigungu, dong, int(parts[3]), int(parts[4])))

    units: list[_RegionUnit] = []
    for sido, sigungu, dong, x, y in raw_rows:
        level = 3 if dong else 2 if sigungu else 1
        if level == 1:
            label = sido
            for alias, target in aliases.items():
                if target == sido and _normalize(alias) != _normalize(sido):
                    label = f"{alias}({sido})"
                    break
            variants = set(_province_variants(sido))
            for alias, target in aliases.items():
                if target == sido:
                    variants.update(_province_variants(alias))
                elif alias == sido:
                    variants.update(_province_variants(target))
            variants = tuple(sorted((v for v in variants if v), key=len, reverse=True))
        elif level == 2:
            label = f"{sido} {sigungu}"
            variants = _sigungu_variants(sigungu)
        else:
            label = f"{sido} {sigungu} {dong}"
            variants = (dong,) if dong[1:] else ()
        if not variants:
            continue
        region = ResolvedRegion(sido, sigungu, dong, x, y, label)
        units.append(_RegionUnit(level, region, variants))
    _REGION_TABLE = _RegionTable(tuple(units), aliases)
    return _REGION_TABLE


def _matching(units: list[_RegionUnit], level: int, normalized: str) -> list[ResolvedRegion]:
    found: dict[tuple[str, str, str, int, int], ResolvedRegion] = {}
    for unit in units:
        if unit.level != level:
            continue
        if any(variant in normalized for variant in unit.variants):
            region = unit.region
            found[(region.sido, region.sigungu, region.dong, region.x, region.y)] = region
    return list(found.values())


def _pick_unique(candidates: list[ResolvedRegion]) -> ResolvedRegion | None:
    if len(candidates) == 1:
        return candidates[0]
    return None


def resolve_region(question: str) -> ResolvedRegion | None:
    if not isinstance(question, str) or not question.strip():
        return None
    table = _load_regions()
    normalized = _normalize(question)
    units = list(table.units)
    level1 = _matching(units, 1, normalized)
    level2 = _matching(units, 2, normalized)
    level3 = _matching(units, 3, normalized)
    sidos1 = {item.sido for item in level1}
    if sidos1:
        level2 = [item for item in level2 if item.sido in sidos1]
    level3 = [
        item for item in level3
        if (not sidos1 or item.sido in sidos1)
        and (not level2 or (item.sido, item.sigungu) in {(r.sido, r.sigungu) for r in level2})
    ]
    if level3:
        return _pick_unique(level3)
    if level2:
        return _pick_unique(level2)
    if level1:
        return _pick_unique(level1)
    return None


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


def _parse_payload(payload: Any, nx: int, ny: int) -> tuple[_Reading, ...] | None:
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
    return tuple(readings) if readings else None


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


def _day_lines(day: date, readings: tuple[_Reading, ...], region: ResolvedRegion) -> list[str] | None:
    key = day.strftime("%Y%m%d")
    day_readings = [item for item in readings if item.date == key]
    if not day_readings:
        return None
    tmn = None
    tmx = None
    slots: dict[str, dict[str, Any]] = {}
    for item in day_readings:
        if item.category == "TMN" and tmn is None:
            tmn = _number(item.value)
        elif item.category == "TMX" and tmx is None:
            tmx = _number(item.value)
        elif item.category in {"SKY", "PTY", "POP"}:
            slots.setdefault(item.time, {})[item.category] = item.value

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
        day_lines = _day_lines(day, readings, region)
        if day_lines is None:
            return None
        lines.append("")
        lines.extend(day_lines)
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


def _request_url(region: ResolvedRegion, base_date: str, base_time: str, service_key: str) -> str:
    params = {
        "numOfRows": "1000",
        "pageNo": "1",
        "dataType": "JSON",
        "base_date": base_date,
        "base_time": base_time,
        "nx": str(region.x),
        "ny": str(region.y),
    }
    return KMA_ENDPOINT + "?serviceKey=" + quote(service_key, safe="%") + "&" + urlencode(params)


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
    payload = await _get_json(
        _request_url(region, base_date, base_time, service_key),
        timeout_seconds, service_key,
    )
    readings = _parse_payload(payload, region.x, region.y)
    if readings is not None:
        _FORECAST_CACHE[key] = readings
    return readings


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
    try:
        return prepare_combined_grounding_context(
            [evidence],
            additional_system_context=additional_system_context,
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
]
