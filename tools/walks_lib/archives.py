"""Year, month, and day calendar archive builder (data/generated/archives.json)."""

from __future__ import annotations

import calendar
import collections
import json
import re
from datetime import date as dt_date, datetime, timezone
from pathlib import Path
from typing import Dict, List


def build_archives(
    posts: List[Dict],
    staging: bool,
    gen_data: Path,
) -> None:
    """Compute and write data/generated/archives.json."""
    # 5b. Year, Month, and Day calendar archives (data/generated/archives.json)
    now_utc = datetime.now(timezone.utc)

    def _is_future_post(date_str: str) -> bool:
        try:
            dt = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt > now_utc
        except Exception:
            return False

    archive_posts = [
        p
        for p in posts
        if not p["unpublished"]
        and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p["date_ymd"])
        and (staging or not _is_future_post(p["date"]))
    ]

    posts_by_day: Dict[str, List[Dict]] = collections.defaultdict(list)
    posts_by_month: Dict[str, List[Dict]] = collections.defaultdict(list)
    posts_by_year: Dict[str, List[Dict]] = collections.defaultdict(list)
    for p in archive_posts:
        ymd = p["date_ymd"]
        ym = ymd[:7]
        yr = ymd[:4]
        posts_by_day[ymd].append(p)
        posts_by_month[ym].append(p)
        posts_by_year[yr].append(p)

    sorted_days = sorted(posts_by_day.keys())
    sorted_months = sorted(posts_by_month.keys())
    sorted_years = sorted(posts_by_year.keys())

    cal = calendar.Calendar(firstweekday=6)  # Sunday-first, matching old MT calendar

    def _build_month_weeks(y_int: int, m_int: int) -> List[List[Dict]]:
        weeks = []
        for week in cal.monthdayscalendar(y_int, m_int):
            row = []
            for d_int in week:
                if d_int == 0:
                    row.append({"day": 0, "url": "", "count": 0})
                else:
                    ymd = f"{y_int:04d}-{m_int:02d}-{d_int:02d}"
                    cnt = len(posts_by_day.get(ymd, ()))
                    row.append(
                        {
                            "day": d_int,
                            "url": f"/{y_int:04d}/{m_int:02d}/{d_int:02d}/" if cnt else "",
                            "count": cnt,
                        }
                    )
            weeks.append(row)
        return weeks

    def _fmt_day_short(ymd: str) -> str:
        d_obj = dt_date.fromisoformat(ymd)
        return f"{d_obj.day} {calendar.month_abbr[d_obj.month]} {d_obj.year}"

    def _fmt_day_long(ymd: str) -> str:
        d_obj = dt_date.fromisoformat(ymd)
        return f"{calendar.day_name[d_obj.weekday()]}, {d_obj.day} {calendar.month_name[d_obj.month]} {d_obj.year}"

    days_out: Dict[str, Dict] = {}
    for idx, ymd in enumerate(sorted_days):
        y_int, m_int, d_int = int(ymd[:4]), int(ymd[5:7]), int(ymd[8:10])
        prev_k = sorted_days[idx - 1] if idx > 0 else None
        next_k = sorted_days[idx + 1] if idx + 1 < len(sorted_days) else None
        days_out[ymd] = {
            "key": ymd,
            "year": y_int,
            "month": m_int,
            "day": d_int,
            "title": _fmt_day_long(ymd),
            "url": f"/{y_int:04d}/{m_int:02d}/{d_int:02d}/",
            "month_url": f"/{y_int:04d}/{m_int:02d}/",
            "month_label": f"{calendar.month_name[m_int]} {y_int}",
            "year_url": f"/{y_int:04d}/",
            "prev_url": f"/{prev_k[:4]}/{prev_k[5:7]}/{prev_k[8:10]}/" if prev_k else "",
            "prev_label": _fmt_day_short(prev_k) if prev_k else "",
            "next_url": f"/{next_k[:4]}/{next_k[5:7]}/{next_k[8:10]}/" if next_k else "",
            "next_label": _fmt_day_short(next_k) if next_k else "",
            "posts": [p["rel_path"] for p in posts_by_day[ymd]],
        }

    months_out: Dict[str, Dict] = {}
    for idx, ym in enumerate(sorted_months):
        y_int, m_int = int(ym[:4]), int(ym[5:7])
        prev_k = sorted_months[idx - 1] if idx > 0 else None
        next_k = sorted_months[idx + 1] if idx + 1 < len(sorted_months) else None
        months_out[ym] = {
            "key": ym,
            "year": y_int,
            "month": m_int,
            "name": calendar.month_name[m_int],
            "title": f"{calendar.month_name[m_int]} {y_int}",
            "url": f"/{y_int:04d}/{m_int:02d}/",
            "year_url": f"/{y_int:04d}/",
            "post_count": len(posts_by_month[ym]),
            "prev_url": f"/{prev_k[:4]}/{prev_k[5:7]}/" if prev_k else "",
            "prev_label": f"{calendar.month_name[int(prev_k[5:7])]} {int(prev_k[:4])}" if prev_k else "",
            "next_url": f"/{next_k[:4]}/{next_k[5:7]}/" if next_k else "",
            "next_label": f"{calendar.month_name[int(next_k[5:7])]} {int(next_k[:4])}" if next_k else "",
            "weeks": _build_month_weeks(y_int, m_int),
            "posts": [p["rel_path"] for p in posts_by_month[ym]],
        }

    years_out: Dict[str, Dict] = {}
    for idx, yr in enumerate(sorted_years):
        y_int = int(yr)
        prev_k = sorted_years[idx - 1] if idx > 0 else None
        next_k = sorted_years[idx + 1] if idx + 1 < len(sorted_years) else None
        year_months = []
        for m_int in range(1, 13):
            ym = f"{y_int:04d}-{m_int:02d}"
            m_cnt = len(posts_by_month.get(ym, ()))
            year_months.append(
                {
                    "month": m_int,
                    "name": calendar.month_name[m_int],
                    "url": f"/{y_int:04d}/{m_int:02d}/" if m_cnt else "",
                    "post_count": m_cnt,
                    "weeks": _build_month_weeks(y_int, m_int),
                }
            )
        day_cnt = sum(1 for d in sorted_days if d.startswith(yr + "-"))
        years_out[yr] = {
            "key": yr,
            "year": y_int,
            "url": f"/{yr}/",
            "post_count": len(posts_by_year[yr]),
            "day_count": day_cnt,
            "prev_url": f"/{prev_k}/" if prev_k else "",
            "prev_label": prev_k or "",
            "next_url": f"/{next_k}/" if next_k else "",
            "next_label": next_k or "",
            "months": year_months,
        }

    (gen_data / "archives.json").write_text(
        json.dumps(
            {
                "years_desc": list(reversed(sorted_years)),
                "years": years_out,
                "months": months_out,
                "days": days_out,
            },
            separators=(",", ":"),
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
