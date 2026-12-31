# Betify Scraper

Extracts live and prematch odds from `https://betify10.sh/fr/sport` into `all_matches.json`.

## Requirements

- Windows with Python 3.10+
- Google Chrome installed
- Dependencies:

```bash
pip install -r requirements.txt
```

## How to Run

- Double-click `run_betify.bat` to open Chrome, fetch all sports (prematch, live, and outrights), validate the output, and save `all_matches.json`.
- Double-click `run_betify_full.bat` to also pull extra per-match markets (handicaps, corners, cards, player props). It uses slower pacing to avoid rate limits.
- Double-click `list_markets.bat` to export available market IDs and names for all sports into `available_markets.json` (samples 2 matches per sport on `v4` to stay under rate limits).

## Choosing Sports

Edit `SPORTS_ENABLED` at the top of `main.py` (`True` to scrape, `False` to skip). Set `USE_SPORT_FILTER = False` to scrape every sport automatically.

## Choosing Markets

Edit `markets.json` and set `"enabled": true`:

- Use `by_sport` to filter one sport without affecting the others, e.g. `"by_sport": { "Football": { "include_ids": ["1", "29"] } }`.
- Or use the global lists (`include_ids`, `include_names`, `include_keywords`, `exclude_ids`, `exclude_names`, `exclude_keywords`). With `"keep_unmatched_sports": true` (default), sports that don't have a globally selected market (e.g. Tennis when filtering `1x2`) keep their markets instead of disappearing.
- Set `"fetch_player_descriptions": false` to skip player-name requests when you don't need player markets.
- Common market IDs per sport are listed in `examples_by_sport`.

Note: Betby's `v4` endpoint always returns all markets for a match in one request, so `markets.json` shrinks the JSON and can skip description calls, but does not reduce the number of `v4` requests.

## Useful Commands

```bash
python main.py --out all_matches.json --mode fast
python main.py --out all_matches.json --mode full --sports "Football" --limit 20
python main.py --list-markets --all-sports --limit 2 --out available_markets.json
python main.py --out all_matches_en.json --mode fast --lang en
python main.py --verify-only --out all_matches.json
```

## Files

- `run_betify.bat` - default launcher (all sports snapshot)
- `run_betify_full.bat` - extra per-match markets launcher
- `list_markets.bat` - exports available market IDs and names to `available_markets.json`
- `main.py` - main script and CLI options
- `betify_cdp.py` - Chrome CDP connection and rate-limit protection
- `betify_parser.py` - sports, names, and odds parser
- `validation.py` - checks odds, names, duplicates, and JSON format
- `config.json` - URL, language, port, and pacing settings
- `markets.json` - optional market filter config (keep/exclude markets, skip player descriptions)
- `all_matches.json` - generated output file

## Note

Betify runs on Betby. Bulk snapshot mode (`run_betify.bat`) pulls all sports cleanly in one pass. Per-match extra markets (`run_betify_full.bat`) are rate-limited by the server, so target specific sports or small limits when using it.
