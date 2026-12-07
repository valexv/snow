#!/usr/bin/env python3
"""Summarizes a Snow judder log (SNOW_JUDDER_LOG) into where cursor judder comes from."""
import csv
import statistics as st
import sys
from bisect import bisect_left, bisect_right


def stats(name, xs, unit="ms"):
    if len(xs) < 2:
        print(f"  {name}: too few samples ({len(xs)})")
        return
    xs = sorted(xs)
    q = lambda p: xs[min(len(xs) - 1, int(p * len(xs)))]
    print(
        f"  {name}: n={len(xs)} mean={st.mean(xs):.2f}{unit} sd={st.pstdev(xs):.2f} "
        f"p1={q(0.01):.2f} p50={q(0.5):.2f} p99={q(0.99):.2f} max={xs[-1]:.2f}"
    )


def raw_report(raws, moves):
    """The pointing device's reports (raw input) between the pointer moves the
    OS gave the window, and whether more reports make longer steps. Raw input
    is logged when handled, not when reported, so the rate is taken over the
    whole log rather than from the gaps."""
    if len(raws) < 2 or len(moves) < 3:
        return
    raw_t = [t for t, *_ in raws]
    # Time the device was moving: gaps between reports under 100 ms
    moving = sum(min(b - a, 100.0) for a, b in zip(raw_t, raw_t[1:]) if b - a < 100)
    print(f"\nPointing device (raw input): {len(raws)} reports")
    if moving > 0:
        print(f"  rate while moving: about {1000 * len(raws) / moving:.0f} Hz")
    # Reports and step length (to the mean of the neighbouring steps) per move
    per = []
    for i in range(1, len(moves)):
        t0, x0, y0, _ = moves[i - 1]
        t1, x1, y1, _ = moves[i]
        if t1 - t0 > 50:
            per.append(None)
            continue
        n = bisect_right(raw_t, t1) - bisect_right(raw_t, t0)
        per.append((n, ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5))
    by_n = {}
    for prev, cur, nxt in zip(per, per[1:], per[2:]):
        if not (prev and cur and nxt) or prev[1] < 6 or nxt[1] < 6:
            continue
        by_n.setdefault(cur[0], []).append(cur[1] / ((prev[1] + nxt[1]) / 2))
    print("  reports per pointer move, and its step to the neighbouring steps:")
    for n in sorted(by_n):
        rs = by_n[n]
        print(f"    {n:3d}: {len(rs):6d} moves, step x{st.median(rs):.2f} (median)")


def groups(ts, gap=300.0):
    """Times grouped into bursts, a new one after `gap` ms without any"""
    out = []
    for t in sorted(ts):
        if out and t - out[-1][-1] <= gap:
            out[-1].append(t)
        else:
            out.append([t])
    return out


def pacing_report(ev):
    """How evenly the machine's frames reached the screen, and why not"""
    get = lambda k: ev.get(k, [])
    renders, skips, drops = get("grender"), get("gskip"), get("hdrop")
    hframes, vbls = get("hframe"), get("vbl")
    print("\nFrame pacing:")
    guest = sorted([t for t, *_ in renders] + [t for t, *_ in skips])
    if len(guest) > 1:
        print(f"  machine frames: {1000 * (len(guest) - 1) / (guest[-1] - guest[0]):.3f} Hz")
    draws = [t for t, *_ in hframes]
    if len(draws) > 1:
        print(f"  host redraws: {1000 * (len(draws) - 1) / (draws[-1] - draws[0]):.3f} Hz")
    if vbls:
        names = {1: "display link", 2: "compositor (DWM)", 3: "estimate from redraws"}
        srcs = sorted({c for *_, c in vbls})
        print("  refresh times from: " + ", ".join(names.get(c, str(c)) for c in srcs))
        stats("frame picked up after refresh", [a / 1000.0 for _, a, _, _ in vbls])
    else:
        print("  refresh times from: none (frames drawn as they come)")
    ests = get("est")
    if ests:
        _, n, err, per = ests[-1]
        print(
            f"  estimate from redraws declined {len(ests)} times; last: {n} redraws on the grid, "
            f"mean error {err / 1000:.2f}ms, period {per / 1000:.3f}ms"
        )
    pends = get("pend")
    if pends:
        stats("redraw ended after refresh (Windows)", [a / 1000.0 for _, a, _, _ in pends])
    print(f"  frames never rendered (emulator, no room): {len(skips)}")
    print(f"  frames dropped by the frontend (a newer one was due): {len(drops)}")
    no_new = [t for t, s, *_ in hframes if s < 0]
    print(f"  redraws without a new frame: {len(no_new)}")
    bursts = groups([t for t, *_ in skips] + [t for t, *_ in drops] + no_new)
    if bursts:
        sizes = sorted(len(b) for b in bursts)
        print(
            f"  slips: {len(bursts)} groups, events per group: median {sizes[len(sizes) // 2]}, "
            f"max {sizes[-1]}; groups of 1-2: {sum(1 for n in sizes if n <= 2)}"
        )
        starts = [b[0] / 1000 for b in bursts]
        if len(starts) > 1:
            gaps = sorted(b - a for a, b in zip(starts, starts[1:]))
            print(f"  time between groups: median {gaps[len(gaps) // 2]:.1f}s")


def latency_report(ev):
    """How long a pointer position takes to reach the screen, as far as the log tells:
    to the redraw that draws the first frame with the cursor there. Presenting that redraw
    takes a refresh or more on top, which the log can't see."""
    get = lambda k: ev.get(k, [])
    redraws = get("redraw")
    print("\nInput latency:")
    if len(redraws) > 1:
        span = redraws[-1][0] - redraws[0][0]
        durs = [a / 1000.0 for _, a, _, _ in redraws]
        busy = sum(durs)
        # An input that comes while a redraw holds the main thread waits for its end
        wait = sum(d * d / 2 for d in durs) / span if span > 0 else 0
        print(
            f"  main thread in redraws: {100 * busy / span:.0f}% of the time; "
            f"an input waits {wait:.2f}ms on average for the redraw to end"
        )
    # Pointer moves from the OS to the frontend sending them (manual runs)
    os_t = [t for t, *_ in get("os")]
    in_t = [t for t, *_ in get("in")]
    if len(os_t) > 2:
        # Gaps between the pointer moves the OS gave, in refreshes of the display, while
        # moving: a 2 is a refresh without one
        hf = sorted(b[0] - a[0] for a, b in zip(get("hframe"), get("hframe")[1:]))
        refresh = hf[len(hf) // 2] if hf else 16.67
        gaps = [round((b - a) / refresh) for a, b in zip(os_t, os_t[1:]) if b - a < 100]
        if gaps:
            hist = {}
            for g in gaps:
                hist[g] = hist.get(g, 0) + 1
            print("  OS pointer moves, gap in refreshes: " + ", ".join(
                f"{g}: {100 * n / len(gaps):.1f}%" for g, n in sorted(hist.items())))
    if os_t and in_t:
        waits = []
        for t in os_t:
            i = bisect_left(in_t, t)
            if i < len(in_t) and in_t[i] - t < 100:
                waits.append(in_t[i] - t)
        stats("OS pointer move -> sent to the emulator", waits)
    # A sent position, through the emulator, to the frontend drawing it
    applies = get("apply")
    apply_t = [t for t, *_ in applies]
    fc = get("fcursor")
    gframe_t = {s: t for t, s, *_ in get("gframe")}
    render_t = {s: t for t, s, *_ in get("grender")}
    hframes = [(t, s) for t, s, *_ in get("hframe") if s >= 0]
    h_t = [t for t, _ in hframes]
    stages = {"sent -> taken by the emulator": [], "taken -> in a rendered frame": [],
              "rendered -> handed to the frontend": [], "handed over -> drawn": [],
              "sent -> drawn (total)": []}
    for t0, _, _, _ in get("in")[::8]:
        i = bisect_left(apply_t, t0)
        if i >= len(applies) or applies[i][0] - t0 > 100:
            continue
        t1, x, y, _ = applies[i]
        # The first frame rendered after it with the cursor there
        seq = next((s for t, s, cx, cy in fc if t >= t1 and (cx, cy) == (x, y) and t - t1 < 200), None)
        if seq is None or seq not in render_t or seq not in gframe_t:
            continue
        t2, t3 = render_t[seq], gframe_t[seq]
        k = bisect_left(h_t, t3)
        while k < len(hframes) and hframes[k][1] < seq:
            k += 1
        if k >= len(hframes):
            continue
        t4 = hframes[k][0]
        for name, v in zip(stages, [t1 - t0, t2 - t1, t3 - t2, t4 - t3, t4 - t0]):
            stages[name].append(v)
    for name, vs in stages.items():
        stats(name, vs)

    # Positions the emulator took per machine frame: steady 2 (125 Hz into 60 Hz) is
    # smooth; runs of 0 and 2 or 1 and 3 are the input arriving at the frame boundary
    renders = [t for t, *_ in get("grender")]
    if len(renders) > 2 and apply_t:
        counts = [bisect_left(apply_t, b) - bisect_left(apply_t, a) for a, b in zip(renders, renders[1:])]
        hist = {}
        for c in counts:
            hist[c] = hist.get(c, 0) + 1
        total = len(counts)
        print("  positions taken per machine frame: " + ", ".join(
            f"{c}: {100 * n / total:.1f}%" for c, n in sorted(hist.items())))
        # Frames whose count differs from the previous one by 2 or more: uneven steps
        flips = [renders[i + 1] for i in range(1, len(counts)) if abs(counts[i] - counts[i - 1]) >= 2]
        g = groups(flips, 300)
        print(f"  frames with 2+ positions more or fewer than the last: {len(flips)}, in {len(g)} groups")


def main(path, start_s=0.0):
    ev = {}
    with open(path) as f:
        for row in csv.DictReader(f):
            t = int(row["t_us"]) / 1000.0
            if t < start_s * 1000:
                continue
            ev.setdefault(row["event"], []).append(
                (t, int(row["a"]), int(row["b"]), int(row["c"]))
            )
    get = lambda k: ev.get(k, [])
    inputs, applies = get("in"), get("apply")
    gframes, gskips, hframes = get("gframe"), get("gskip"), get("hframe")
    fcursor = {s: (x, y) for _, s, x, y in get("fcursor")}
    gframe_t = {s: t for t, s, _, _ in gframes}
    skip_t = [t for t, *_ in gskips]
    apply_t = [t for t, *_ in applies]

    print(f"Log: {path}" + (f" (from {start_s:g}s)" if start_s else ""))
    pacing_report(ev)
    latency_report(ev)
    print("\nTiming (real time between events):")
    stats("host pointer input", [b[0] - a[0] for a, b in zip(inputs, inputs[1:])])
    stats("applied to guest", [b[0] - a[0] for a, b in zip(applies, applies[1:])])
    guest = sorted([t for t, *_ in gframes] + skip_t)
    stats("guest frames (rendered+skipped)", [b - a for a, b in zip(guest, guest[1:])])
    stats("host frames", [b[0] - a[0] for a, b in zip(hframes, hframes[1:])])
    if guest:
        print(f"  guest frames skipped (frontend had not taken previous): {len(skip_t)} of {len(guest)}")
    new_h = sum(1 for h in hframes if h[1] >= 0)
    print(f"  host frames with a new guest frame: {new_h} of {len(hframes)}")
    raw_report(get("raw"), get("os"))

    # Host refreshes each guest frame stayed on screen, from the time to the
    # next new one in units of the typical time between host frames (the
    # refresh period, as host frames come once per refresh while drawing).
    # With a 60 Hz machine on a 120 Hz display, all should be 2; 1 or 3 shows
    # as judder. Gaps over 100 ms (pauses, idle) are left out.
    new_t = [t for t, s, _, _ in hframes if s >= 0]
    host_dt = sorted(b[0] - a[0] for a, b in zip(hframes, hframes[1:]))
    if len(new_t) > 1 and host_dt:
        refresh = host_dt[len(host_dt) // 2]
        shown_for = [round((b - a) / refresh) for a, b in zip(new_t, new_t[1:]) if b - a < 100]
        print(f"  host refreshes each guest frame was shown for (refresh {refresh:.2f}ms):")
        for n in sorted(set(shown_for)):
            k = shown_for.count(n)
            print(f"    {n:3d}: {k:6d} ({100 * k / len(shown_for):.1f}%)")

    # Visible cursor movement per host frame
    shown = []  # (t, seq or None, cursor pos)
    cur_seq = None
    for t, s, _, _ in hframes:
        if s >= 0:
            cur_seq = s
        if cur_seq is not None and cur_seq in fcursor:
            shown.append((t, s if s >= 0 else None, cur_seq))
    disp = []
    for (t0, _, s0), (t1, new, s1) in zip(shown, shown[1:]):
        (x0, y0), (x1, y1) = fcursor[s0], fcursor[s1]
        disp.append((t1, new, s0, s1, ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5))

    causes = {}
    moving = 0
    W = 10
    for i, (t, new, s0, s1, d) in enumerate(disp):
        win = [x[4] for x in disp[max(0, i - W) : i + W + 1] if x[4] > 0]
        if len(win) < W:
            continue
        m = st.median(win)
        if m < 2:
            continue
        moving += 1
        if 0.5 * m <= d <= 1.6 * m:
            continue
        kind = "stall" if d < 0.5 * m else "jump"
        if new is None:
            cause = "no new guest frame for this host refresh"
        else:
            t0, t1 = gframe_t.get(s0), gframe_t.get(s1)
            nskip = bisect_left(skip_t, t1) - bisect_right(skip_t, t0) if t0 and t1 else 0
            napply = bisect_left(apply_t, t1) - bisect_right(apply_t, t0) if t0 and t1 else -1
            if nskip > 0:
                cause = "guest frame(s) skipped before this one"
            elif napply == 0:
                cause = "guest cursor: no new position reached the guest that frame"
            elif napply >= 2:
                cause = "guest cursor: several positions reached the guest that frame"
            else:
                cause = "guest cursor: other"
        causes[(kind, cause)] = causes.get((kind, cause), 0) + 1

    print(f"\nHost frames while the cursor moves steadily: {moving}")
    bad = sum(causes.values())
    if moving:
        print(f"  uneven (stall <0.5x or jump >1.6x the local median step): {bad} ({100 * bad / moving:.1f}%)")
    for (kind, cause), n in sorted(causes.items(), key=lambda kv: -kv[1]):
        print(f"    {n:5d}  {kind:5s}  {cause}")


if __name__ == "__main__":
    # judder_analyze.py LOG [FROM_SECONDS]
    main(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 0.0)
