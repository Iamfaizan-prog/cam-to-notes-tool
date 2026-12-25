from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import os
from pathlib import Path
import re
import tomllib

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SUBJECT_CODE_RE = re.compile(r"^[A-Z0-9_-]{1,16}$")


@dataclass
class ClassSlot:
    subject: str
    day: str
    start: time
    end: time
    room: str = ""
    source: str = "weekly"


@dataclass
class Override:
    target_date: date
    action: str  # "cancel" | "move" | "makeup"
    subject: str
    start: time | None = None
    end: time | None = None
    from_start: time | None = None
    room: str | None = None
    term: str | None = None


@dataclass
class Timetable:
    subjects: dict[str, str]
    terms: dict[str, list[ClassSlot]]
    overrides: list[Override]


@dataclass
class MatchCandidate:
    subject: str
    slot: ClassSlot
    distance_min: float
    relation: str


@dataclass
class MatchResult:
    status: str  # "matched" | "tie" | "gap"
    proposed_subject: str | None
    candidates: list[MatchCandidate]


def parse_hhmm(raw: str) -> time:
    parts = raw.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid time '{raw}'. Expected HH:MM (24-hour).")
    hour, minute = int(parts[0]), int(parts[1])
    return time(hour=hour, minute=minute)


def is_valid_subject_code(code: str) -> bool:
    return bool(SUBJECT_CODE_RE.match(code.strip().upper()))


def load_timetable(path: Path) -> Timetable:
    if not path.exists():
        raise FileNotFoundError(
            f"Timetable file not found at {path}.\n"
            "Run `notes setup` or use the Timetable tab in `notes ui`."
        )

    with path.open("rb") as f:
        data = tomllib.load(f)

    subjects: dict[str, str] = {}
    for code, info in data.get("subjects", {}).items():
        norm_code = code.strip().upper()
        if isinstance(info, dict):
            subjects[norm_code] = str(info.get("name", norm_code)).strip()
        else:
            subjects[norm_code] = str(info).strip()

    terms: dict[str, list[ClassSlot]] = {"semester": [], "summer": []}
    for term_name in ("semester", "summer"):
        term_sec = data.get(term_name, {})
        for raw_slot in term_sec.get("slots", []):
            slot = ClassSlot(
                subject=str(raw_slot["subject"]).strip().upper(),
                day=str(raw_slot["day"]).strip().lower()[:3],
                start=parse_hhmm(str(raw_slot["start"])),
                end=parse_hhmm(str(raw_slot["end"])),
                room=str(raw_slot.get("room", "")).strip(),
                source="weekly",
            )
            terms[term_name].append(slot)

    overrides: list[Override] = []
    for raw_ov in data.get("overrides", []):
        target_d = date.fromisoformat(str(raw_ov["date"]).strip())
        action = str(raw_ov["action"]).strip().lower()
        subj = str(raw_ov["subject"]).strip().upper()
        start_t = parse_hhmm(str(raw_ov["start"])) if raw_ov.get("start") else None
        end_t = parse_hhmm(str(raw_ov["end"])) if raw_ov.get("end") else None
        from_t = parse_hhmm(str(raw_ov["from_start"])) if raw_ov.get("from_start") else None
        room = str(raw_ov["room"]).strip() if raw_ov.get("room") is not None else None
        term = str(raw_ov["term"]).strip().lower() if raw_ov.get("term") else None
        overrides.append(
            Override(
                target_date=target_d,
                action=action,
                subject=subj,
                start=start_t,
                end=end_t,
                from_start=from_t,
                room=room,
                term=term,
            )
        )

    return Timetable(subjects=subjects, terms=terms, overrides=overrides)


def validate_timetable(tt: Timetable) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    if not tt.subjects:
        errors.append("No subjects defined under [subjects.*].")

    for code in tt.subjects:
        if not is_valid_subject_code(code):
            errors.append(f"Invalid subject code '{code}'. Use 1-16 letters/digits/_/- (e.g. CAL, CS101).")

    for term_name, slots in tt.terms.items():
        by_day: dict[str, list[ClassSlot]] = {d: [] for d in WEEKDAYS}
        for i, slot in enumerate(slots, start=1):
            if slot.subject not in tt.subjects:
                errors.append(
                    f"[{term_name}] slot #{i}: subject '{slot.subject}' is not in [subjects]."
                )
            if slot.day not in WEEKDAYS:
                errors.append(
                    f"[{term_name}] slot #{i}: invalid day '{slot.day}' (use mon..sun)."
                )
                continue
            if slot.start >= slot.end:
                errors.append(
                    f"[{term_name}] slot #{i} ({slot.subject}): start {slot.start:%H:%M} must be before end {slot.end:%H:%M}."
                )
                continue
            by_day[slot.day].append(slot)

        for day_name, day_slots in by_day.items():
            ordered = sorted(day_slots, key=lambda s: s.start)
            for a, b in zip(ordered, ordered[1:]):
                if a.end > b.start:
                    errors.append(
                        f"[{term_name}] overlap on {day_name}: "
                        f"{a.subject} ({a.start:%H:%M}-{a.end:%H:%M}) overlaps "
                        f"{b.subject} ({b.start:%H:%M}-{b.end:%H:%M})."
                    )

    for i, ov in enumerate(tt.overrides, start=1):
        if ov.action not in ("cancel", "move", "makeup"):
            errors.append(f"Override #{i} ({ov.target_date}): invalid action '{ov.action}'.")
        if ov.subject not in tt.subjects:
            errors.append(f"Override #{i} ({ov.target_date}): unknown subject '{ov.subject}'.")
        if ov.action in ("move", "makeup"):
            if ov.start is None or ov.end is None:
                errors.append(
                    f"Override #{i} ({ov.target_date}): '{ov.action}' requires both start and end."
                )
            elif ov.start >= ov.end:
                errors.append(f"Override #{i} ({ov.target_date}): start must be before end.")

    if not tt.terms["semester"] and not tt.terms["summer"]:
        warnings.append("Both semester and summer timetables have 0 slots.")

    return errors, warnings


def timetable_to_dict(tt: Timetable) -> dict:
    return {
        "subjects": dict(sorted(tt.subjects.items())),
        "semester": [
            {
                "subject": s.subject,
                "day": s.day,
                "start": s.start.strftime("%H:%M"),
                "end": s.end.strftime("%H:%M"),
                "room": s.room,
            }
            for s in tt.terms.get("semester", [])
        ],
        "summer": [
            {
                "subject": s.subject,
                "day": s.day,
                "start": s.start.strftime("%H:%M"),
                "end": s.end.strftime("%H:%M"),
                "room": s.room,
            }
            for s in tt.terms.get("summer", [])
        ],
        "overrides": [
            {
                "date": ov.target_date.isoformat(),
                "action": ov.action,
                "subject": ov.subject,
                "start": ov.start.strftime("%H:%M") if ov.start else "",
                "end": ov.end.strftime("%H:%M") if ov.end else "",
                "from_start": ov.from_start.strftime("%H:%M") if ov.from_start else "",
                "room": ov.room or "",
                "term": ov.term or "",
            }
            for ov in tt.overrides
        ],
    }


def dict_to_timetable(data: dict) -> Timetable:
    subjects: dict[str, str] = {}
    for code, name in (data.get("subjects") or {}).items():
        c = str(code).strip().upper()
        if not is_valid_subject_code(c):
            raise ValueError(f"Invalid subject code '{code}'. Use 1-16 letters/digits/_/-.")
        subjects[c] = str(name).strip() or c

    terms: dict[str, list[ClassSlot]] = {"semester": [], "summer": []}
    for term_name in ("semester", "summer"):
        for raw_s in data.get(term_name, []):
            terms[term_name].append(
                ClassSlot(
                    subject=str(raw_s["subject"]).strip().upper(),
                    day=str(raw_s["day"]).strip().lower()[:3],
                    start=parse_hhmm(str(raw_s["start"])),
                    end=parse_hhmm(str(raw_s["end"])),
                    room=str(raw_s.get("room", "")).strip(),
                    source="weekly",
                )
            )

    overrides: list[Override] = []
    for raw_ov in data.get("overrides", []):
        overrides.append(
            Override(
                target_date=date.fromisoformat(str(raw_ov["date"]).strip()),
                action=str(raw_ov["action"]).strip().lower(),
                subject=str(raw_ov["subject"]).strip().upper(),
                start=parse_hhmm(str(raw_ov["start"])) if raw_ov.get("start") else None,
                end=parse_hhmm(str(raw_ov["end"])) if raw_ov.get("end") else None,
                from_start=parse_hhmm(str(raw_ov["from_start"])) if raw_ov.get("from_start") else None,
                room=str(raw_ov["room"]).strip() if raw_ov.get("room") else None,
                term=str(raw_ov["term"]).strip().lower() if raw_ov.get("term") else None,
            )
        )

    tt = Timetable(subjects=subjects, terms=terms, overrides=overrides)
    errors, _ = validate_timetable(tt)
    if errors:
        raise ValueError("\n".join(errors))
    return tt


def _toml_q(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def save_timetable(path: Path, tt: Timetable) -> None:
    lines: list[str] = []
    for code, name in sorted(tt.subjects.items()):
        lines.append(f"[subjects.{code}]")
        lines.append(f"name = {_toml_q(name)}")
        lines.append("")

    for term_name in ("semester", "summer"):
        for s in tt.terms.get(term_name, []):
            lines.append(f"[[{term_name}.slots]]")
            lines.append(f"subject = {_toml_q(s.subject)}")
            lines.append(f"day = {_toml_q(s.day)}")
            lines.append(f"start = {_toml_q(s.start.strftime('%H:%M'))}")
            lines.append(f"end = {_toml_q(s.end.strftime('%H:%M'))}")
            lines.append(f"room = {_toml_q(s.room)}")
            lines.append("")

    for ov in tt.overrides:
        lines.append("[[overrides]]")
        lines.append(f"date = {_toml_q(ov.target_date.isoformat())}")
        lines.append(f"action = {_toml_q(ov.action)}")
        lines.append(f"subject = {_toml_q(ov.subject)}")
        if ov.from_start:
            lines.append(f"from_start = {_toml_q(ov.from_start.strftime('%H:%M'))}")
        if ov.start:
            lines.append(f"start = {_toml_q(ov.start.strftime('%H:%M'))}")
        if ov.end:
            lines.append(f"end = {_toml_q(ov.end.strftime('%H:%M'))}")
        if ov.room:
            lines.append(f"room = {_toml_q(ov.room)}")
        if ov.term:
            lines.append(f"term = {_toml_q(ov.term)}")
        lines.append("")

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".toml.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(tmp, path)


def slots_for_date(tt: Timetable, target_date: date, active_term: str) -> list[ClassSlot]:
    day_code = WEEKDAYS[target_date.weekday()]
    base_slots = [
        ClassSlot(
            subject=s.subject,
            day=s.day,
            start=s.start,
            end=s.end,
            room=s.room,
            source="weekly",
        )
        for s in tt.terms.get(active_term, [])
        if s.day == day_code
    ]

    for ov in tt.overrides:
        if ov.target_date != target_date:
            continue
        if ov.term and ov.term != active_term:
            continue

        if ov.action == "cancel":
            base_slots = [
                s
                for s in base_slots
                if not (
                    s.subject == ov.subject
                    and (ov.start is None or s.start == ov.start)
                )
            ]
        elif ov.action == "move":
            moved = False
            new_list: list[ClassSlot] = []
            for s in base_slots:
                matches_subj = s.subject == ov.subject
                matches_start = ov.from_start is None or s.start == ov.from_start
                if not moved and matches_subj and matches_start and ov.start and ov.end:
                    new_list.append(
                        ClassSlot(
                            subject=s.subject,
                            day=day_code,
                            start=ov.start,
                            end=ov.end,
                            room=ov.room if ov.room is not None else s.room,
                            source="override",
                        )
                    )
                    moved = True
                else:
                    new_list.append(s)
            if not moved and ov.start and ov.end:
                new_list.append(
                    ClassSlot(
                        subject=ov.subject,
                        day=day_code,
                        start=ov.start,
                        end=ov.end,
                        room=ov.room or "",
                        source="override",
                    )
                )
            base_slots = new_list
        elif ov.action == "makeup":
            if ov.start and ov.end:
                base_slots.append(
                    ClassSlot(
                        subject=ov.subject,
                        day=day_code,
                        start=ov.start,
                        end=ov.end,
                        room=ov.room or "",
                        source="override",
                    )
                )

    return sorted(base_slots, key=lambda s: s.start)


def _describe_distance(capture_dt: datetime, start_dt: datetime, end_dt: datetime) -> tuple[float, str]:
    if start_dt <= capture_dt <= end_dt:
        return 0.0, "in class"
    if capture_dt < start_dt:
        mins = (start_dt - capture_dt).total_seconds() / 60.0
        return mins, f"starts in {int(round(mins))}m"
    mins = (capture_dt - end_dt).total_seconds() / 60.0
    return mins, f"ended {int(round(mins))}m ago"


def match_photo_time(
    capture_dt: datetime,
    day_slots: list[ClassSlot],
    grace_before_min: int,
    grace_after_min: int,
) -> MatchResult:
    target_d = capture_dt.date()
    before_delta = timedelta(minutes=grace_before_min)
    after_delta = timedelta(minutes=grace_after_min)

    matched: list[MatchCandidate] = []
    all_candidates: list[MatchCandidate] = []

    for slot in day_slots:
        start_dt = datetime.combine(target_d, slot.start)
        end_dt = datetime.combine(target_d, slot.end)
        dist, rel = _describe_distance(capture_dt, start_dt, end_dt)
        cand = MatchCandidate(subject=slot.subject, slot=slot, distance_min=dist, relation=rel)
        all_candidates.append(cand)

        if (start_dt - before_delta) <= capture_dt <= (end_dt + after_delta):
            matched.append(cand)

    if len(matched) == 1:
        return MatchResult(
            status="matched",
            proposed_subject=matched[0].subject,
            candidates=matched,
        )

    if len(matched) > 1:
        matched.sort(key=lambda c: c.distance_min)
        return MatchResult(
            status="tie",
            proposed_subject=None,
            candidates=matched,
        )

    all_candidates.sort(key=lambda c: c.distance_min)
    return MatchResult(
        status="gap",
        proposed_subject=None,
        candidates=all_candidates[:3],
    )
