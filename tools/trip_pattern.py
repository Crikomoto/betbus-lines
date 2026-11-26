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
