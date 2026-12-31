"""
Betify Multi-Sport Live & Prematch Odds Scraper (CDP Pipeline)
==============================================================
Connects to a visible Google Chrome window via Chrome DevTools Protocol (CDP),
discovers Betify's live Betby sportsbook feed, extracts EVERY sport, event,
participant (teams/clubs/players/outrights), and active odds market, validates
zero synthetic/invalid data, and writes cleanly to JSON.

Usage:
    python main.py --out all_matches.json --mode full
    python main.py --out all_matches.json --mode fast
    python main.py --verify-only --out all_matches.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

# ============================================================================
# SPORTS TO SCRAPE (True = scrape, False = skip)
# Set USE_SPORT_FILTER = False to scrape EVERY sport on Betify automatically.
# You can also override this at runtime with: --sports "Football,Tennis"
# ============================================================================
USE_SPORT_FILTER = True

SPORTS_ENABLED: Dict[str, bool] = {
    # Main sports
    "Football": True,
    "Tennis": True,
    "Basketball": True,
    "Handball": True,
    "Cyclisme": True,
    "Golf": True,
    "Formule 1": True,

    # Other real sports
    "Hockey sur glace": False,
    "Volley-ball": False,
    "Rugby à XV": False,
    "Rugby à 13": False,
    "Football américain": False,
    "Baseball": False,
    "Arts martiaux mixtes": False,
    "Boxe": False,
    "Tennis de table": False,
    "Fléchettes": False,
    "Snooker": False,
    "Cricket": False,
    "Futsal": False,
    "Water-polo": False,
    "Football Australien": False,
    "Basket-ball à trois": False,
    "Bandy": False,
    "Floorball": False,
    "Crosse": False,
    "Kabaddi": False,
    "Sumo": False,
    "Catch": False,
    "Echecs": False,
    "Biathlon": False,
    "Ski alpin": False,
    "Saut à ski": False,
    "Cross-country": False,
    "Nascar": False,
    "Courses d'IndyCar": False,
    "Speedway": False,

    # Esports / Virtual
    "eFootball": False,
    "eFootball : Volta": False,
    "eFootball : Pénalty": False,
    "FC 27": False,
    "eBasket-ball": False,
    "NBA 2K27": False,
    "eTennis": False,
    "AO Tennis 2": False,
    "eCombat": False,
    "V-Cricket": False,
    "eCricket : Chauves-souris de X-Battle": False,
    "eVaquejada": False,
    "Counter-Strike": False,
    "Dota 2": False,
    "League of Legends": False,
    "King of Glory": False,
    "Mobile Legends": False,
    "Call of Duty": False,
}

from betify_cdp import BetifyCDPSession, load_config
from betify_parser import (
    build_sport_dataset,
    exclude_only_filter,
    has_include_rules,
    market_matches_filter,
    resolve_sport_markets_filter,
)
from validation import summarize_dataset, validate_dataset


def load_markets_filter(path: str) -> Dict[str, Any]:
    """Load optional markets.json filter configuration."""
    defaults: Dict[str, Any] = {
        "enabled": False,
        "fetch_player_descriptions": True,
        "keep_unmatched_sports": True,
        "include_ids": [],
        "include_names": [],
        "include_keywords": [],
        "exclude_ids": [],
        "exclude_names": [],
        "exclude_keywords": [],
        "by_sport": {},
    }
    if not path or not os.path.exists(path):
        return defaults
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as exc:
        print(f"  [WARN] Could not parse {path} ({exc}); keeping all markets.")
        return defaults
    if not isinstance(raw, dict):
        return defaults

    def _str_list(vals: Any) -> List[str]:
        if not isinstance(vals, list):
            return []
        return [str(v).strip() for v in vals if str(v).strip()]

    cfg = dict(defaults)
    cfg["enabled"] = bool(raw.get("enabled", False))
    cfg["fetch_player_descriptions"] = bool(raw.get("fetch_player_descriptions", True))
    cfg["keep_unmatched_sports"] = bool(raw.get("keep_unmatched_sports", True))
    for key in (
        "include_ids",
        "include_names",
        "include_keywords",
        "exclude_ids",
        "exclude_names",
        "exclude_keywords",
    ):
        cfg[key] = _str_list(raw.get(key))

    raw_by_sport = raw.get("by_sport")
    by_sport_clean: Dict[str, Dict[str, Any]] = {}
    if isinstance(raw_by_sport, dict):
        for sp_name, entry in raw_by_sport.items():
            sp_key = str(sp_name).strip()
            if not sp_key or sp_key.startswith("_") or not isinstance(entry, dict):
                continue
            sp_cfg: Dict[str, Any] = {
                "enabled": bool(entry.get("enabled", True)),
            }
            if "fetch_player_descriptions" in entry:
                sp_cfg["fetch_player_descriptions"] = bool(entry["fetch_player_descriptions"])
            for key in (
                "include_ids",
                "include_names",
                "include_keywords",
                "exclude_ids",
                "exclude_names",
                "exclude_keywords",
            ):
                if key in entry:
                    sp_cfg[key] = _str_list(entry.get(key))
            by_sport_clean[sp_key] = sp_cfg
    cfg["by_sport"] = by_sport_clean
    return cfg


def _merge_meta(target: Dict[str, Any], incoming: Optional[Dict[str, Any]]) -> None:
    if not isinstance(incoming, dict):
        return
    for k, v in incoming.items():
        if isinstance(v, dict):
            target[str(k)] = v


def _fetch_snapshot(session: BetifyCDPSession, feed_name: str, lang: str, retries: int = 2) -> Optional[Dict[str, Any]]:
    """Fetch a complete Betby v5 snapshot (live or prematch)."""
    init_path = f"/api/v5/{feed_name}/brand/{session.brand_id}/{lang}/0"
    st, init_data = session.fetch_json(init_path, retries=retries)
    if st != 200 or not isinstance(init_data, dict) or "version" not in init_data:
        print(f"  [WARN] Could not fetch {feed_name} snapshot index (status={st})")
        return None
    version = init_data["version"]
    snap_path = f"/api/v5/{feed_name}/brand/{session.brand_id}/{lang}/{version}"
    st, snap = session.fetch_json(snap_path, retries=retries)
    if st != 200 or not isinstance(snap, dict):
        print(f"  [WARN] Could not fetch {feed_name} snapshot v={version} (status={st})")
        return None
    return snap


def _needs_event_description(
    ev_raw: Dict[str, Any],
    global_markets: Dict[str, Any],
    check_player_props_flag: bool = True,
    markets_filter: Optional[Dict[str, Any]] = None,
) -> bool:
    """Return True if an event needs /api/v3/descriptions/.../event/{id}/{lang}."""
    filter_active = bool(markets_filter and markets_filter.get("enabled"))
    allow_player_descs = True if not filter_active else bool(markets_filter.get("fetch_player_descriptions", True))

    raw_markets = ev_raw.get("markets") or {}
    if not isinstance(raw_markets, dict):
        return False

    # Check if at least one market could pass markets_filter before fetching descriptions
    def _market_may_pass(mid_str: str) -> bool:
        if not filter_active:
            return True
        gl_entry = global_markets.get(mid_str) or {}
        gl_name = str(gl_entry.get("name") or "")
        # When global name contains placeholders or is missing, check ID/keyword safely
        return market_matches_filter(
            mid_str,
            gl_name,
            markets_filter,
            name_is_template=(not gl_name or "{" in gl_name),
        )

    kept_mids = [str(mid) for mid in raw_markets.keys() if _market_may_pass(str(mid))]
    if filter_active and not kept_mids:
        return False

    desc = ev_raw.get("desc") or {}
    if desc.get("type") in ("tournament", "stage"):
        return True
    ids_only_filter = (
        filter_active
        and bool(markets_filter.get("include_ids"))
        and not markets_filter.get("include_names")
        and not markets_filter.get("include_keywords")
    )
    if allow_player_descs and check_player_props_flag and not ids_only_filter and desc.get("player_props"):
        return True

    for mid_str in kept_mids:
        spec_map = raw_markets.get(mid_str)
        if mid_str == "2000000":
            return True
        if not isinstance(spec_map, dict):
            continue
        gl_entry = global_markets.get(mid_str) or {}
        gl_variants = gl_entry.get("variants") or {}
        for spec_str, outs_map in spec_map.items():
            s = str(spec_str or "")
            if s.startswith("variant=") and s not in gl_variants:
                return True
            if allow_player_descs and ("playerprops" in s or "outcometext" in s):
                return True
            if isinstance(outs_map, dict):
                for oid in outs_map.keys():
                    os_str = str(oid)
                    if ":" in os_str:
                        if not allow_player_descs and os_str.startswith("ab:player:"):
                            continue
                        return True
    return False


def _resolve_sports_filter(args, config: Dict[str, Any]) -> List[str]:
    if getattr(args, "all_sports", False):
        return []
    sports_filter: List[str] = []
    if args.sports:
        sports_filter = [s.strip() for s in args.sports.split(",") if s.strip()]
    elif isinstance(config.get("sports_filter"), list) and config["sports_filter"]:
        sports_filter = [str(s).strip() for s in config["sports_filter"] if str(s).strip()]
    elif USE_SPORT_FILTER:
        sports_filter = [name for name, enabled in SPORTS_ENABLED.items() if enabled]
        if not sports_filter:
            raise RuntimeError("No sports enabled in SPORTS_ENABLED at the top of main.py.")
    return sports_filter


def run_list_markets(args, config: Dict[str, Any]) -> bool:
    """Fetch and write available_markets.json (all templates + markets seen per sport)."""
    start_time = time.time()
    lang = args.lang or config.get("lang", "fr")
    include_prematch = (not args.no_prematch) and bool(config.get("include_prematch", True))
    include_live = (not args.no_live) and bool(config.get("include_live", True))
    default_sample = 2 if getattr(args, "all_sports", False) else 3
    sample_per_sport = int(args.limit) if args.limit and args.limit > 0 else default_sample
    use_v4_sample = args.mode != "fast"
    concurrency = int(args.concurrency or config.get("concurrency", 2))
    delay_ms = int(args.delay_ms if args.delay_ms is not None else max(350, int(config.get("request_delay_ms", 350))))
    retries = int(config.get("max_retries", 1))
    max_blocks = int(config.get("max_consecutive_blocks", 3))
    out_path = args.out or "available_markets.json"

    sports_filter = _resolve_sports_filter(args, config)
    filter_set = {s.lower() for s in sports_filter}
    if filter_set:
        print(f"  [*] Sport filter active ({len(sports_filter)}): {', '.join(sports_filter)}")

    if args.url:
        config = dict(config)
        config["target_url"] = args.url

    def _sort_mid_key(mid_str: str) -> Tuple[int, str]:
        return (0, f"{int(mid_str):012d}") if mid_str.isdigit() else (1, mid_str)

    try:
        with BetifyCDPSession(config) as session:
            print(f"  [*] Loading market dictionary (lang={lang})...")
            st_m, global_markets = session.fetch_json(
                f"/api/v3/descriptions/brand/{session.brand_id}/markets/{lang}",
                retries=retries,
            )
            if st_m != 200 or not isinstance(global_markets, dict):
                raise RuntimeError(f"Failed to load Betby market dictionary (status={st_m})")
            print(f"  [*] Loaded {len(global_markets)} market templates.")

            sports_meta: Dict[str, Any] = {}
            events_by_id: Dict[str, Dict[str, Any]] = {}

            if include_prematch:
                print("  [*] Fetching prematch snapshot...")
                pre_snap = _fetch_snapshot(session, "prematch", lang, retries=retries)
                if pre_snap:
                    _merge_meta(sports_meta, pre_snap.get("sports"))
                    for eid, ev in (pre_snap.get("events") or {}).items():
                        if isinstance(ev, dict):
                            events_by_id[str(eid)] = {"event_id": str(eid), "event": ev, "feed": "prematch"}

            if include_live:
                print("  [*] Fetching live snapshot...")
                live_snap = _fetch_snapshot(session, "live", lang, retries=retries)
                if live_snap:
                    _merge_meta(sports_meta, live_snap.get("sports"))
                    for eid, ev in (live_snap.get("events") or {}).items():
                        if isinstance(ev, dict):
                            events_by_id[str(eid)] = {"event_id": str(eid), "event": ev, "feed": "live"}

            if not events_by_id:
                raise RuntimeError("No events returned from Betby snapshots.")

            items_by_sport: Dict[str, List[Dict[str, Any]]] = {}
            snap_counts: Dict[str, Dict[str, int]] = {}
            for item in events_by_id.values():
                desc = item["event"].get("desc") or {}
                sid = str(desc.get("sport") or "")
                if not sid:
                    continue
                sp_info = sports_meta.get(sid) or {}
                sp_name = str(sp_info.get("name") or "")
                sp_slug = str(sp_info.get("slug") or "")
                if filter_set and sp_name.lower() not in filter_set and sp_slug.lower() not in filter_set and sid not in filter_set:
                    continue
                items_by_sport.setdefault(sid, []).append(item)
                raw_mkts = item["event"].get("markets") or {}
                if isinstance(raw_mkts, dict):
                    sp_c = snap_counts.setdefault(sid, {})
                    for mid, spec_map in raw_mkts.items():
                        if isinstance(spec_map, dict) and spec_map:
                            mid_str = str(mid)
                            sp_c[mid_str] = sp_c.get(mid_str, 0) + 1

            v4_counts: Dict[str, Dict[str, int]] = {}
            v4_upgraded = 0
            if use_v4_sample and items_by_sport:
                ev_url_to_meta: Dict[str, Tuple[str, str]] = {}
                ev_urls: List[str] = []
                for sid, sp_items in items_by_sport.items():
                    ranked = sorted(
                        sp_items,
                        key=lambda it: (
                            0 if (it["event"].get("desc") or {}).get("type") == "match" else 1,
                            0 if (it["event"].get("desc") or {}).get("player_props") else 1,
                            -len(it["event"].get("markets") or {}),
                        ),
                    )
                    for it in ranked[:sample_per_sport]:
                        u = f"/api/v4/{it['feed']}/brand/{session.brand_id}/event/{lang}/{it['event_id']}"
                        ev_url_to_meta[u] = (sid, it["event_id"])
                        ev_urls.append(u)

                if ev_urls:
                    print(
                        f"  [*] Sampling up to {sample_per_sport} events/sport on v4 "
                        f"({len(ev_urls)} requests total, concurrency={concurrency}, delay={delay_ms}ms)..."
                    )
                    batch_res = session.fetch_json_batch(
                        ev_urls,
                        concurrency=concurrency,
                        delay_ms=delay_ms,
                        retries=retries,
                        chunk_size=20,
                        max_consecutive_blocks=max_blocks,
                        label="sample-markets",
                    )
                    for u, (st, data) in batch_res.items():
                        if st != 200 or not isinstance(data, dict):
                            continue
                        sid, eid = ev_url_to_meta[u]
                        full_ev = (data.get("events") or {}).get(eid)
                        raw_mkts = full_ev.get("markets") if isinstance(full_ev, dict) else None
                        if isinstance(raw_mkts, dict) and raw_mkts:
                            v4_upgraded += 1
                            sp_c = v4_counts.setdefault(sid, {})
                            for mid, spec_map in raw_mkts.items():
                                if isinstance(spec_map, dict) and spec_map:
                                    mid_str = str(mid)
                                    sp_c[mid_str] = sp_c.get(mid_str, 0) + 1
                    print(f"    -> Sampled {v4_upgraded}/{len(ev_urls)} events on v4.")

            ordered_sids = sorted(
                items_by_sport.keys(),
                key=lambda sid: (
                    -int((sports_meta.get(sid) or {}).get("priority") or 0),
                    str((sports_meta.get(sid) or {}).get("name") or sid).lower(),
                ),
            )
            by_sport_out: Dict[str, List[Dict[str, Any]]] = {}
            for sid in ordered_sids:
                sp_name = str((sports_meta.get(sid) or {}).get("name") or f"Sport {sid}")
                sc = snap_counts.get(sid, {})
                vc = v4_counts.get(sid, {})
                all_mids = set(sc.keys()) | set(vc.keys())
                entries: List[Dict[str, Any]] = []
                for mid in all_mids:
                    gl = global_markets.get(mid) or {}
                    entries.append({
                        "id": mid,
                        "name": str(gl.get("name") or f"Market {mid}"),
                        "market_type": str(gl.get("market_type") or "Unknown"),
                        "in_snapshot": mid in sc,
                        "seen_in_snapshot": sc.get(mid, 0),
                        "seen_in_v4_sample": vc.get(mid, 0),
                    })
                entries.sort(
                    key=lambda e: (
                        0 if e["in_snapshot"] else 1,
                        -e["seen_in_snapshot"],
                        -e["seen_in_v4_sample"],
                        _sort_mid_key(e["id"]),
                    )
                )
                by_sport_out[sp_name] = entries

            all_templates: List[Dict[str, str]] = []
            for mid in sorted(global_markets.keys(), key=_sort_mid_key):
                gl = global_markets.get(mid) or {}
                if not isinstance(gl, dict):
                    continue
                all_templates.append({
                    "id": str(mid),
                    "name": str(gl.get("name") or f"Market {mid}"),
                    "market_type": str(gl.get("market_type") or "Unknown"),
                })

            payload = {
                "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "lang": lang,
                "source": "betify10.sh",
                "sampled_per_sport": sample_per_sport if use_v4_sample else 0,
                "v4_upgraded_events": v4_upgraded,
                "total_templates": len(all_templates),
                "by_sport": by_sport_out,
                "all_templates": all_templates,
            }

            out_dir = os.path.dirname(os.path.abspath(out_path))
            os.makedirs(out_dir, exist_ok=True)
            tmp_path = f"{out_path}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, out_path)

            elapsed = time.time() - start_time
            print("\n" + "=" * 72)
            print("  AVAILABLE MARKETS REPORT")
            print("=" * 72)
            for sp_name, entries in by_sport_out.items():
                snap_n = sum(1 for e in entries if e["in_snapshot"])
                v4_only_n = len(entries) - snap_n
                print(
                    f"  * {sp_name:<34}: {len(entries):>4} markets "
                    f"(snapshot={snap_n:>3}, v4_extra={v4_only_n:>3})"
                )
            print("-" * 72)
            print(f"  Total Sports      : {len(by_sport_out)}")
            print(f"  Global Templates  : {len(all_templates)}")
            print(f"  Execution Time    : {elapsed:.2f} s")
            print(f"  Output File       : {os.path.abspath(out_path)}")
            print("=" * 72)
            return True
    except Exception as exc:
        print(f"\n[ERROR] --list-markets failed: {exc}")
        return False


def run_scrape(args, config: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], float]:
    start_time = time.time()
    lang = args.lang or config.get("lang", "fr")
    mode = args.mode or config.get("mode", "fast")
    include_prematch = (not args.no_prematch) and bool(config.get("include_prematch", True))
    include_live = (not args.no_live) and bool(config.get("include_live", True))
    fetch_descs = (not args.no_descriptions) and bool(config.get("fetch_event_descriptions", True))
    concurrency = int(args.concurrency or config.get("concurrency", 2))
    delay_ms = int(args.delay_ms if args.delay_ms is not None else config.get("request_delay_ms", 350))
    retries = int(config.get("max_retries", 1))
    max_blocks = int(config.get("max_consecutive_blocks", 3))

    sports_filter = _resolve_sports_filter(args, config)
    filter_set = {s.lower() for s in sports_filter}
    if filter_set:
        print(f"  [*] Sport filter active ({len(sports_filter)}): {', '.join(sports_filter)}")

    default_markets_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "markets.json")
    markets_path = args.markets_file or default_markets_path
    markets_filter = load_markets_filter(markets_path)
    if markets_filter.get("enabled"):
        summary_parts = [
            f"{k}={len(markets_filter[k])}"
            for k in (
                "include_ids",
                "include_names",
                "include_keywords",
                "exclude_ids",
                "exclude_names",
                "exclude_keywords",
                "by_sport",
            )
            if markets_filter.get(k)
        ]
        summary_str = ", ".join(summary_parts) if summary_parts else "no rules (keeping all)"
        print(
            f"  [*] Market filter active ({os.path.basename(markets_path)}): "
            f"{summary_str} | keep_unmatched_sports={markets_filter.get('keep_unmatched_sports', True)} "
            f"| fetch_player_descriptions={markets_filter.get('fetch_player_descriptions', True)}"
        )

    limit_per_sport = int(args.limit) if args.limit and args.limit > 0 else 0
    scraped_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if args.url:
        config = dict(config)
        config["target_url"] = args.url

    with BetifyCDPSession(config) as session:
        # 1. Dictionaries (market templates & match statuses)
        print(f"  [*] Loading market & status dictionaries (lang={lang})...")
        st_m, global_markets = session.fetch_json(
            f"/api/v3/descriptions/brand/{session.brand_id}/markets/{lang}",
            retries=retries,
        )
        if st_m != 200 or not isinstance(global_markets, dict):
            raise RuntimeError(f"Failed to load Betby market dictionary (status={st_m})")

        st_s, statuses_map = session.fetch_json(
            f"/api/v1/descriptions/statuses/{lang}",
            retries=retries,
        )
        if st_s != 200 or not isinstance(statuses_map, dict):
            statuses_map = {}

        print(f"  [*] Loaded {len(global_markets)} market templates and {len(statuses_map)} status labels.")

        # 2. Snapshots (prematch + live)
        sports_meta: Dict[str, Any] = {}
        categories_meta: Dict[str, Any] = {}
        tournaments_meta: Dict[str, Any] = {}
        events_by_id: Dict[str, Dict[str, Any]] = {}

        if include_prematch:
            print("  [*] Fetching prematch snapshot...")
            pre_snap = _fetch_snapshot(session, "prematch", lang, retries=retries)
            if pre_snap:
                _merge_meta(sports_meta, pre_snap.get("sports"))
                _merge_meta(categories_meta, pre_snap.get("categories"))
                _merge_meta(tournaments_meta, pre_snap.get("tournaments"))
                pre_events = pre_snap.get("events") or {}
                for eid, ev in pre_events.items():
                    if isinstance(ev, dict):
                        events_by_id[str(eid)] = {
                            "event_id": str(eid),
                            "event": ev,
                            "is_live": False,
                            "feed": "prematch",
                            "provenance": "snapshot",
                        }
                print(f"    -> Prematch: {len(pre_events)} events across {len(pre_snap.get('sports') or {})} sports")

        if include_live:
            print("  [*] Fetching live snapshot...")
            live_snap = _fetch_snapshot(session, "live", lang, retries=retries)
            if live_snap:
                _merge_meta(sports_meta, live_snap.get("sports"))
                _merge_meta(categories_meta, live_snap.get("categories"))
                _merge_meta(tournaments_meta, live_snap.get("tournaments"))
                live_events = live_snap.get("events") or {}
                for eid, ev in live_events.items():
                    if isinstance(ev, dict):
                        events_by_id[str(eid)] = {
                            "event_id": str(eid),
                            "event": ev,
                            "is_live": True,
                            "feed": "live",
                            "provenance": "snapshot",
                        }
                print(f"    -> Live: {len(live_events)} events across {len(live_snap.get('sports') or {})} sports")

        if not events_by_id:
            raise RuntimeError("No events returned from Betby snapshots.")

        # Apply sport filter & optional per-sport limit BEFORE full v4 fetches
        selected_bundle: List[Dict[str, Any]] = []
        counts_by_sport: Dict[str, int] = {}
        for item in events_by_id.values():
            desc = item["event"].get("desc") or {}
            sid = str(desc.get("sport") or "")
            sp_info = sports_meta.get(sid) or {}
            sp_name = str(sp_info.get("name") or "")
            sp_slug = str(sp_info.get("slug") or "")
            if filter_set and sp_name.lower() not in filter_set and sp_slug.lower() not in filter_set and sid not in filter_set:
                continue
            if limit_per_sport > 0:
                if counts_by_sport.get(sid, 0) >= limit_per_sport:
                    continue
                counts_by_sport[sid] = counts_by_sport.get(sid, 0) + 1
            selected_bundle.append(item)

        print(f"  [*] Selected {len(selected_bundle)} events total (mode={mode}).")

        # 3. Full per-event markets (v4) in full mode
        if mode == "full" and selected_bundle:
            ev_url_to_item: Dict[str, Dict[str, Any]] = {}
            ev_urls: List[str] = []
            for item in selected_bundle:
                u = f"/api/v4/{item['feed']}/brand/{session.brand_id}/event/{lang}/{item['event_id']}"
                ev_url_to_item[u] = item
                ev_urls.append(u)

            print(f"  [*] Fetching FULL markets for {len(ev_urls)} events (concurrency={concurrency}, delay={delay_ms}ms)...")
            batch_res = session.fetch_json_batch(
                ev_urls,
                concurrency=concurrency,
                delay_ms=delay_ms,
                retries=retries,
                chunk_size=20,
                max_consecutive_blocks=max_blocks,
                label="full-markets",
            )
            upgraded = 0
            for u, (st, data) in batch_res.items():
                if st != 200 or not isinstance(data, dict):
                    continue
                item = ev_url_to_item[u]
                eid = item["event_id"]
                _merge_meta(sports_meta, data.get("sports"))
                _merge_meta(categories_meta, data.get("categories"))
                _merge_meta(tournaments_meta, data.get("tournaments"))
                ev_map = data.get("events") or {}
                full_ev = ev_map.get(eid)
                if isinstance(full_ev, dict) and full_ev.get("markets"):
                    # Keep snapshot metadata if v4 omitted any desc/state/score fields
                    merged_ev = dict(item["event"])
                    for key in ("desc", "state", "score"):
                        if isinstance(full_ev.get(key), dict):
                            merged_ev[key] = full_ev[key]
                    merged_ev["markets"] = full_ev["markets"]
                    item["event"] = merged_ev
                    item["provenance"] = "api"
                    upgraded += 1
            print(f"    -> Upgraded {upgraded}/{len(ev_urls)} events with full v4 markets.")

        # 4. Event descriptions for outrights, player props, and custom variants
        event_descriptions: Dict[str, Dict[str, Any]] = {}
        if fetch_descs and selected_bundle:
            effective_filter_by_sport: Dict[str, Optional[Dict[str, Any]]] = {}
            if markets_filter.get("enabled"):
                events_by_sport: Dict[str, List[Dict[str, Any]]] = {}
                for item in selected_bundle:
                    sid = str((item["event"].get("desc") or {}).get("sport") or "")
                    events_by_sport.setdefault(sid, []).append(item)
                for sid, sp_items in events_by_sport.items():
                    sp_info = sports_meta.get(sid) or {}
                    sp_filter = resolve_sport_markets_filter(
                        markets_filter,
                        str(sp_info.get("name") or ""),
                        str(sp_info.get("slug") or ""),
                        sid,
                    )
                    if (
                        sp_filter
                        and sp_filter.get("enabled")
                        and not sp_filter.get("has_sport_override")
                        and sp_filter.get("keep_unmatched_sports", True)
                        and has_include_rules(sp_filter)
                    ):
                        any_match = False
                        for it in sp_items:
                            raw_mkts = it["event"].get("markets") or {}
                            if not isinstance(raw_mkts, dict):
                                continue
                            for mid in raw_mkts.keys():
                                mid_str = str(mid)
                                gl_name = str((global_markets.get(mid_str) or {}).get("name") or "")
                                if market_matches_filter(
                                    mid_str,
                                    gl_name,
                                    sp_filter,
                                    name_is_template=(not gl_name or "{" in gl_name),
                                ):
                                    any_match = True
                                    break
                            if any_match:
                                break
                        if not any_match:
                            sp_filter = exclude_only_filter(sp_filter)
                    effective_filter_by_sport[sid] = sp_filter

            desc_targets = [
                item for item in selected_bundle
                if _needs_event_description(
                    item["event"],
                    global_markets,
                    check_player_props_flag=(item.get("provenance") == "api"),
                    markets_filter=(
                        effective_filter_by_sport.get(str((item["event"].get("desc") or {}).get("sport") or ""))
                        if markets_filter.get("enabled")
                        else markets_filter
                    ),
                )
            ]
            if desc_targets:
                desc_url_to_eid: Dict[str, str] = {}
                desc_urls: List[str] = []
                for item in desc_targets:
                    u = f"/api/v3/descriptions/brand/{session.brand_id}/event/{item['event_id']}/{lang}"
                    desc_url_to_eid[u] = item["event_id"]
                    desc_urls.append(u)
                print(f"  [*] Fetching participant/player descriptions for {len(desc_urls)} events...")
                desc_res = session.fetch_json_batch(
                    desc_urls,
                    concurrency=concurrency,
                    delay_ms=delay_ms,
                    retries=retries,
                    chunk_size=20,
                    max_consecutive_blocks=max_blocks,
                    label="event-descs",
                )
                resolved_cnt = 0
                for u, (st, data) in desc_res.items():
                    if st == 200 and isinstance(data, dict):
                        event_descriptions[desc_url_to_eid[u]] = data
                        resolved_cnt += 1
                print(f"    -> Loaded {resolved_cnt}/{len(desc_urls)} event descriptions.")

        # 5. Assemble normalized JSON dataset grouped by sport
        print("  [*] Building normalized multi-sport JSON dataset...")
        dataset = build_sport_dataset(
            events_bundle=selected_bundle,
            sports_meta=sports_meta,
            categories_meta=categories_meta,
            tournaments_meta=tournaments_meta,
            global_markets=global_markets,
            statuses_map=statuses_map,
            event_descriptions=event_descriptions,
            target_url=config.get("target_url", "https://betify10.sh/fr/sport"),
            scraped_at=scraped_at,
            sports_filter=sports_filter,
            markets_filter=markets_filter,
        )

    elapsed = time.time() - start_time
    return dataset, elapsed


def run_single_cycle(args, config: Dict[str, Any], cycle_num: int = 1) -> bool:
    print("\n" + "=" * 72)
    print(f"  CYCLE #{cycle_num} - BETIFY MULTI-SPORT SCRAPER (LIVE CDP PIPELINE)")
    print("=" * 72)

    try:
        dataset, elapsed = run_scrape(args, config)
    except Exception as exc:
        print(f"\n[ERROR] Scrape cycle failed: {exc}")
        return False

    print("\n" + "=" * 72)
    print("  RUNNING PROGRAMMATIC VALIDATION ENGINE")
    print("=" * 72)

    ok, errors = validate_dataset(dataset)
    if not ok:
        print("[CRITICAL] Dataset failed strict validation:")
        for err in errors[:30]:
            print(f"  [X] {err}")
        print("\nCycle aborted to prevent invalid output from being written.")
        return False

    print("[OK] Validation passed: ZERO synthetic odds, ZERO invalid/blocked odds, ZERO duplicate events.")

    out_path = args.out or config.get("output_file", "all_matches.json")
    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    tmp_path = f"{out_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(dataset, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, out_path)

    totals = summarize_dataset(dataset)
    print("\n" + "=" * 72)
    print(f"  EXTRACTION SUMMARY REPORT (CYCLE #{cycle_num})")
    print("=" * 72)
    for g in dataset:
        print(
            f"  * {g['sport']:<34}: {g['event_count']:>4} events "
            f"(live={g['live_count']:>3}, pre={g['prematch_count']:>3}) | "
            f"{g['market_count']:>6} markets | {g['outcome_count']:>7} odds"
        )
    print("-" * 72)
    print(f"  Total Sports      : {totals['sports']}")
    print(f"  Total Events      : {totals['events']} (live={totals['live']}, prematch={totals['prematch']})")
    print(f"  Total Markets     : {totals['markets']}")
    print(f"  Total Active Odds : {totals['outcomes']}")
    print(f"  Execution Time    : {elapsed:.2f} s")
    print(f"  Output File       : {os.path.abspath(out_path)}")
    print(f"  File Size         : {os.path.getsize(out_path) / (1024 * 1024):.2f} MB")
    print("=" * 72)
    return True


def main() -> None:
    config = load_config()
    parser = argparse.ArgumentParser(description="Betify Multi-Sport Live & Prematch Odds Scraper")
    parser.add_argument("--out", default=None, help="Output JSON file path (default: all_matches.json, or available_markets.json with --list-markets)")
    parser.add_argument("--url", default=None, help="Override target sportsbook URL (default from config.json)")
    parser.add_argument("--lang", default=None, choices=["fr", "en"], help="Language for sport/market names (default: fr)")
    parser.add_argument("--mode", default=None, choices=["full", "fast"], help="full = all markets per event, fast = snapshot main markets")
    parser.add_argument("--sports", default=None, help="Comma-separated sport names/slugs/ids to scrape (default: ALL sports)")
    parser.add_argument("--all-sports", action="store_true", help="Ignore SPORTS_ENABLED and process every sport available")
    parser.add_argument("--markets-file", default=None, help="Path to markets.json filter file (default: markets.json)")
    parser.add_argument("--list-markets", action="store_true", help="Write available_markets.json (all templates + markets per sport)")
    parser.add_argument("--limit", type=int, default=0, help="Optional max events per sport (0 = no limit)")
    parser.add_argument("--concurrency", type=int, default=None, help="Parallel in-browser requests for full mode")
    parser.add_argument("--delay-ms", type=int, default=None, help="Per-worker delay in ms between requests")
    parser.add_argument("--no-prematch", action="store_true", help="Exclude prematch events")
    parser.add_argument("--no-live", action="store_true", help="Exclude live events")
    parser.add_argument("--no-descriptions", action="store_true", help="Skip event descriptions fetch")
    parser.add_argument("--interval", type=int, default=0, help="Daemon refresh interval in seconds (0 = single run)")
    parser.add_argument("--max-runs", type=int, default=None, help="Max cycles in daemon mode")
    parser.add_argument("--verify-only", action="store_true", help="Only validate an existing JSON output file")
    args = parser.parse_args()

    if args.list_markets:
        print("\n" + "=" * 72)
        print("  BETIFY AVAILABLE MARKETS EXPORTER")
        print("=" * 72)
        success = run_list_markets(args, config)
        if not success:
            sys.exit(1)
        return

    if args.out is None:
        args.out = config.get("output_file", "all_matches.json")

    if args.verify_only:
        if not os.path.exists(args.out):
            print(f"[ERROR] Target file '{args.out}' does not exist.")
            sys.exit(1)
        with open(args.out, "r", encoding="utf-8") as f:
            data = json.load(f)
        ok, errors = validate_dataset(data)
        if ok:
            totals = summarize_dataset(data)
            print(
                f"[VERIFIED] {args.out} passed validation: "
                f"{totals['sports']} sports, {totals['events']} events, "
                f"{totals['markets']} markets, {totals['outcomes']} active odds."
            )
            sys.exit(0)
        print(f"[FAILED] Validation errors in {args.out}:")
        for err in errors[:30]:
            print(f"  - {err}")
        sys.exit(1)

    if args.interval > 0:
        print(f"\n[DAEMON] Refresh interval: {args.interval}s (max runs: {args.max_runs or 'infinite'})")
        cycle = 1
        try:
            while True:
                run_single_cycle(args, config, cycle)
                if args.max_runs is not None and cycle >= args.max_runs:
                    print(f"\n[DAEMON] Reached max runs ({args.max_runs}). Exiting.")
                    break
                cycle += 1
                print(f"\n[DAEMON] Sleeping {args.interval}s until next cycle... (Ctrl+C to stop)")
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\n[DAEMON] Stopped by user.")
            sys.exit(0)
    else:
        success = run_single_cycle(args, config, 1)
        if not success:
            sys.exit(1)


if __name__ == "__main__":
    main()
