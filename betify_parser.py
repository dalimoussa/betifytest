
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

try:
    from zoneinfo import ZoneInfo
    PARIS_TZ = ZoneInfo("Europe/Paris")
except Exception:
    PARIS_TZ = timezone(timedelta(hours=1))

PLACEHOLDER_RE = re.compile(r"\{([^{}]+)\}")


def format_exact_odd(raw_val: Any) -> Optional[str]:
    """
    Validate and format a decimal odd string accurately without losing precision.
    Returns None if blocked/invalid/outside realistic bookmaker bounds [1.001, 10000].
    """
    if raw_val is None:
        return None
    s = str(raw_val).strip().replace(",", ".")
    if not s:
        return None
    try:
        dec = Decimal(s)
    except (InvalidOperation, ValueError):
        return None
    if dec < Decimal("1.001") or dec > Decimal("10000"):
        return None
    # Keep at least 2 decimal places; preserve extra precision (e.g. 1.083) if present
    normalized = format(dec.normalize(), "f")
    if "." not in normalized:
        return f"{normalized}.00"
    int_part, frac_part = normalized.split(".", 1)
    if len(frac_part) < 2:
        frac_part = frac_part.ljust(2, "0")
    return f"{int_part}.{frac_part}"


def format_signed_number(val: str, negate: bool = False) -> str:
    """Format a handicap specifier with explicit + / - sign."""
    try:
        d = Decimal(str(val).strip())
        if negate:
            d = -d
        if d == 0:
            return "0"
        s = format(d.normalize(), "f")
        return f"+{s}" if d > 0 else s
    except (InvalidOperation, ValueError):
        return f"-{val}" if negate else str(val)


def parse_specifier(spec_str: str) -> Dict[str, str]:
    """Parse Betby specifier string like 'total=2.5|periodnr=1' into a dict."""
    result: Dict[str, str] = {}
    if not spec_str:
        return result
    for part in spec_str.split("|"):
        if "=" in part:
            k, v = part.split("=", 1)
            result[k.strip()] = v.strip()
    return result


def resolve_template(
    template: str,
    competitors: List[Dict[str, Any]],
    spec_dict: Dict[str, str],
    players_by_id: Optional[Dict[str, str]] = None,
) -> str:
    """Substitute Betby template placeholders using exact event metadata & specifiers."""
    if not template or "{" not in template:
        return template or ""

    comp1 = competitors[0].get("name", "") if len(competitors) >= 1 else ""
    comp2 = competitors[1].get("name", "") if len(competitors) >= 2 else ""

    def _replace(match: re.Match) -> str:
        token = match.group(1)
        if token == "$competitor1":
            return comp1 or "Competitor 1"
        if token == "$competitor2":
            return comp2 or "Competitor 2"
        if token == "+hcp" and "hcp" in spec_dict:
            return format_signed_number(spec_dict["hcp"], negate=False)
        if token == "-hcp" and "hcp" in spec_dict:
            return format_signed_number(spec_dict["hcp"], negate=True)
        if token == "(minute-1)" and "minute" in spec_dict:
            try:
                return str(int(spec_dict["minute"]) - 1)
            except ValueError:
                return spec_dict["minute"]
        # Ordinal markers like {!goalnr}, {!setnr}, {!quarternr}
        clean = token.lstrip("!$%")
        if clean in spec_dict:
            return spec_dict[clean]
        if token in spec_dict:
            return spec_dict[token]
        if players_by_id and token in players_by_id:
            return players_by_id[token]
        return match.group(0)

    resolved = PLACEHOLDER_RE.sub(_replace, template)
    return re.sub(r"\s{2,}", " ", resolved).strip()


def format_kickoff(scheduled_unix: Optional[int]) -> Tuple[str, str, str]:
    """Return (date_DD/MM/YYYY, kickoff_Paris_DD/MM/YYYY HH:MM:SS, kickoff_UTC_ISO)."""
    if not scheduled_unix:
        now_utc = datetime.now(timezone.utc)
        now_fr = now_utc.astimezone(PARIS_TZ)
        return (
            now_fr.strftime("%d/%m/%Y"),
            now_fr.strftime("%d/%m/%Y %H:%M:%S"),
            now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    dt_utc = datetime.fromtimestamp(int(scheduled_unix), tz=timezone.utc)
    dt_fr = dt_utc.astimezone(PARIS_TZ)
    return (
        dt_fr.strftime("%d/%m/%Y"),
        dt_fr.strftime("%d/%m/%Y %H:%M:%S"),
        dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def _find_variant_entry(
    market_id: str,
    spec_str: str,
    global_markets: Dict[str, Any],
    event_desc: Optional[Dict[str, Any]],
) -> Tuple[Optional[str], Optional[str], Dict[str, str]]:
    """
    Locate market name template, market_type, and outcome_id -> outcome_name map
    for a given (market_id, spec_str).
    Checks per-event descriptions first (outrights, player props, custom variants),
    then falls back to the global brand market templates.
    """
    global_entry = global_markets.get(market_id) if isinstance(global_markets, dict) else None
    ev_entry = None
    if isinstance(event_desc, dict):
        ev_markets = event_desc.get("markets")
        if isinstance(ev_markets, dict):
            ev_entry = ev_markets.get(market_id)

    market_type = global_entry.get("market_type") if isinstance(global_entry, dict) else None
    market_name = None
    outcome_names: Dict[str, str] = {}

    def _absorb_variant_list(vlist: Any, fallback_name: Optional[str]) -> Optional[str]:
        nonlocal outcome_names
        if not isinstance(vlist, list):
            return None
        chosen_name = fallback_name
        for v_item in vlist:
            if not isinstance(v_item, dict):
                continue
            if v_item.get("name"):
                chosen_name = v_item["name"]
            for o in v_item.get("outcomes") or []:
                if isinstance(o, dict) and o.get("id") is not None and o.get("name") is not None:
                    outcome_names[str(o["id"])] = str(o["name"])
        return chosen_name

    # 1. Per-event description (authoritative for variants / player props / outrights)
    if isinstance(ev_entry, dict):
        ev_name = ev_entry.get("name")
        ev_variants = ev_entry.get("variants") or {}
        if spec_str in ev_variants:
            market_name = _absorb_variant_list(ev_variants[spec_str], ev_name)
        elif "" in ev_variants:
            market_name = _absorb_variant_list(ev_variants[""], ev_name)
        elif ev_name:
            market_name = ev_name

    # 2. Global brand market dictionary (fills missing name / outcome labels)
    if isinstance(global_entry, dict):
        gl_name = global_entry.get("name")
        if not market_name and gl_name:
            market_name = gl_name
        gl_variants = global_entry.get("variants") or {}
        if not outcome_names:
            if spec_str in gl_variants:
                market_name = _absorb_variant_list(gl_variants[spec_str], market_name or gl_name)
            elif "" in gl_variants:
                market_name = _absorb_variant_list(gl_variants[""], market_name or gl_name)
            else:
                # Some variant markets match by prefix (e.g. variant=sr:point_range:...)
                for vk, vl in gl_variants.items():
                    if vk and spec_str and (spec_str.startswith(vk) or vk.startswith(spec_str)):
                        market_name = _absorb_variant_list(vl, market_name or gl_name)
                        break

    return market_name, market_type, outcome_names


def market_matches_filter(
    market_id: str,
    market_name: str,
    markets_filter: Optional[Dict[str, Any]],
    name_is_template: bool = False,
) -> bool:
    """
    Return True if a market passes the optional markets.json filter.
    When name_is_template=True (pre-check before event descriptions are loaded),
    only exclude by ID/non-placeholder keywords and never drop a market whose
    exact resolved name is not known yet.
    """
    if not markets_filter or not markets_filter.get("enabled"):
        return True

    mid = str(market_id).strip()
    name_low = str(market_name or "").strip().lower()

    ex_ids = {str(x).strip() for x in (markets_filter.get("exclude_ids") or [])}
    ex_names = {str(x).strip().lower() for x in (markets_filter.get("exclude_names") or [])}
    ex_kw = [str(x).strip().lower() for x in (markets_filter.get("exclude_keywords") or []) if str(x).strip()]

    if mid in ex_ids:
        return False
    if not name_is_template:
        if name_low in ex_names:
            return False
        if any(kw in name_low for kw in ex_kw):
            return False
    elif name_low and "{" not in name_low:
        if name_low in ex_names:
            return False
        if any(kw in name_low for kw in ex_kw):
            return False

    in_ids = {str(x).strip() for x in (markets_filter.get("include_ids") or [])}
    in_names = {str(x).strip().lower() for x in (markets_filter.get("include_names") or [])}
    in_kw = [str(x).strip().lower() for x in (markets_filter.get("include_keywords") or []) if str(x).strip()]

    if not in_ids and not in_names and not in_kw:
        return True

    if mid in in_ids:
        return True
    if name_is_template:
        # If include_names/include_keywords are used and final name isn't resolved yet,
        # keep it for pre-check so the final resolved-name check decides accurately.
        return bool(in_names or in_kw)
    if name_low in in_names:
        return True
    if any(kw in name_low for kw in in_kw):
        return True
    return False


def parse_event_markets(
    raw_markets: Dict[str, Any],
    competitors: List[Dict[str, Any]],
    global_markets: Dict[str, Any],
    event_desc: Optional[Dict[str, Any]] = None,
    provenance_tag: str = "api",
    markets_filter: Optional[Dict[str, Any]] = None,
) -> Tuple[Dict[str, Any], Dict[str, str], Dict[str, str], int, int]:
    """
    Parse every active market and specifier line for one event.
    Returns (markets_dict, market_source, market_provenance, market_count, outcome_count).
    """
    players_by_id: Dict[str, str] = {}
    if isinstance(event_desc, dict):
        for pl in event_desc.get("players") or []:
            if isinstance(pl, dict) and pl.get("id") and pl.get("name"):
                players_by_id[str(pl["id"])] = str(pl["name"])

    markets_out: Dict[str, Any] = {}
    market_source: Dict[str, str] = {}
    market_provenance: Dict[str, str] = {}
    used_names_by_mid: Dict[str, str] = {}
    total_outcomes = 0

    if not isinstance(raw_markets, dict):
        return markets_out, market_source, market_provenance, 0, 0

    for market_id, spec_map in raw_markets.items():
        if not isinstance(spec_map, dict) or not spec_map:
            continue

        mid_str = str(market_id)
        for spec_str, outcomes_map in spec_map.items():
            if not isinstance(outcomes_map, dict) or not outcomes_map:
                continue

            spec_clean = str(spec_str or "")
            spec_dict = parse_specifier(spec_clean)

            # Filter blocked / invalid odds strictly
            active_odds: List[Tuple[str, str]] = []
            for oid, odata in outcomes_map.items():
                if not isinstance(odata, dict):
                    continue
                if odata.get("b"):
                    continue
                odd_str = format_exact_odd(odata.get("k"))
                if odd_str is None:
                    continue
                active_odds.append((str(oid), odd_str))

            if not active_odds:
                continue

            raw_mkt_name, mkt_type, outcome_names = _find_variant_entry(
                mid_str, spec_clean, global_markets, event_desc
            )
            if not raw_mkt_name:
                raw_mkt_name = f"Market {mid_str}"

            resolved_mkt_name = resolve_template(raw_mkt_name, competitors, spec_dict, players_by_id)
            if not resolved_mkt_name:
                resolved_mkt_name = f"Market {mid_str}"

            if not market_matches_filter(mid_str, resolved_mkt_name, markets_filter):
                continue

            # Group by (market_id, resolved_mkt_name) so different markets never overwrite each other
            group_key = f"{mid_str}::{resolved_mkt_name}"
            if group_key in used_names_by_mid:
                display_name = used_names_by_mid[group_key]
            else:
                display_name = resolved_mkt_name
                if display_name in markets_out and markets_out[display_name].get("market_id") != mid_str:
                    display_name = f"{resolved_mkt_name} (#{mid_str})"
                used_names_by_mid[group_key] = display_name

            odds_by_label: Dict[str, str] = {}
            outcome_items: List[Dict[str, str]] = []
            for oid, odd_str in active_odds:
                raw_o_name = outcome_names.get(oid) or players_by_id.get(oid) or oid
                label = resolve_template(raw_o_name, competitors, spec_dict, players_by_id) or oid
                # Preserve uniqueness if two different outcome ids share a rendered label
                final_label = label
                if final_label in odds_by_label:
                    final_label = f"{label} (#{oid})"
                odds_by_label[final_label] = odd_str
                outcome_items.append({"id": oid, "name": final_label, "odds": odd_str})

            total_outcomes += len(odds_by_label)

            if display_name not in markets_out:
                markets_out[display_name] = {
                    "market_id": mid_str,
                    "market_type": mkt_type or "Unknown",
                    "lines": [],
                }
                market_source[display_name] = "live"
                market_provenance[display_name] = provenance_tag

            line_obj: Dict[str, Any] = {
                "specifier": spec_clean,
                "odds": odds_by_label,
            }
            if spec_dict:
                line_obj["specifiers"] = spec_dict
            markets_out[display_name]["lines"].append(line_obj)

    return markets_out, market_source, market_provenance, len(markets_out), total_outcomes


def build_event_url(
    target_url: str,
    sport_slug: str,
    category_slug: str,
    tournament_slug: str,
    event_slug: str,
    event_id: str,
) -> str:
    base = target_url.split("?")[0].rstrip("/")
    parts = [p for p in (sport_slug, category_slug, tournament_slug, f"{event_slug}-{event_id}") if p]
    if not parts:
        return base
    bt_path = "/" + "/".join(parts)
    return f"{base}?bt-path={quote(bt_path, safe='')}"


def build_sport_dataset(
    events_bundle: List[Dict[str, Any]],
    sports_meta: Dict[str, Dict[str, Any]],
    categories_meta: Dict[str, Dict[str, Any]],
    tournaments_meta: Dict[str, Dict[str, Any]],
    global_markets: Dict[str, Any],
    statuses_map: Dict[str, str],
    event_descriptions: Dict[str, Dict[str, Any]],
    target_url: str,
    scraped_at: str,
    sports_filter: Optional[List[str]] = None,
    markets_filter: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Assemble the final JSON dataset grouped by sport, matching the clean
    multi-sport array schema from dalimoussa/scraper.
    """
    filter_set = {s.strip().lower() for s in (sports_filter or []) if s.strip()}
    grouped: Dict[str, Dict[str, Any]] = {}

    for item in events_bundle:
        event_id = str(item["event_id"])
        event_raw = item["event"]
        is_live = bool(item["is_live"])
        prov = str(item.get("provenance", "snapshot"))

        desc = event_raw.get("desc") or {}
        state = event_raw.get("state") or {}
        sport_id = str(desc.get("sport") or "")
        if not sport_id:
            continue

        sp_info = sports_meta.get(sport_id) or {}
        sport_name = sp_info.get("name") or f"Sport {sport_id}"
        sport_slug = sp_info.get("slug") or sport_id

        if filter_set and sport_name.lower() not in filter_set and sport_slug.lower() not in filter_set and sport_id not in filter_set:
            continue

        cat_id = str(desc.get("category") or "")
        cat_info = categories_meta.get(cat_id) or {}
        cat_name = cat_info.get("name") or ""
        cat_slug = cat_info.get("slug") or ""
        country_code = cat_info.get("country_code") or ""

        tourn_id = str(desc.get("tournament") or "")
        tourn_info = tournaments_meta.get(tourn_id) or {}
        tourn_name = tourn_info.get("name") or cat_name or sport_name
        tourn_slug = tourn_info.get("slug") or ""

        event_type = str(desc.get("type") or "match")
        raw_competitors = desc.get("competitors") or []
        competitors = [
            {
                "id": str(c.get("id", "")),
                "name": str(c.get("name", "")).strip(),
                "abbreviation": str(c.get("abbreviation", "") or ""),
                "country_code": str(c.get("country_code", "") or ""),
            }
            for c in raw_competitors
            if isinstance(c, dict) and c.get("name")
        ]

        if not competitors:
            continue

        home = competitors[0]["name"]
        away = competitors[1]["name"] if (event_type == "match" and len(competitors) >= 2) else ""
        if event_type == "match" and not away:
            continue

        date_str, kickoff_str, kickoff_utc = format_kickoff(desc.get("scheduled"))
        match_status_code = state.get("match_status")
        match_status = statuses_map.get(str(match_status_code), "") if match_status_code is not None else ""
        raw_status_code = state.get("status")
        if raw_status_code == 1 or is_live:
            ev_status = "live"
            is_live_final = True
        elif raw_status_code == 3:
            ev_status = "suspended"
            is_live_final = is_live
        else:
            ev_status = "prematch"
            is_live_final = False

        ev_desc = event_descriptions.get(event_id)
        markets_out, mkt_source, mkt_prov, mkt_count, out_count = parse_event_markets(
            raw_markets=event_raw.get("markets") or {},
            competitors=competitors,
            global_markets=global_markets,
            event_desc=ev_desc,
            provenance_tag=prov,
            markets_filter=markets_filter,
        )

        # Skip events with zero active odds
        if mkt_count == 0 or out_count == 0:
            continue

        record: Dict[str, Any] = {
            "id": event_id,
            "source": "betify10.sh",
            "event_type": event_type,
            "is_live": is_live_final,
            "status": ev_status,
            "match_status_code": match_status_code,
            "match_status": match_status,
            "date": date_str,
            "kickoff": kickoff_str,
            "kickoff_utc": kickoff_utc,
            "scraped_at": scraped_at,
            "category": cat_name,
            "country_code": country_code,
            "competition": tourn_name,
            "home": home,
            "away": away,
            "competitors": competitors,
            "score": event_raw.get("score") if is_live_final else None,
            "clock": state.get("clock") if is_live_final else None,
            "has_player_props": bool(desc.get("player_props")),
            "has_bet_builder": bool(desc.get("bet_builder")),
            "url": build_event_url(target_url, sport_slug, cat_slug, tourn_slug, str(desc.get("slug") or ""), event_id),
            "market_count": mkt_count,
            "outcome_count": out_count,
            "markets": markets_out,
            "market_source": mkt_source,
            "market_provenance": mkt_prov,
        }

        if sport_id not in grouped:
            grouped[sport_id] = {
                "sport": sport_name,
                "sport_id": sport_id,
                "slug": sport_slug,
                "priority": int(sp_info.get("priority") or 0),
                "status": "available",
                "event_count": 0,
                "live_count": 0,
                "prematch_count": 0,
                "market_count": 0,
                "outcome_count": 0,
                "matches": [],
            }

        grp = grouped[sport_id]
        grp["matches"].append(record)
        grp["event_count"] += 1
        if is_live_final:
            grp["live_count"] += 1
        else:
            grp["prematch_count"] += 1
        grp["market_count"] += mkt_count
        grp["outcome_count"] += out_count

    # Sort sports by Betby display priority (descending, matching the site sidebar) then name
    ordered = sorted(
        grouped.values(),
        key=lambda g: (-g["priority"], g["sport"].lower()),
    )
    for g in ordered:
        g["matches"].sort(key=lambda m: (0 if m["is_live"] else 1, m["kickoff_utc"], m["competition"], m["home"]))
    return ordered
