"""Build compact AI context and local progress from saved practice records."""

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile


HISTORY_DAYS = 14
HISTORY_DATES = 5
PHONE_FILE = "音素统计.json"
PROGRESS_FILE = "练习进步.html"
SCORES = {"total": "总分", "accuracy": "发音准确度", "fluency": "流利度", "prosodic": "韵律"}
MODES = {"read": "朗读模式", "free": "自由模式"}
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,3}(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?")
PHONE = re.compile(r"[a-zæçðøœβθχɐ-ʯːˑ˞\u0300-\u036f]{1,6}")


@dataclass(frozen=True)
class Practice:
    timestamp: datetime
    mode: str
    engine: str
    material: str
    scores: dict
    opportunities: Counter
    substitutions: Counter


def _metadata(metadata):
    if not isinstance(metadata, dict):
        return None
    mode, engine = metadata.get("mode"), metadata.get("engine")
    if mode not in ("read", "free") or not isinstance(engine, dict) or engine.get("name") != "OpenPronounce":
        return None
    version = engine.get("version")
    if not isinstance(version, str) or len(version) > 32 or not VERSION.fullmatch(version):
        return None
    recorded_at = metadata.get("timestamp")
    if not isinstance(recorded_at, str):
        return None
    if recorded_at.endswith("Z"):
        # Python 3.10 requires an explicit UTC offset.
        recorded_at = recorded_at[:-1] + "+00:00"
    try:
        timestamp = datetime.fromisoformat(recorded_at)
    except ValueError:
        return None
    if timestamp.utcoffset() is None:
        return None
    text = metadata.get("reference" if mode == "read" else "prompt")
    material = " ".join(text.split()).casefold() if isinstance(text, str) else ""
    return timestamp, mode, version, material


def _valid_phone(value):
    return isinstance(value, str) and PHONE.fullmatch(value) and (len(value) == 1 or not value.isascii())


def _phone_counts(result):
    opportunities, substitutions = Counter(), Counter()
    differences = result.get("differences")
    words = differences.get("words") if isinstance(differences, dict) else None
    if not isinstance(words, list):
        return opportunities, substitutions
    for word in words:
        if not isinstance(word, dict) or word.get("missing") or word.get("guessed"):
            continue
        phones = word.get("phones")
        if not isinstance(phones, list):
            continue
        for phone in phones:
            if not isinstance(phone, dict):
                continue
            expected, heard = phone.get("expected"), phone.get("heard")
            start, end = phone.get("start"), phone.get("end")
            if (not _valid_phone(expected) or not _valid_phone(heard)
                    or type(start) not in (int, float) or type(end) not in (int, float)
                    or not 0 <= start < end < float("inf")):
                continue
            opportunities[expected] += 1
            if expected != heard and word.get("mispronounced") is True:
                substitutions[expected, heard] += 1
    return opportunities, substitutions


def _practices(store, ids):
    for practice_id in ids:
        try:
            metadata, result = store.read_summary_record(practice_id)
        except (OSError, ValueError, RecursionError):
            continue
        details = _metadata(metadata)
        if details is None or not isinstance(result, dict) or result.get("reliable") is not True:
            continue
        dimensions = result.get("scores")
        dimensions = dict(dimensions) if isinstance(dimensions, dict) else {}
        dimensions.setdefault("total", result.get("score"))
        scores = {name: score for name in SCORES if type(score := dimensions.get(name)) in (int, float)
                  and 0 <= score <= 100}
        if not scores:
            continue
        opportunities, substitutions = _phone_counts(result) if details[1] == "read" else (Counter(), Counter())
        yield Practice(*details, scores, opportunities, substitutions)


class PhoneCounts:
    def __init__(self):
        self.opportunities = Counter()
        self.substitutions = Counter()
        self.days = defaultdict(set)

    def add(self, practice):
        self.opportunities.update(practice.opportunities)
        self.substitutions.update(practice.substitutions)
        for pair in practice.substitutions:
            self.days[pair].add(practice.timestamp.date())

    def suspects(self):
        rows = (
            {"expected": expected, "heard": heard, "flagged": count,
             "opportunities": self.opportunities[expected], "days": len(self.days[expected, heard])}
            for (expected, heard), count in self.substitutions.items()
            if len(self.days[expected, heard]) >= 2 and self.opportunities[expected] >= 5
        )
        return sorted(rows, key=lambda row: (-row["days"], -row["flagged"], row["expected"], row["heard"]))[:3]

    def summary(self):
        alternatives = defaultdict(list)
        for (expected, heard), count in sorted(self.substitutions.items()):
            alternatives[expected].append({"heard": heard, "flagged": count, "days": len(self.days[expected, heard])})
        return [{"expected": expected, "opportunities": total, "suspected_substitutions": alternatives[expected]}
                for expected, total in sorted(self.opportunities.items())]


def history_context(store, practice_id, metadata, result=None):
    context = {"days": [], "phones": []}
    details = _metadata(metadata)
    if details is None:
        return context
    timestamp, mode, engine, material = details
    today = timestamp.date()
    # Record IDs begin with the recording's local date. Limit disk reads to the window.
    start = today - timedelta(days=min(HISTORY_DAYS - 1, today.toordinal() - 1))
    first_date, last_date = (day.isoformat().replace("-", "") for day in (start, today))
    ids = (record_id for record_id in store.ids() if record_id != practice_id
           and first_date <= record_id[:8] <= last_date)
    by_day = defaultdict(list)
    for practice in _practices(store, ids):
        day = practice.timestamp.date()
        if (practice.timestamp < timestamp and 0 <= (today - day).days < HISTORY_DAYS
                and (practice.mode, practice.engine) == (mode, engine)):
            by_day[day].append(practice)

    def same_material(practice):
        return bool(material and practice.material == material)

    choices = []
    for day, records in by_day.items():
        selected = max(records, key=lambda practice: (same_material(practice), practice.timestamp))
        choices.append((same_material(selected), day, len(records), selected))
    choices.sort(key=lambda choice: choice[:2], reverse=True)
    phones = PhoneCounts()
    for same, day, count, selected in choices[:HISTORY_DATES]:
        context["days"].append({"date": day.isoformat(), "same_material": same,
                                "sample_count": count, "scores": selected.scores})
        phones.add(selected)
    if mode == "read" and choices:
        if result is None:
            try:
                _, result = store.read_summary_record(practice_id)
            except (OSError, ValueError, RecursionError):
                pass
        if isinstance(result, dict) and result.get("reliable") is True:
            context["phones"] = phones.suspects()
    return context


def _score_table(days):
    headings = "".join(f"<th scope='col'>{label}</th>" for label in SCORES.values())
    rows = []
    for day, scores in sorted(days.items(), reverse=True):
        cells = []
        for key in SCORES:
            values = [score[key] for score in scores if key in score]
            cells.append(f"<td>{median(values):.1f}</td>" if values else "<td>—</td>")
        rows.append(f"<tr><th scope='row'>{day.isoformat()}</th><td>{len(scores)}</td>{''.join(cells)}</tr>")
    return ("<div class='table-scroll'><table><thead><tr><th scope='col'>日期</th>"
            f"<th scope='col'>练习次数</th>{headings}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>")


def _score_history(days):
    totals = []
    for day, scores in sorted(days.items()):
        values = [score["total"] for score in scores if "total" in score]
        if values:
            totals.append((day.isoformat(), median(values)))
    bars = "".join(
        f"<li><time datetime='{day}'>{day}</time>"
        f"<meter min='0' max='100' value='{score:.1f}' aria-label='{day} 总分'></meter>"
        f"<span>{score:.1f}</span></li>"
        for day, score in totals[-14:]
    )
    chart = f"<figure><figcaption>最近总分</figcaption><ul>{bars}</ul></figure>" if bars else ""
    return chart + _score_table(days)


def _progress_page(daily, readings):
    sections = []
    for mode, label in MODES.items():
        groups = [f"<h3>评分引擎 {escape(engine)}</h3>{_score_history(days)}"
                  for (group_mode, engine), days in sorted(daily.items()) if group_mode == mode]
        sections.append(f"<section><h2>{label}</h2>{''.join(groups) or '<p>还没有可用的评分记录。</p>'}</section>")

    recurring = [(engine, days) for (engine, _), days in readings.items() if len(days) >= 2]
    recurring.sort(key=lambda group: max(group[1]), reverse=True)
    groups = [f"<details><summary>朗读组 {index} · {len(days)} 天 · 评分引擎 {escape(engine)}</summary>"
              f"{_score_history(days)}</details>" for index, (engine, days) in enumerate(recurring, start=1)]
    sections.append("<section><h2>同篇朗读</h2>"
                    f"{''.join(groups) or '<p>同一篇原文在两个不同日期有可靠评分后，会在这里出现。</p>'}</section>")

    return ("""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>进步程度</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; color: #172c28; background: #f1f5ee; font: 1rem/1.55 system-ui, sans-serif; }
  main { max-width: 66rem; margin: auto; padding: clamp(1rem, 5vw, 3.5rem); }
  h1 { margin: 0; font-size: clamp(1.9rem, 5vw, 2.75rem); }
  h2 { margin: 0 0 .75rem; }
  h3 { font-size: 1rem; font-weight: 600; }
  section { margin: 1.25rem 0; padding: clamp(.9rem, 3vw, 1.5rem); border-radius: .8rem; background: #fff; }
  figure { margin: 0 0 1rem; padding: .7rem .85rem; background: #f1f5ee; border-radius: .5rem; }
  figcaption { font-weight: 600; }
  figure ul { margin: .45rem 0 0; padding: 0; list-style: none; }
  figure li { display: grid; grid-template-columns: 6.5rem minmax(0, 1fr) 3rem; gap: .6rem;
              align-items: center; font-variant-numeric: tabular-nums; }
  figure li span { text-align: right; }
  meter { width: 100%; }
  .table-scroll { overflow-x: auto; }
  table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; }
  th, td { padding: .55rem .65rem; text-align: right; white-space: nowrap; border-bottom: 1px solid #dce5df; }
  th { font-weight: 600; }
  th:first-child { text-align: left; }
  thead { background: #e9f1ea; }
  details { padding: .65rem 0; }
  summary { cursor: pointer; font-weight: 600; }
</style>
</head>
<body><main>
<h1>进步程度</h1>
<p>页面汇总可靠评分。一天内有多次练习时，各分数显示中位数。练习内容相同的朗读更便于比较。</p>
""" + "".join(sections) + "\n</main></body></html>\n").encode("utf-8")


def _replace(path, data):
    temporary = NamedTemporaryFile(dir=path.parent, prefix=".progress-", suffix=".tmp", delete=False)
    staged = Path(temporary.name)
    try:
        with temporary:
            temporary.write(data)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def refresh_progress(store):
    root = store.ensure_root()
    daily = defaultdict(lambda: defaultdict(list))
    readings = defaultdict(lambda: defaultdict(list))
    phones = defaultdict(PhoneCounts)
    for practice in _practices(store, store.ids()):
        day = practice.timestamp.date()
        daily[practice.mode, practice.engine][day].append(practice.scores)
        if practice.mode == "read":
            if practice.material:
                readings[practice.engine, practice.material][day].append(practice.scores)
            if practice.opportunities:
                phones[practice.engine].add(practice)
    document = {
        "schema_version": 1,
        "engines": [{"version": engine, "phones": counts.summary()} for engine, counts in sorted(phones.items())],
    }
    html = _progress_page(daily, readings)
    _replace(root / PHONE_FILE, (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
    _replace(root / PROGRESS_FILE, html)
    return html
