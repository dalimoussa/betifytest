

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Set, Tuple

DECIMAL_ODDS_RE = re.compile(r"^\d+(\.\d+)?$")
ALLOWED_PROVENANCE = {"api", "snapshot", "dom"}


def is_valid_odd(val: Any) -> bool:
    if not isinstance(val, (str, int, float)):
        return False
    s = str(val).strip().replace(",", ".")
    if not DECIMAL_ODDS_RE.match(s):
        return False
    try:
        d = Decimal(s)
        return Decimal("1.001") <= d <= Decimal("10000")
    except (InvalidOperation, ValueError):
        return False


def validate_event(m: Dict[str, Any], sport_name: str, seen_ids: Set[str]) -> List[str]:
    errs: List[str] = []
    label = f"[{sport_name} :: {m.get('id')} :: {m.get('home')} vs {m.get('away', '')}]"

    ev_id = str(m.get("id") or "")
    if not ev_id:
        errs.append(f"{label} Missing event ID")
    elif ev_id in seen_ids:
        errs.append(f"{label} Duplicate event ID '{ev_id}'")
    else:
        seen_ids.add(ev_id)

    for req in ("date", "kickoff", "kickoff_utc", "competition", "home", "event_type"):
        if not m.get(req):
            errs.append(f"{label} Missing required field '{req}'")

    ev_type = m.get("event_type")
    if ev_type == "match":
        home = str(m.get("home") or "").strip().lower()
        away = str(m.get("away") or "").strip().lower()
        if not away:
            errs.append(f"{label} Match event missing away team/player")
        elif home == away:
            errs.append(f"{label} Home and away participants are identical")

    markets = m.get("markets")
    src_map = m.get("market_source")
    prov_map = m.get("market_provenance")

    if not isinstance(markets, dict) or not markets:
        errs.append(f"{label} Event has no active markets")
        return errs

    if not isinstance(src_map, dict) or not isinstance(prov_map, dict):
        errs.append(f"{label} Missing market_source or market_provenance map")
        return errs

    counted_outcomes = 0
    for mkt_name, mkt_obj in markets.items():
        if src_map.get(mkt_name) != "live":
            errs.append(f"{label} Market '{mkt_name}' has non-live source '{src_map.get(mkt_name)}'")
        if prov_map.get(mkt_name) not in ALLOWED_PROVENANCE:
            errs.append(f"{label} Market '{mkt_name}' has invalid provenance '{prov_map.get(mkt_name)}'")

        if not isinstance(mkt_obj, dict):
            errs.append(f"{label} Market '{mkt_name}' must be an object")
            continue

        lines = mkt_obj.get("lines")
        if not isinstance(lines, list) or not lines:
            errs.append(f"{label} Market '{mkt_name}' has no lines")
            continue

        for l_idx, line in enumerate(lines):
            odds = line.get("odds") if isinstance(line, dict) else None
            if not isinstance(odds, dict) or not odds:
                errs.append(f"{label} Market '{mkt_name}' line #{l_idx} has empty odds")
                continue
            for o_label, o_val in odds.items():
                if not str(o_label).strip():
                    errs.append(f"{label} Market '{mkt_name}' line #{l_idx} has empty outcome label")
                if not is_valid_odd(o_val):
                    errs.append(f"{label} Market '{mkt_name}' outcome '{o_label}' has invalid odd '{o_val}'")
                counted_outcomes += 1

    if m.get("outcome_count") is not None and int(m["outcome_count"]) != counted_outcomes:
        errs.append(
            f"{label} outcome_count mismatch: recorded={m['outcome_count']} actual={counted_outcomes}"
        )

    if "is_live" in m and not isinstance(m["is_live"], bool):
        errs.append(f"{label} is_live must be boolean")

    return errs


def validate_dataset(dataset: Any) -> Tuple[bool, List[str]]:
    errors: List[str] = []
    if not isinstance(dataset, list):
        return False, ["Root dataset must be a JSON array of sport objects"]

    if not dataset:
        return False, ["Dataset contains zero sports"]

    seen_ids: Set[str] = set()
    seen_sports: Set[str] = set()

    for group in dataset:
        if not isinstance(group, dict):
            errors.append("Sport group entry is not an object")
            continue
        sp_name = str(group.get("sport") or "").strip()
        sp_id = str(group.get("sport_id") or "").strip()
        if not sp_name or not sp_id:
            errors.append("Sport group missing 'sport' or 'sport_id'")
            continue
        if sp_id in seen_sports:
            errors.append(f"Duplicate sport_id '{sp_id}' ({sp_name})")
        seen_sports.add(sp_id)

        matches = group.get("matches")
        if not isinstance(matches, list):
            errors.append(f"Sport '{sp_name}' has invalid 'matches' field")
            continue

        for m in matches:
            if not isinstance(m, dict):
                errors.append(f"Sport '{sp_name}' contains non-object match record")
                continue
            errors.extend(validate_event(m, sp_name, seen_ids))
            if len(errors) >= 50:
                errors.append("... validation stopped after 50 errors")
                return False, errors

    return len(errors) == 0, errors


def summarize_dataset(dataset: List[Dict[str, Any]]) -> Dict[str, int]:
    total_events = 0
    total_live = 0
    total_prematch = 0
    total_markets = 0
    total_outcomes = 0
    for g in dataset:
        total_events += int(g.get("event_count") or len(g.get("matches") or []))
        total_live += int(g.get("live_count") or 0)
        total_prematch += int(g.get("prematch_count") or 0)
        total_markets += int(g.get("market_count") or 0)
        total_outcomes += int(g.get("outcome_count") or 0)
    return {
        "sports": len(dataset),
        "events": total_events,
        "live": total_live,
        "prematch": total_prematch,
        "markets": total_markets,
        "outcomes": total_outcomes,
    }
