import concurrent.futures
import datetime
import json
import os
import urllib.request

LEAGUES = [
    ("eng.1", "لیگ برتر انگلیس"),
    ("esp.1", "لالیگا اسپانیا"),
    ("ita.1", "سری آ ایتالیا"),
    ("ger.1", "بوندس‌لیگا آلمان"),
    ("fra.1", "لیگ ۱ فرانسه"),
    ("uefa.champions", "لیگ قهرمانان اروپا"),
]
DAYS_BACK = 95
WINDOW = 10
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def get_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=18) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def fetch_day_events(args):
    code, lg_name, day_str = args
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/scoreboard?dates={day_str}"
    out = []
    try:
        data = get_json(url)
        for ev in data.get("events") or []:
            comp = (ev.get("competitions") or [{}])[0]
            st = (comp.get("status") or {}).get("type") or {}
            if not st.get("completed"):
                continue
            eid = str(ev.get("id") or "")
            if not eid:
                continue
            date_raw = ev.get("date") or ""
            comps = comp.get("competitors") or []
            home = next((c for c in comps if c.get("homeAway") == "home"), {})
            away = next((c for c in comps if c.get("homeAway") == "away"), {})
            h_name = (home.get("team") or {}).get("shortDisplayName") or (home.get("team") or {}).get("displayName") or ""
            a_name = (away.get("team") or {}).get("shortDisplayName") or (away.get("team") or {}).get("displayName") or ""
            score = f"{home.get('score', '-')}-{away.get('score', '-')}"
            out.append((eid, code, lg_name, date_raw, h_name, a_name, score))
    except Exception:
        pass
    return out


def parse_summary_payload(summary, meta):
    eid, code, lg_name, date_raw, h_name, a_name, score = meta
    try:
        dt = datetime.datetime.fromisoformat(date_raw.replace("Z", "+00:00"))
    except Exception:
        return []
    date_iso = dt.strftime("%Y-%m-%d")
    ts = dt.timestamp()

    ev_cards = {}
    for ke in summary.get("keyEvents") or []:
        t_txt = ((ke.get("type") or {}).get("text") or "").lower()
        is_yc = "yellow" in t_txt and "red" not in t_txt
        is_rc = "red" in t_txt
        if not (is_yc or is_rc):
            continue
        clk = ((ke.get("clock") or {}).get("displayValue") or "").strip()
        tm = ((ke.get("team") or {}).get("shortDisplayName") or (ke.get("team") or {}).get("displayName") or "").strip()
        for part in ke.get("participants") or []:
            ath = part.get("athlete") or {}
            aid = str(ath.get("id") or "").strip()
            aname = (ath.get("displayName") or ath.get("shortName") or "").strip()
            if not aid and not aname:
                continue
            key = aid or aname.lower()
            rec = ev_cards.setdefault(key, {"name": aname, "team": tm, "yc": 0, "rc": 0, "min": []})
            if is_yc:
                rec["yc"] += 1
            if is_rc:
                rec["rc"] += 1
            if clk:
                rec["min"].append(clk)

    rows = []
    seen_keys = set()
    for grp in summary.get("rosters") or []:
        team_obj = grp.get("team") or {}
        t_name = (team_obj.get("shortDisplayName") or team_obj.get("displayName") or "").strip()
        opp = a_name if t_name == h_name else h_name
        for p in grp.get("roster") or []:
            played = bool(p.get("starter") or p.get("subbedIn"))
            stats = {s.get("name"): s.get("value") for s in (p.get("stats") or []) if s.get("name")}
            ath = p.get("athlete") or {}
            aid = str(ath.get("id") or "").strip()
            aname = (ath.get("displayName") or ath.get("shortName") or "").strip()
            if not aname:
                continue
            key = aid or aname.lower()
            kc = ev_cards.get(key) or ev_cards.get(aname.lower())
            yc_stat = int(float(stats.get("yellowCards") or 0))
            rc_stat = int(float(stats.get("redCards") or 0))
            yc = max(yc_stat, kc["yc"] if kc else 0)
            rc = max(rc_stat, kc["rc"] if kc else 0)
            if not played and yc == 0 and rc == 0:
                continue
            fouls_raw = stats.get("foulsCommitted")
            fouls = int(float(fouls_raw)) if fouls_raw is not None else None
            pos = ((p.get("position") or {}).get("abbreviation") or "").upper()
            seen_keys.add(key)
            rows.append({
                "pid": key, "name": aname, "team": t_name or (kc["team"] if kc else ""),
                "pos": pos or "MF", "eid": eid, "ts": ts, "date": date_iso,
                "leagueCode": code, "leagueName": lg_name, "opponent": opp or "-",
                "score": score, "yc": yc, "rc": rc, "fouls": fouls,
                "minute": ",".join(kc["min"]) if kc and kc["min"] else ""
            })

    for key, kc in ev_cards.items():
        if key in seen_keys or not kc["name"]:
            continue
        opp = a_name if kc["team"] == h_name else h_name
        rows.append({
            "pid": key, "name": kc["name"], "team": kc["team"], "pos": "MF",
            "eid": eid, "ts": ts, "date": date_iso, "leagueCode": code,
            "leagueName": lg_name, "opponent": opp or "-", "score": score,
            "yc": kc["yc"], "rc": kc["rc"], "fouls": None, "minute": ",".join(kc["min"])
        })
    return rows


def fetch_event_summary(meta):
    eid, code = meta[0], meta[1]
    url = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/summary?event={eid}"
    try:
        return parse_summary_payload(get_json(url), meta)
    except Exception:
        return []


def build_dataset():
    today = datetime.datetime.utcnow().date()
    tasks = []
    for code, lg_name in LEAGUES:
        for d in range(DAYS_BACK):
            day_str = (today - datetime.timedelta(days=d)).strftime("%Y%m%d")
            tasks.append((code, lg_name, day_str))

    events_map = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for ev_list in ex.map(fetch_day_events, tasks):
            for meta in ev_list:
                events_map[meta[0]] = meta

    player_matches = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for rows in ex.map(fetch_event_summary, list(events_map.values())):
            for r in rows:
                pm = player_matches.setdefault(r["pid"], {})
                pm[r["eid"]] = r

    players = []
    lg_counts = {}
    for pid, emap in player_matches.items():
        arr = sorted(emap.values(), key=lambda x: x["ts"], reverse=True)[:WINDOW]
        if not arr:
            continue
        yc10 = sum(m["yc"] for m in arr)
        rc10 = sum(m["rc"] for m in arr)
        if yc10 == 0 and rc10 == 0:
            continue
        n = len(arr)
        carded_games = sum(1 for m in arr if m["yc"] > 0)
        fouls_vals = [m["fouls"] for m in arr if m["fouls"] is not None]
        latest = arr[0]
        lg_code = latest["leagueCode"]
        lg_counts[lg_code] = lg_counts.get(lg_code, 0) + 1
        players.append({
            "id": pid,
            "name": latest["name"],
            "team": latest["team"],
            "pos": latest["pos"],
            "leagueCode": lg_code,
            "leagueName": latest["leagueName"],
            "matchesCount": n,
            "yellow10": yc10,
            "red10": rc10,
            "avgYellow": round(yc10 / n, 2),
            "cardRatePct": round((carded_games / n) * 100),
            "fouls10": sum(fouls_vals) if fouls_vals else None,
            "latestDate": arr[0]["date"],
            "oldestDate": arr[-1]["date"],
            "last10": [{
                "date": m["date"], "leagueCode": m["leagueCode"], "opponent": m["opponent"],
                "score": m["score"], "yc": m["yc"], "rc": m["rc"], "minute": m["minute"]
            } for m in arr],
        })

    players.sort(key=lambda x: (-x["yellow10"], -x["cardRatePct"], -x["avgYellow"]))
    leagues_out = [
        {"code": c, "name": n, "playerCount": lg_counts[c]}
        for c, n in LEAGUES if lg_counts.get(c, 0) > 0
    ]
    return {
        "updatedAt": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "ESPN Public Soccer API",
        "windowSize": WINDOW,
        "playerCount": len(players),
        "leagueCount": len(leagues_out),
        "leagues": leagues_out,
        "players": players[:400],
    }


def main():
    os.makedirs("data", exist_ok=True)
    data = build_dataset()
    with open("data/players_last10.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"Saved {data['playerCount']} players across {data['leagueCount']} leagues.")


if __name__ == "__main__":
    main()
