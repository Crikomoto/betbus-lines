"""Stop times of one trip as a compact pattern (pace clock, PACE_CLOCK.md): departure offsets between stops and sparse dwell.

pattern = (deltas, dwells)
  deltas[i] = departure minute of stop i minus departure minute of stop i-1 (deltas[0] = 0): the schedule of a trip is the
              running sum added to its first-stop departure.
  dwells    = ((stop index, minutes), ...) only where arrival is earlier than departure (about 1 % of trips have one).
"""
from collections import Counter, defaultdict


def minutes(text):
    """GTFS 'HH:MM:SS' (hours may pass 24) -> whole minutes after midnight, None when empty or malformed."""
    try:
        h, m, _ = text.split(":")
        return int(h) * 60 + int(m)
    except ValueError:
        return None


def trip_pattern(stop_times):
    """stop_times: [(arrival text, departure text)] in stop order -> (deltas, dwells), or None when a stop has no usable time
    or the times go backwards (the trip then carries no schedule; it is never guessed)."""
    deps, dwells = [], []
    for i, (arr, dep) in enumerate(stop_times):
        d = minutes(dep) if dep else minutes(arr)
        a = minutes(arr) if arr else d
        if d is None or a is None:
            return None
        deps.append(d)
        if i and d > a:
            dwells.append((i, d - a))
    deltas = [0] + [b - a for a, b in zip(deps, deps[1:])]
    if any(v < 0 for v in deltas) or len(deps) < 2:
        return None
    return tuple(deltas), tuple(dwells)


def index_patterns(counts):
    """counts: {pattern: number of trips} -> ([[deltas, [[stop, dwell], ...]], ...] most used first, {pattern: index})."""
    order = sorted(counts, key=lambda p: (-counts[p], p))
    return [[list(p[0]), [list(x) for x in p[1]]] for p in order], {p: i for i, p in enumerate(order)}


def qnv_trips(variants, cal):
    """Departures of every exact variant of every company: {variant key: [[first-stop departure (min after midnight), running weekdays (bit 0 = Mon)], ...]}.
    Trips of variants merged into another entry keep their own key, so a departure is never put on a different variant.
    (Until 0.3.11 only QNV had departures; the other companies, e.g. RBZ 231-240, had none and the trip picker was a dead end for them.)
    A trip with a stop-time pattern (SHAPE_AGENCY; entries (dep, service, pattern)) gets a third number, the index into its
    variant's patterns; those are returned second: {variant key: [[deltas], [[stop, dwell], ...]], ...}."""
    out, pat = {}, {}
    for l in variants:
        deps = [(d[0], d[1], d[2] if len(d) > 2 else None) for d in l["_deps"]]
        patterns, at = index_patterns(Counter(p for _, _, p in deps if p))
        if patterns:
            pat[l["vk"]] = patterns
        per = defaultdict(int)
        for dep, service, p in deps:
            per[(minutes(dep), sum(1 << d for d in cal.get(service, ())), at.get(p))] += 1
        out[l["vk"]] = [[d, mask] + ([pi] if pi is not None else []) for d, mask, pi in sorted(per, key=lambda k: (k[0], k[1], -1 if k[2] is None else k[2]))]
    return out, pat


def date_exceptions(variants, cal, run_dates, dates):
    """Holidays and special days: where the weekday rule (`cal`: service -> weekdays it ever runs on) and the real calendar (`run_dates`:
    service -> {'YYYYMMDD'} it really runs on, calendar.txt minus calendar_dates exception 2 plus exception 1) disagree.
    -> {'YYYYMMDD': {variant key: [[minutes that do NOT run], [minutes that run although the weekday rule would not offer them]]}}.
    Minutes are first-stop departures as in qnv_trips (1440 and up = after midnight of that service day). Only differing days/variants are listed.
    dates: iterable of 'YYYYMMDD' to check (the feed's validity window)."""
    import datetime
    dates = list(dates)  # may be a generator: it is walked once per variant
    out = {}
    for l in variants:
        by_service = defaultdict(set)
        for d in l["_deps"]:
            m = minutes(d[0])
            if m is not None:
                by_service[d[1]].add(m)
        for ymd in dates:
            wd = datetime.datetime.strptime(ymd, "%Y%m%d").weekday()
            offered = set().union(*(ms for s, ms in by_service.items() if wd in cal.get(s, ())))
            actual = set().union(*(ms for s, ms in by_service.items() if ymd in run_dates.get(s, ())))
            off, on = sorted(offered - actual), sorted(actual - offered)
            if off or on:
                out.setdefault(ymd, {})[l["vk"]] = [off, on]
    return out


def majority_weekdays(run_dates, dates):
    """service -> weekdays (0 = Mon) on which it runs on more than half of that weekday's dates in `dates`.
    This is the weekday mask of qnv_trips when holiday exceptions are written: the feed models most services as single dates, so
    'ever ran on a Wednesday' would mark nearly every trip as running every day and `date_exceptions` would list almost every date."""
    import datetime
    dates = list(dates)
    total = defaultdict(int)
    for ymd in dates:
        total[datetime.datetime.strptime(ymd, "%Y%m%d").weekday()] += 1
    out = {}
    for service, days in run_dates.items():
        hit = defaultdict(int)
        for ymd in days:
            hit[datetime.datetime.strptime(ymd, "%Y%m%d").weekday()] += 1
        out[service] = {wd for wd, n in hit.items() if 2 * n > total[wd]}
    return out


def group_exceptions(by_date):
    """date_exceptions output -> {variant key: [[[dates], [minutes off], [minutes on]], ...]}: days with the same change of one variant (all
    school days, all holidays) share one entry, which keeps the file about a third of the per-date size."""
    groups = defaultdict(lambda: defaultdict(list))
    for ymd in sorted(by_date):
        for vk, (off, on) in by_date[ymd].items():
            groups[vk][(tuple(off), tuple(on))].append(ymd)
    return {vk: [[days, list(off), list(on)] for (off, on), days in g.items()] for vk, g in groups.items()}
