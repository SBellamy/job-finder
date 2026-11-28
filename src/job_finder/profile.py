"""Evidence-based personal fit; settings are supplied privately at deployment."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class SearchProfile:
    salary_floor_usd: int | None = None
    salary_target_usd: int | None = None
    preferred_seniority: tuple[str, ...] = ()
    remote_states: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SearchProfile:
        def amount(key: str) -> int | None:
            value = raw.get(key)
            if value is None:
                return None
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or int(value) != value:
                raise ValueError(f"{key} must be a non-negative whole USD amount")
            return int(value)
        floor, target = amount("salary_floor_usd"), amount("salary_target_usd")
        if floor is not None and target is not None and target < floor:
            raise ValueError("Salary target cannot be below the floor")
        levels = tuple(dict.fromkeys(str(value).lower() for value in raw.get("preferred_seniority") or []))
        if not set(levels) <= {"mid", "senior", "junior", "staff", "management"}:
            raise ValueError("Unsupported seniority preference")
        states = tuple(dict.fromkeys(str(value).upper() for value in raw.get("remote_states") or []))
        if any(value not in STATE_CODES.values() for value in states):
            raise ValueError("Remote states must be US postal state codes")
        return cls(floor, target, levels, states)

    @property
    def configured(self) -> bool:
        return any((self.salary_floor_usd, self.salary_target_usd, self.preferred_seniority, self.remote_states))

    @property
    def identifier(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:12]


STATE_CODES = dict(pair.split(":") for pair in (
    "alabama:AL;alaska:AK;arizona:AZ;arkansas:AR;california:CA;colorado:CO;connecticut:CT;delaware:DE;florida:FL;georgia:GA;hawaii:HI;idaho:ID;illinois:IL;indiana:IN;iowa:IA;kansas:KS;kentucky:KY;louisiana:LA;maine:ME;maryland:MD;massachusetts:MA;michigan:MI;minnesota:MN;mississippi:MS;missouri:MO;montana:MT;nebraska:NE;nevada:NV;new hampshire:NH;new jersey:NJ;new mexico:NM;new york:NY;north carolina:NC;north dakota:ND;ohio:OH;oklahoma:OK;oregon:OR;pennsylvania:PA;rhode island:RI;south carolina:SC;south dakota:SD;tennessee:TN;texas:TX;utah:UT;vermont:VT;virginia:VA;washington:WA;west virginia:WV;wisconsin:WI;wyoming:WY;district of columbia:DC"
).split(";"))


def seniority(title: str, metadata: dict[str, Any]) -> str:
    title = title.casefold()
    # A multi-level opening can include a suitable level even when its upper
    # end is Staff. "Senior Staff" by itself remains a Staff role.
    if re.search(r"\b(?:intermediate|mid[- ]?level|engineer ii)\b.{0,30}\b(?:to|through)\b.{0,20}\b(?:staff|principal)\b", title):
        return "mid"
    if re.search(r"\bsenior\s*(?:/|or)\s*(?:staff|principal)\b", title):
        return "senior"
    if re.search(r"\b(staff|principal|distinguished|fellow)\b", title):
        return "staff"
    if re.search(r"\b(manager|director|vp|vice president|chief|head of)\b", title):
        return "management"
    if re.search(r"\b(junior|jr\.?|intern|entry[- ]level)\b", title):
        return "junior"
    if re.search(r"\b(senior|sr\.?|lead)\b", title):
        return "senior"
    if re.search(r"\b(mid[- ]?level|intermediate|engineer ii)\b", title):
        return "mid"
    experience = str(metadata.get("experience_level") or "").casefold()
    if "mid" in experience or "intermediate" in experience:
        return "mid"
    if "senior" in experience:
        return "senior"
    return "unknown"


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return (int(result) if result.is_integer() else result) if math.isfinite(result) and result > 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


def compensation(metadata: dict[str, Any], description: str) -> dict[str, Any] | None:
    """Use annual USD salary evidence; do not annualize hourly pay or add equity."""
    raw = metadata.get("compensation") or metadata.get("salary_range") or {}
    components: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        components.extend(raw.get("summaryComponents") or [])
        if not components:
            for tier in raw.get("compensationTiers") or []:
                components.extend(tier.get("components") or [])
        if not components:
            components.append(raw)
    salaries = []
    for part in components:
        if not isinstance(part, dict):
            continue
        if str(part.get("compensationType") or "salary").casefold() != "salary":
            continue
        currency = str(part.get("currencyCode") or part.get("currency") or part.get("salary_currency") or "").upper()
        interval = str(part.get("interval") or part.get("period") or "").lower()
        if currency != "USD" or not re.search(r"year|annual|annum", interval):
            continue
        low = _number(part.get("minValue", part.get("min", part.get("salary_from"))))
        high = _number(part.get("maxValue", part.get("max", part.get("salary_to"))))
        if low is not None or high is not None:
            if low is not None and high is not None and low > high:
                continue
            salaries.append((low, high))
    if salaries:
        lows, highs = [low for low, high in salaries if low is not None], [high for low, high in salaries if high is not None]
        # A band without a ceiling prevents proving a global maximum.
        maximum = max(highs) if len(highs) == len(salaries) else None
        return {"minimum": min(lows) if lows else None, "maximum": maximum, "currency": "USD", "interval": "year", "evidence": "structured"}

    amount = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{2,6}(?:\.\d+)?\s*[kK]?)"
    prefix = r"(?:US\$|USD\s*\$?|\$)"
    pattern = re.compile(r"(?<![\w$])" + prefix + r"\s*(?P<low>" + amount + r")(?:\s*(?:[-–—]|to)\s*(?:" + prefix + r")?\s*(?P<high>" + amount + r"))?", re.I)
    found = []
    for match in pattern.finditer(description):
        before = description[max(0, match.start()-100):match.start()]
        after = description[match.end():match.end()+75]
        context = before + match.group() + after
        # A dollar sign alone is ambiguous. Explicit non-USD currency labels
        # on either side take precedence over nearby US salary paragraphs.
        foreign_currency = r"(?:CAD|AUD|NZD|SGD|HKD|EUR|GBP|INR|MXN)"
        if re.match(r"\s*" + foreign_currency + r"\b", after, re.I) or re.search(r"\b" + foreign_currency + r"\s*$", before, re.I):
            continue
        if not re.search(r"salary|base pay|base compensation|pay range", context, re.I):
            continue
        if not re.search(r"annual|per year|/\s*(?:yr|year)|yearly|per annum|a year", context, re.I):
            continue
        if re.search(r"(?:per hour|hourly|/\s*hr|per month|monthly|per week)", context, re.I):
            continue
        if re.search(r"(?:bonus|equity|stock|stipend|relocation|budget|revenue)[^.!?]{0,25}$", before, re.I):
            continue
        if re.match(r"\s*(?:annual|yearly|sign[- ]on)?\s*(?:bonus|equity|stock|stipend|relocation|budget|revenue)\b", after, re.I):
            continue
        if re.match(r"\s*(?:million|billion)\b", after, re.I):
            continue
        def parse(text: str) -> int | float:
            return float(text.strip().rstrip("kK").replace(",", "")) * (1000 if text.strip().lower().endswith("k") else 1)
        low = parse(match.group("low"));high = parse(match.group("high")) if match.group("high") else low
        if not match.group("high"):
            if re.search(r"(?:starting (?:at|from)|starts at|from|at least|minimum(?: of)?)\s*$", before, re.I) or after.lstrip().startswith("+"):
                high = None
            elif re.search(r"(?:up to|maximum(?: of)?)\s*$", before, re.I):
                low = None
        if low is None or high is None or low <= high:
            found.append((low, high))
    if not found:
        return None
    lows = [low for low, high in found if low is not None]
    highs = [high for low, high in found if high is not None]
    return {"minimum": min(lows) if lows else None, "maximum": max(highs) if len(highs) == len(found) else None, "currency": "USD", "interval": "year", "evidence": "description"}


def restricted_states(description: str) -> list[str]:
    """Only explicit residency language; an office/display city is not a rule."""
    description = re.sub(r"\bD\.C\.", "DC", description)
    clauses = re.findall(r"\b(?:must (?:currently )?(?:reside|live|be based)|(?:candidates|applicants) (?:must )?(?:reside|live|be based))\s+(?:in|within)\s+([^.;\n]{1,240})", description, re.I)
    states: set[str] = set()
    for clause in clauses:
        if len(clause) >= 240:
            continue  # An incomplete state list cannot prove ineligibility.
        if re.search(r"washington,? DC", clause, re.I):
            states.add("DC")
            clause = re.sub(r"washington,? DC", "", clause, flags=re.I)
        for name, code in sorted(STATE_CODES.items(), key=lambda pair: -len(pair[0])):
            pattern = r"(?<!\w)" + re.escape(name) + r"(?!\w)"
            if re.search(pattern, clause, re.I):
                states.add(code)
                clause = re.sub(pattern, " ", clause, flags=re.I)
        for code in STATE_CODES.values():
            if re.search(r"\b" + code + r"\b", clause):
                states.add(code)
    return sorted(states)


def assess_fit(title: str, description: str, metadata: dict[str, Any], profile: SearchProfile) -> tuple[dict[str, Any], int, list[str], bool]:
    pay = compensation(metadata, description)
    level = seniority(title, metadata)
    states = restricted_states(description)
    fit: dict[str, Any] = {"profile_id": profile.identifier, "compensation": pay, "seniority": level, "restricted_states": states, "hard_rejected": False}
    reasons: list[str] = []; adjustment = 0; cap = False
    if profile.salary_floor_usd is not None:
        if pay is None:
            reasons.append("annual USD salary not disclosed or unclear")
        elif pay["maximum"] is not None and pay["maximum"] < profile.salary_floor_usd:
            fit["hard_rejected"] = True; cap = True
            reasons.append("reported salary below configured minimum")
        elif pay["maximum"] is None:
            reasons.append("salary ceiling unclear; verify minimum")
    if pay and profile.salary_target_usd:
        if pay["minimum"] is not None and pay["minimum"] >= profile.salary_target_usd:
            adjustment += 8; reasons.append("reported salary meets target")
        elif pay["maximum"] is not None and pay["maximum"] >= profile.salary_target_usd:
            adjustment += 3; reasons.append("salary range reaches target; confirm offer")
        elif pay["maximum"] is not None:
            reasons.append("salary range below preferred target")
    if profile.preferred_seniority and level != "unknown":
        if level not in profile.preferred_seniority:
            cap = True; reasons.append("seniority outside preferred range")
        else:
            adjustment += 6; reasons.append("preferred seniority")
    elif profile.preferred_seniority:
        reasons.append("seniority not specified; verify scope")
    if states and profile.remote_states:
        if not set(states) & set(profile.remote_states):
            fit["hard_rejected"] = True; cap = True
            reasons.append("explicit state restriction outside configured states")
        else:
            reasons.append("remote state restriction; verify residency")
    return fit, adjustment, reasons, cap
