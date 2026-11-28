"""Official bus lines from the VRN timetable (GTFS "VRN und RNN GTFS-Sollfahrplandaten aktuell",
opendata.vrn.de, licence dl-de/by-2-0, updated every two weeks).

For each bus line running in our map regions: every variant (direction + stop sequence), its company,
its stops with coordinates, the days it runs (from calendar.txt) and whether it is a school service.

Usage: python3 -I tools/vrn_gtfs_lines.py <unzipped gtfs dir> mobile/assets/maps/index.json mobile/assets/maps/vrn-lines.json [ignored: YYYYMMDD] [qnv-trips.json]
(also writes qnv-trips-v2.json next to it: new masks + holiday exceptions `ex`)
Download: https://geoportal.vrn.de/services/sharing/rest/content/items/4ec4b1d131eb46a6bb8e216ce9b90eff/data
"""
import csv
import hashlib
import json
import math
import re
import importlib.util
import os
import sys
from collections import Counter, defaultdict

# Loaded by path: `python3 -I` does not put the script folder on sys.path.
_spec = importlib.util.spec_from_file_location("trip_pattern", os.path.join(os.path.dirname(os.path.abspath(__file__)), "trip_pattern.py"))
_tp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_tp)
trip_pattern, qnv_trips, date_exceptions, majority_weekdays, group_exceptions = _tp.trip_pattern, _tp.qnv_trips, _tp.date_exceptions, _tp.majority_weekdays, _tp.group_exceptions

BUS = {"3", "700", "701", "702", "704", "705", "711", "712", "715"}
# A variant belongs to a region when at least this share of its stops lies in the region's box.
IN_REGION_SHARE = 0.5
# Only scheduled line buses: no on-call taxis / demand services, no placeholder or rail-replacement entries.
NOT_LINE_BUS = re.compile(r"ruf ?taxi|anruf|\bAST\b|rufbus|on.?demand|erfassungslinie|ersatzverkehr|\bSEV\b|sonderfahrt|charter|reise", re.I)
SCHOOL = re.compile(r"sch[üu]l|schule|schulbus|\bS-Bus\b", re.I)
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SHORT = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
# Only this company gets the real path (GTFS shapes.txt); every other company keeps the stop list only.
SHAPE_AGENCY = "Queichtal Nahverkehrsgesellschaft"
# Douglas-Peucker tolerance for the stored shape (m).
SIMPLIFY_M = 3.0
# A stop belongs to the shape where it is at most this far from it (m).
STOP_TO_SHAPE_M = 60.0
EARTH_M_PER_DEG = 111320.0


def project(lat0, pts):
    """(lat, lon) pairs -> local metres (x east, y north) around latitude lat0."""
    k = math.cos(math.radians(lat0))
    return [(lon * EARTH_M_PER_DEG * k, lat * EARTH_M_PER_DEG) for lat, lon in pts]


def simplify(xy, tol):
    """Douglas-Peucker on metre points; returns the indices kept (iterative, long shapes are fine)."""
    n = len(xy)
    if n < 3:
        return list(range(n))
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        far, at = -1.0, -1
        for i in range(a + 1, b):
            d = seg_dist(xy[i], xy[a], xy[b])[0]
            if d > far:
                far, at = d, i
        if far > tol:
            keep[at] = True
            stack += [(a, at), (at, b)]
    return [i for i in range(n) if keep[i]]


def seg_dist(p, a, b):
    """(distance, fraction along a-b) of point p to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    f = 0.0 if l2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    return math.hypot(p[0] - a[0] - dx * f, p[1] - a[1] - dy * f), f


def encode_polyline(pts):
    """Google polyline, precision 5. pts: (lat, lon) pairs."""
    out, plat, plon = [], 0, 0
    for lat, lon in pts:
        for v, prev in ((round(lat * 1e5), plat), (round(lon * 1e5), plon)):
            d = v - prev
            d = ~(d << 1) if d < 0 else d << 1
            while d >= 0x20:
                out.append(chr((0x20 | (d & 0x1F)) + 63))
                d >>= 5
            out.append(chr(d + 63))
        plat, plon = round(lat * 1e5), round(lon * 1e5)
    return "".join(out)


def stop_distances(xy, stops_xy):
    """Metres along the shape of each stop, never decreasing.
    Stops the shape passes (within STOP_TO_SHAPE_M) are placed by a Viterbi over their local nearest points (least total
    distance), so a stop never jumps back and a loop's second visit is not taken for the first. A stop the shape does
    not pass never takes part in that choice (its far-away closest point used to pull the stops after it forward):
      - before the first passed stop: at the shape's start (0),
      - between two passed stops: at its closest approach between them,
      - after the last passed stop: at the shape's end."""
    cum = [0.0]
    for i in range(1, len(xy)):
        cum.append(cum[-1] + math.hypot(xy[i][0] - xy[i - 1][0], xy[i][1] - xy[i - 1][1]))
    total = cum[-1]
    cands = [stop_candidates(xy, cum, s) for s in stops_xy]
    on = [i for i, c in enumerate(cands) if c]
    placed = [None] * len(stops_xy)
    if on:
        cost = [[c[1] for c in cands[on[0]]]]
        back = []
        for a, b in zip(on, on[1:]):
            row, brow = [], []
            for s, d in cands[b]:
                ok = [(cost[-1][j], j) for j, (ps, _) in enumerate(cands[a]) if ps <= s + 0.5]
                best = min(ok) if ok else min((cost[-1][j], j) for j in range(len(cands[a])))
                row.append(best[0] + d + (0 if ok else 1e6))
                brow.append(best[1])
            cost.append(row)
            back.append(brow)
        j = min(range(len(cost[-1])), key=lambda i: cost[-1][i])
        for k in range(len(on) - 1, -1, -1):
            placed[on[k]] = cands[on[k]][j][0]
            if k:
                j = back[k - 1][j]
        for k in range(1, len(on)):
            placed[on[k]] = max(placed[on[k]], placed[on[k - 1]])
    for i, stop in enumerate(stops_xy):
        if placed[i] is not None:
            continue
        before = max((placed[j] for j in range(i) if placed[j] is not None), default=None)
        after = next((placed[j] for j in range(i + 1, len(stops_xy)) if placed[j] is not None), None)
        if before is None and after is not None:
            placed[i] = 0.0
        elif after is None:
            placed[i] = total
        else:
            placed[i] = closest_between(xy, cum, stop, before, after)
    for i in range(1, len(placed)):
        placed[i] = max(placed[i], placed[i - 1])
    return [round(v) for v in placed]


def closest_between(xy, cum, stop, lo, hi):
    """Distance along the shape of the point closest to `stop` within [lo, hi] (a stop the shape does not pass)."""
    best = None
    for i in range(len(xy) - 1):
        if cum[i + 1] < lo or cum[i] > hi:
            continue
        d, f = seg_dist(stop, xy[i], xy[i + 1])
        s = min(max(cum[i] + f * (cum[i + 1] - cum[i]), lo), hi)
        if best is None or d < best[1]:
            best = (s, d)
    return best[0] if best else lo


def stop_candidates(xy, cum, stop):
    """(s, distance) of the closest point of every run of shape segments within STOP_TO_SHAPE_M; none when the shape does not pass the stop."""
    runs, cur = [], None
    for i in range(len(xy) - 1):
        d, f = seg_dist(stop, xy[i], xy[i + 1])
        s = cum[i] + f * (cum[i + 1] - cum[i])
        if d <= STOP_TO_SHAPE_M:
            cur = (s, d) if cur is None or d < cur[1] else cur
        elif cur is not None:
            runs.append(cur)
            cur = None
    if cur is not None:
        runs.append(cur)
    return runs


def shape_fields(pts, stops):
    """sh / ss / sk for one variant. pts: raw shape (lat, lon); stops: [(lat, lon)]."""
    lat0 = stops[0][0]
    xy = project(lat0, pts)
    kept = simplify(xy, SIMPLIFY_M)
    small = [pts[i] for i in kept]
    sh = encode_polyline(small)
    ss = stop_distances([xy[i] for i in kept], project(lat0, stops))
    return {"sh": sh, "ss": ss, "sk": hashlib.sha1(sh.encode()).hexdigest()[:8]}


def read_shapes(path, wanted):
    """Points (lat, lon) in sequence order of the wanted shape ids; shapes.txt is big, so it is streamed."""
    got = defaultdict(list)
    with open(path, encoding="utf-8-sig", newline="") as f:
        r = csv.reader(f)
        head = next(r)
        i_id, i_la, i_lo, i_sq = (head.index(c) for c in ("shape_id", "shape_pt_lat", "shape_pt_lon", "shape_pt_sequence"))
        for row in r:
            if row[i_id] in wanted:
                got[row[i_id]].append((int(row[i_sq]), float(row[i_la]), float(row[i_lo])))
    return {k: [(la, lo) for _, la, lo in sorted(v)] for k, v in got.items()}


def rows(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


def days_text(weekdays):
    """weekdays: set of 0..6 (Mon..Sun) on which the service really runs in the feed period."""
    on = [SHORT[i] for i in sorted(weekdays)]
    if on == SHORT[:5]:
        return "Mo-Fr"
    if on == SHORT[:6]:
        return "Mo-Sa"
    if on == SHORT:
        return "daily"
    return ",".join(on) if on else "special days"


def service_weekdays(gtfs, today):
    """Weekdays per service on which it runs on or after `today` (YYYYMMDD): calendar.txt ranges and the added dates
    of calendar_dates.txt. main() passes feed_anchor(feed), so the result depends on the feed only, never on
    the date the tool runs (a variant that runs on any day of the feed's validity is kept; 0.3.11 lost four line-256
    variants by passing the run date)."""
    import datetime
    day = datetime.timedelta(days=1)
    out = defaultdict(set)
    for c in rows(f"{gtfs}/calendar.txt"):
        d = max(datetime.datetime.strptime(c["start_date"], "%Y%m%d"), datetime.datetime.strptime(today, "%Y%m%d"))
        end = datetime.datetime.strptime(c["end_date"], "%Y%m%d")
        while d <= end:
            if c.get(DAYS[d.weekday()]) == "1":
                out[c["service_id"]].add(d.weekday())
            d += day
    for r in rows(f"{gtfs}/calendar_dates.txt"):
        if r["exception_type"] == "1" and r["date"] >= today:
            out[r["service_id"]].add(datetime.datetime.strptime(r["date"], "%Y%m%d").weekday())
    return out


def service_run_dates(gtfs, first, last):
    """The days (YYYYMMDD, first..last) each service really runs on: calendar.txt ranges and weekdays, minus calendar_dates.txt
    exception 2 (holidays: not running), plus exception 1 (added days). service_weekdays only knows the weekdays; this keeps the exceptions."""
    import datetime
    day = datetime.timedelta(days=1)
    out = defaultdict(set)
    lo, hi = datetime.datetime.strptime(first, "%Y%m%d"), datetime.datetime.strptime(last, "%Y%m%d")
    for c in rows(f"{gtfs}/calendar.txt"):
        d = max(datetime.datetime.strptime(c["start_date"], "%Y%m%d"), lo)
        end = min(datetime.datetime.strptime(c["end_date"], "%Y%m%d"), hi)
        while d <= end:
            if c.get(DAYS[d.weekday()]) == "1":
                out[c["service_id"]].add(d.strftime("%Y%m%d"))
            d += day
    for r in rows(f"{gtfs}/calendar_dates.txt"):
        if not first <= r["date"] <= last:
            continue
        if r["exception_type"] == "1":
            out[r["service_id"]].add(r["date"])
        elif r["exception_type"] == "2":
            out[r["service_id"]].discard(r["date"])
    return out


def window_dates(first, last):
    import datetime
    d, hi = datetime.datetime.strptime(first, "%Y%m%d"), datetime.datetime.strptime(last, "%Y%m%d")
    while d <= hi:
        yield d.strftime("%Y%m%d")
        d += datetime.timedelta(days=1)


def trips_v2_path(trips_path):
    """qnv-trips.json -> qnv-trips-v2.json next to it (the new-format file; the old name keeps the old format for older builds)."""
    base, ext = os.path.splitext(trips_path)
    return f"{base}-v2{ext}"


def variant_key(route_id, direction, stop_ids):
    """Short stable key of one exact variant (route, direction, stop sequence)."""
    return hashlib.sha1(f"{route_id}|{direction}|{','.join(stop_ids)}".encode()).hexdigest()[:8]


def clock_minutes(text):
    """GTFS time 'HH:MM:SS' (hours may pass 24) to minutes after midnight."""
    h, m, _ = text.split(":")
    return int(h) * 60 + int(m)


def add_shapes(gtfs, lines):
    """Real path (sh/ss/sk) for the SHAPE_AGENCY variants; drops the helper field from every line."""
    todo = [l for l in lines if l["agency"] == SHAPE_AGENCY and l["_shape"]]
    shapes = read_shapes(f"{gtfs}/shapes.txt", {l["_shape"] for l in todo})
    for l in todo:
        pts = shapes.get(l["_shape"])
        if pts and len(pts) >= 2:
            l.update(shape_fields(pts, [(la, lo) for la, lo, _ in l["stops"]]))
    for l in lines:
        l.pop("_shape", None)
        l.pop("_deps", None)


def feed_anchor(feed):
    """The day services must still run on to count: the feed's publication day (its version, YYYYMMDD), never the
    run date. Services that ended before it (the feed keeps the last days of the old timetable) are dead; from the
    anchor on every variant that runs on any day of the feed's validity is kept."""
    v = feed["feed_version"]
    return v if re.fullmatch(r"\d{8}", v) and v >= feed["feed_start_date"] else feed["feed_start_date"]


def variant_id(l):
    """What identifies a variant across runs: the merge key below without the area (the generated `id` is a running
    number; the area follows index.json and may move when the region boxes change)."""
    return (l["agency"], l["number"], l["stops"][0][2], l["stops"][-1][2], l["school"])


def check_not_lost(out_path, lines, feed_version):
    """Same feed version as the file already on disk: no variant of it may disappear (a different run date or a
    changed filter must not drop lines). A new feed version may legitimately change the set."""
    import os
    if not os.path.exists(out_path):
        return
    old = json.load(open(out_path))
    if old.get("feedVersion") != feed_version:
        return
    lost = {variant_id(l) for l in old["lines"]} - {variant_id(l) for l in lines}
    if lost:
        sys.exit(f"{len(lost)} variants of feed {feed_version} would disappear versus {out_path}, e.g. {sorted(lost)[:3]}; "
                 "delete the old file only if that is intended")


def main(gtfs, index_path, out_path, today=None, trips_path=None):
    import datetime
    # `today` (4th CLI argument) is accepted for old command lines but ignored: which variants exist must not depend on the run date.
    areas = json.load(open(index_path))
    boxes = [(a["file"], a["bbox"]) for a in areas]
    agencies = {r["agency_id"]: r["agency_name"] for r in rows(f"{gtfs}/agency.txt")}
    routes = {r["route_id"]: r for r in rows(f"{gtfs}/routes.txt") if r["route_type"] in BUS}
    feed = next(rows(f"{gtfs}/feed_info.txt"))
    cal = service_weekdays(gtfs, feed_anchor(feed))
    stops = {r["stop_id"]: (float(r["stop_lat"]), float(r["stop_lon"]), r["stop_name"]) for r in rows(f"{gtfs}/stops.txt")}
    trips = {}
    for t in rows(f"{gtfs}/trips.txt"):
        # Trips of services that no longer run (all dates before today) are dropped.
        if t["route_id"] in routes and cal.get(t["service_id"]):
            trips[t["trip_id"]] = t
    # Stop sequence of every bus trip (stop_times is big: stream it).
    seq = defaultdict(list)
    first_dep = {}
    times = defaultdict(list)  # stop times of SHAPE_AGENCY trips only, for the pace clock
    timed = {i for i, t in trips.items() if agencies.get(routes[t["route_id"]]["agency_id"]) == SHAPE_AGENCY}
    for st in rows(f"{gtfs}/stop_times.txt"):
        if st["trip_id"] in trips:
            n = int(st["stop_sequence"])
            seq[st["trip_id"]].append((n, st["stop_id"]))
            if st["trip_id"] in timed:
                times[st["trip_id"]].append((n, st["arrival_time"], st["departure_time"]))
            if st["trip_id"] not in first_dep or n < first_dep[st["trip_id"]][0]:
                first_dep[st["trip_id"]] = (n, st["departure_time"] or st["arrival_time"])
    variants = {}
    for trip_id, items in seq.items():
        t = trips[trip_id]
        ids = tuple(s for _, s in sorted(items))
        key = (t["route_id"], t["direction_id"], ids)
        v = variants.setdefault(key, {"trips": 0, "services": Counter(), "headsigns": Counter(), "shapes": Counter(), "deps": []})
        v["trips"] += 1
        stop_times = [(a, d) for _, a, d in sorted(times[trip_id])]
        v["deps"].append((first_dep[trip_id][1], t["service_id"], trip_pattern(stop_times) if stop_times else None))
        if t.get("shape_id"):
            v["shapes"][t["shape_id"]] += 1
        v["services"][t["service_id"]] += 1
        v["headsigns"][t["trip_headsign"]] += 1
    lines = []
    for (route_id, direction, ids), v in variants.items():
        pts = [stops[s] for s in ids if s in stops]
        if len(pts) < 2:
            continue
        best = None
        for file, (s, w, n, e) in boxes:
            share = sum(1 for la, lo, _ in pts if s <= la <= n and w <= lo <= e) / len(pts)
            if share >= IN_REGION_SHARE and (best is None or share > best[1]):
                best = (file, share)
        if not best:
            continue
        r = routes[route_id]
        if NOT_LINE_BUS.search(" ".join([agencies.get(r["agency_id"], ""), r["route_short_name"], r["route_long_name"]])):
            continue
        service = v["services"].most_common(1)[0][0]
        headsign = v["headsigns"].most_common(1)[0][0] or pts[-1][2]
        text = " ".join([r["route_short_name"], r["route_long_name"], headsign, service])
        lines.append({
            "id": f"{route_id}|{direction}|{len(lines)}",
            "number": r["route_short_name"],
            "agency": agencies.get(r["agency_id"], ""),
            "name": f"{pts[0][2]} => {headsign}",
            "area": best[0],
            "days": days_text(set().union(*(cal.get(sv, set()) for sv in v["services"]))),
            "school": bool(SCHOOL.search(text)),
            "trips": v["trips"],
            "stops": [[round(la, 6), round(lo, 6), name] for la, lo, name in pts],
            "_shape": v["shapes"].most_common(1)[0][0] if v["shapes"] else None,
            "vk": variant_key(route_id, direction, ids),
            "_deps": v["deps"],
        })
    lines_all = list(lines)
    # Variants with the same number, start, end and school flag are one entry (the most frequent one).
    merged = {}
    for l in lines:
        k = (l["agency"], l["number"], l["stops"][0][2], l["stops"][-1][2], l["school"], l["area"], len(l["stops"]) if l["agency"] == SHAPE_AGENCY else 0)
        if k not in merged or l["trips"] > merged[k]["trips"]:
            merged[k] = l
    lines = list(merged.values())
    # qnv-trips.json keeps the OLD format (a weekday mask = any weekday the service ever runs on, no `ex`): builds up to 0.5.14 read only this file.
    trips_out, pat_out = qnv_trips(lines_all, cal)
    # qnv-trips-v2.json (new apps read it first): the weekday mask of a departure is the weekday a service runs on in most weeks, and the days where
    # the real calendar differs (holidays, single added days) are written to `ex`; the app applies them (core/tripTimes.ts departuresToday).
    first, last = feed_anchor(feed), feed["feed_end_date"]
    window = list(window_dates(first, last))
    run_dates = service_run_dates(gtfs, first, last)
    mask_cal = majority_weekdays(run_dates, window)
    trips_v2, pat_v2 = qnv_trips(lines_all, mask_cal)
    ex_out = group_exceptions(date_exceptions(lines_all, mask_cal, run_dates, window))
    add_shapes(gtfs, lines)
    lines.sort(key=lambda l: (l["agency"], l["number"], l["name"]))
    out = {
        "source": "VRN und RNN GTFS-Sollfahrplandaten aktuell (opendata.vrn.de)",
        "licence": "Datenlizenz Deutschland – Namensnennung – Version 2.0 (dl-de/by-2-0), © Verkehrsverbund Rhein-Neckar GmbH",
        "feedVersion": feed["feed_version"], "validFrom": feed["feed_start_date"], "validTo": feed["feed_end_date"],
        "lines": lines,
    }
    check_not_lost(out_path, lines, feed["feed_version"])
    json.dump(out, open(out_path, "w"), ensure_ascii=False, separators=(",", ":"))
    if trips_path:
        json.dump({"feedVersion": feed["feed_version"], "trips": trips_out, "pat": pat_out}, open(trips_path, "w"), separators=(",", ":"))
        json.dump({"feedVersion": feed["feed_version"], "trips": trips_v2, "pat": pat_v2, "ex": ex_out}, open(trips_v2_path(trips_path), "w"), separators=(",", ":"))
    by = Counter(l["agency"] for l in lines)
    print(f"{len(lines)} line variants, {len({(l['agency'], l['number']) for l in lines})} lines, {sum(l['school'] for l in lines)} school variants")
    for a, n in by.most_common():
        print(f"  {n:4d}  {a}")


if __name__ == "__main__":
    main(*sys.argv[1:6])
