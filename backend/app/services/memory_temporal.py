"""Conservative, dated observations for the reviewed memory graph."""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


MONTHS = {name.lower(): n for n, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): n for n, name in enumerate(calendar.month_abbr) if name})
MONTH = "(?:" + "|".join(MONTHS) + ")"
DATE = rf"\b(?:\d{{4}}-\d{{2}}(?:-\d{{2}})?|{MONTH}\.?\s+(?:\d{{1,2}},?\s+)?\d{{4}}|\d{{1,2}}\s+{MONTH}\.?\s+\d{{4}})\b"
UNCERTAIN = re.compile(
    r"\b(?:may|might|possibly|perhaps|maybe|if|unless|rumou?r|unsure|unclear|apparently|"
    r"hope[s]? to|want[s]? to|plan[s]? to|will (?:study|work|enroll)|appl(?:ied|ying) to|"
    r"considering|could|would|allegedly|used to|not|never|isn't|isn’t|no longer)\b",
    re.I,
)
SUBJECT = r"(?:I|[A-Z][\w'’.-]*(?:\s+[A-Z][\w'’.-]*){0,3})"
MAX_TEXT = 2200
MAX_SCOPE = 32


def parse_date(value):
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}(?:-\d{2})?", text):
        try:
            date.fromisoformat(text if len(text) == 10 else text + "-01")
            return text
        except ValueError:
            return None
    match = re.fullmatch(rf"({MONTH})\.?\s+(?:(\d{{1,2}}),?\s+)?(\d{{4}})", text, re.I)
    if match:
        month, day, year = match.groups()
        candidate = f"{year}-{MONTHS[month.lower()]:02d}"
        return parse_date(candidate + (f"-{int(day):02d}" if day else ""))
    match = re.fullmatch(rf"(\d{{1,2}})\s+({MONTH})\.?\s+(\d{{4}})", text, re.I)
    if match:
        day, month, year = match.groups()
        return parse_date(f"{year}-{MONTHS[month.lower()]:02d}-{int(day):02d}")
    return None


def _name(value):
    if not isinstance(value, str):
        return ""
    return " ".join(value.strip(" \t\n.,:;").split())


def _subject(value):
    return "You" if value.casefold() in {"i", "me", "my"} else value


def _program(value):
    return re.sub(
        r"\s+(?:degree\s+)?program(?:me)?$",
        "",
        re.sub(r"^the\s+", "", value, flags=re.I),
        flags=re.I,
    )


def _snapshot_date(item):
    stamp = (
        item.get("wording_updated_at")
        or item.get("updated_at")
        or item.get("created_at")
    )
    try:
        return datetime.fromtimestamp(float(stamp), timezone.utc).date().isoformat()
    except (ValueError, TypeError, OSError, OverflowError):
        return None


@dataclass(frozen=True)
class Fact:
    key: str
    subject: str
    relation: str
    target: str
    value: str
    when: str
    basis: str
    replacement: bool = False

    @property
    def scope(self):
        if self.relation in {
            "Enrollment",
            "Primary activity",
            "Leave for program",
            "Program end",
        }:
            return digest(["program", self.target.casefold()])
        return digest(
            [self.subject.casefold(), self.relation.casefold(), self.target.casefold()]
        )


def _structured(value, key):
    names = [_name(value.get(k)) for k in ("subject", "relation", "target", "value")]
    when = parse_date(value.get("as_of"))
    if not when or not all(names) or max(map(len, names)) > 120:
        return []
    subject, relation, target, state = names
    # Reserved relation types have evidence rules of their own.
    if relation.casefold() in {
        "program end",
        "leave for program",
        "primary activity",
        "enrollment",
        "employment",
    }:
        return []
    return [
        Fact(
            key,
            _subject(subject),
            relation,
            target,
            state,
            when,
            "source",
            value.get("supersedes") is True,
        )
    ]


def observations(key, item):
    value = item.get("value")
    if isinstance(value, dict):
        if all(k in value for k in ("subject", "relation", "target", "value", "as_of")):
            return _structured(value, key)
        value = value.get("text")
    if (
        not isinstance(value, str)
        or len(value) > MAX_TEXT
        or re.search(
            r"\b(?:retracted|incorrect|unconfirmed|disputed|misreported|mistaken|false alarm)\b",
            value,
            re.I,
        )
    ):
        return []
    # Keep the date and subject of each statement together. A neighboring
    # sentence may be about another person, another year, or a hypothetical.
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])|[\r\n]+", value.strip())
    if len(sentences) > 8:
        return []
    facts = []
    for sentence in sentences:
        if "?" not in sentence:
            facts.extend(_statement(key, item, sentence))
    # A schedule in the same note may say "the program". Bind that phrase only
    # when this note names exactly one program; an anonymous schedule cannot join
    # a different person's enrollment from another source.
    enrollments = {
        f.target for f in facts if f.relation in {"Enrollment", "Primary activity"}
    }
    resolved = []
    for fact in facts:
        if fact.relation == "Program end" and fact.target.casefold() in {
            "program",
            "this",
            "this program",
            "course",
            "this course",
        }:
            if len(enrollments) == 1:
                resolved.append(
                    Fact(
                        key,
                        "",
                        "Program end",
                        next(iter(enrollments)),
                        fact.value,
                        fact.when,
                        fact.basis,
                    )
                )
        else:
            resolved.append(fact)
    return list(dict.fromkeys(resolved))


def _statement(key, item, sentence):
    text = _name(sentence)
    dates = list(re.finditer(DATE, text, re.I))
    if len(dates) > 1:
        return []
    when = parse_date(dates[0].group()) if dates else _snapshot_date(item)
    if not when:
        return []
    basis = "source" if dates else "recorded"
    # Require a complete declarative sentence. Unknown qualifiers and multi-clause
    # descriptions are left for the user unless the relation explicitly allows them.
    if dates:
        text = text[: dates[0].start()] + " @DATE " + text[dates[0].end() :]
    if UNCERTAIN.search(text):
        return []
    text = re.sub(r"\s+", " ", text).strip()
    ending = re.fullmatch(
        r"(?:The\s+)?(.+?)(?:['’]s)?\s+(?:ends|finishes|concludes|wraps up|is scheduled to (?:end|finish)|is due to end|will end|(?:planned |expected |scheduled )?end date is)\s+(?:in\s+|on\s+)?@DATE",
        text,
        re.I,
    )
    if not ending:
        ending = re.fullmatch(
            r"(?:The )?(?:expected |scheduled |planned )?end (?:date )?(?:for|of) (.+?) (?:is|falls in|falls on) @DATE",
            text,
            re.I,
        )
    if ending and dates:
        target = _name(_program(ending[1]))
        if target and len(target) <= 120:
            return [Fact(key, "", "Program end", target, when, when, basis)]
    text = re.sub(
        r"^\s*[\[(]?(?:(?:as of|on|in|since|from|by)\s+)?@DATE[\])]?[\s,;:–—-]*",
        "",
        text,
        flags=re.I,
    )
    text = re.sub(
        r"[\s,(]+(?:(?:as of|on|in|since|from)\s+)?@DATE[\])]?$", "", text, flags=re.I
    )
    text = _name(text)
    if not text or "@DATE" in text or re.search(r"[;!?]|\.\s+[A-Z]", text):
        return []
    primary = re.fullmatch(
        rf"({SUBJECT})(?:['’]s)?\s+(?i:primary (?:role|activity|occupation)|main (?:role|activity|occupation))\s+(?i:is (?:as |being )?(?:a (?:full-time )?)?student (?:in|at|on))\s+(.+)",
        text,
    )
    if primary:
        subject = _subject(primary[1].removesuffix("'s").removesuffix("’s"))
        target = _program(_name(primary[2]))
        if subject and target:
            return [
                Fact(key, subject, "Primary activity", target, "Student", when, basis)
            ]
    named_preference = re.fullmatch(
        rf"({SUBJECT})['’]s\s+(?i:preferred|default|favorite)\s+([\w -]{{1,30}}?)\s+(?i:for)\s+(.+?)\s+(?i:is|was)\s+((?i:now)\s+)?(.+)",
        text,
    )
    if named_preference:
        who, slot, target, changed, state = named_preference.groups()
        if max(len(target), len(state)) <= 120:
            return [
                Fact(
                    key,
                    _subject(who),
                    f"Preferred {slot.lower()}",
                    _name(target),
                    _name(state),
                    when,
                    basis,
                    bool(changed),
                )
            ]
    context = re.fullmatch(r"(?i:For) (.+?),\s*(.+)", text)
    if context:
        # Preserve the named project or occasion when preference syntax leads with it.
        text = f"{context[2]} for {context[1]}"
    parts = re.fullmatch(rf"({SUBJECT})\s+(.+)", text)
    if not parts:
        return []
    subject, body = _subject(parts[1]), parts[2]
    if dates:
        body = re.sub(r"^was\b", "is", body, flags=re.I)
        body = re.sub(r"^worked\b", "works", body, flags=re.I)
        body = re.sub(r"^preferred\b", "prefers", body, flags=re.I)

    def fact(relation, target, state, replacement=False):
        target, state = _name(target), _name(state)
        if relation in {"Enrollment", "Leave for program"}:
            target = _program(target)
        if (
            not target
            or not state
            or max(len(target), len(state)) > 120
            or re.search(r"\b(?:but|and|because|although)\b", target, re.I)
        ):
            return []
        return [Fact(key, subject, relation, target, state, when, basis, replacement)]

    leave = re.fullmatch(
        r"(?:(?:is|am) (?:currently |now )?(?:on|taking)|took|started|began|went on) "
        r"(?:an? )?(?:temporary |unpaid |paid |study |educational |approved )?leave(?: of absence)? (?:from|at) "
        r"(?:(?:my|his|her|their|the) (?:job|position|role) (?:at|with) )?(.+?)"
        r"(?:\s+(?:to attend|to study (?:in|at)|while attending|while enrolled in) (.+))?",
        body,
        re.I,
    )
    if leave:
        employer, program = leave.groups()
        result = fact("Employment", employer, "On leave", True)
        if result and program:
            result.extend(fact("Leave for program", program, employer))
        return result
    active = re.fullmatch(
        r"(?:(?:now |still )?works? (?:at|for)|(?:is|am) (?:currently )?(?:employed (?:by|at)|working (?:at|for))|"
        r"(?:started|began) (?:working|a job) (?:at|for)|returned to work (?:at|for)|"
        r"(?:works?|is working) as (?:a|an) [\w -]{1,40} (?:at|for)|"
        r"(?:is|am) (?:a|an) (?:[\w-]+ ){0,2}(?:analyst|designer|engineer|manager|assistant|employee|"
        r"developer|coordinator|researcher|technician|teacher|director) (?:at|with)) "
        r"(.+?)(?: as (?:a|an) [\w -]{1,40})?",
        body,
        re.I,
    )
    if active:
        return fact("Employment", active[1], "Active", True)
    ended = re.fullmatch(
        r"(?:left (?:the job at|my job at)|resigned from) (.+)", body, re.I
    )
    if ended:
        return fact("Employment", ended[1], "Ended", True)
    enrolled = re.fullmatch(
        r"(?:(?:is|am) (?:now )?(?:enrolled (?:in|at)|a (?:full-time )?student (?:at|in|on)|studying (?:at|in))|(?:enrolled in|(?:started|began) (?:studying (?:at|in)|attending)|attends?|studies (?:at|in))) (.+)",
        body,
        re.I,
    )
    if enrolled:
        return fact("Enrollment", enrolled[1], "Student")
    preference = re.fullmatch(
        r"(now |currently )?prefers? (.+?) (?:for|when working on) (.+)", body, re.I
    )
    if preference:
        return fact("Preference", preference[3], preference[2], bool(preference[1]))
    switched = re.fullmatch(
        r"(?:has |have )?(?:switched|changed) (?:from .+? )?to (.+?) (?:for|when working on) (.+)",
        body,
        re.I,
    )
    if switched:
        return fact("Preference", switched[2], switched[1], True)
    return []


def _change(fact, previous=None):
    return dict(
        relation=fact.relation,
        target=fact.target,
        value=fact.value,
        effective_from=fact.when,
        date_basis=fact.basis,
        evidence_keys=[fact.key],
        previous=previous.value if previous else None,
        previous_from=previous.when if previous else None,
        previous_date_basis=previous.basis if previous else None,
        previous_evidence_keys=[previous.key] if previous else [],
    )


def _plan(subject, changes, review=None, uncertainty=()):
    return dict(
        subject=subject,
        changes=changes,
        review_on=review.when if review else None,
        review_evidence_keys=[review.key] if review else [],
        uncertainty=list(uncertainty),
    )


def evidence_keys(plan):
    result = set(plan["review_evidence_keys"])
    for change in plan["changes"]:
        result.update(change["evidence_keys"])
        result.update(change["previous_evidence_keys"])
    return sorted(result)


def _timeline(facts):
    ordered = sorted(facts, key=lambda f: (f.when, f.key))
    for index, first in enumerate(ordered):
        for second in ordered[index + 1 :]:
            if not second.when.startswith(first.when):
                break
            if first.value.casefold() != second.value.casefold():
                return []
    result = []
    previous = ordered[0]
    for current in ordered[1:]:
        if previous.value.casefold() == current.value.casefold():
            continue
        if current.replacement:
            result.append(_plan(current.subject, [_change(current, previous)]))
        previous = current
    return result


def plans(facts):
    if not facts:
        return []
    if facts[0].relation not in {
        "Enrollment",
        "Primary activity",
        "Leave for program",
        "Program end",
    }:
        return _timeline(facts)
    endings = [f for f in facts if f.relation == "Program end"]
    end = (
        min(endings, key=lambda f: f.key)
        if len({f.when for f in endings}) == 1
        else None
    )
    result = []
    people = sorted({f.subject.casefold() for f in facts if f.subject})
    for person in people:
        observed = sorted(
            (f for f in facts if f.subject.casefold() == person),
            key=lambda f: (f.when, f.key),
        )
        enrollment = next((f for f in observed if f.relation == "Enrollment"), None)
        primary = next((f for f in observed if f.relation == "Primary activity"), None)
        if enrollment is None and primary is None:
            continue
        changes = [_change(f) for f in (enrollment, primary) if f]
        linked = [f for f in observed if f.relation == "Leave for program"]
        changes.extend(_change(f) for f in linked)
        review = (
            end
            if end and end.when >= changes[0]["effective_from"][: len(end.when)]
            else None
        )
        uncertainties = []
        if not primary:
            uncertainties.append("The sources do not establish a primary occupation.")
        if not linked:
            uncertainties.append(
                "The program evidence does not establish a change in employment."
            )
        if endings and not end:
            uncertainties.append("The program sources give conflicting end dates.")
        plan = _plan(observed[0].subject, changes, review, uncertainties)
        if endings and not end:
            plan["review_evidence_keys"] = sorted({f.key for f in endings})
        result.append(plan)
    return result
