"""hud_trace.py <log> [<log> ...]: how steady the HUD is at a non-16:9 aspect, from a run's RECOMP_HUD_LOG=1 trace
(gfx_gpu.c hud_layout: `hudt <frame> <key> <mover> <x0> <x1> <y0> <y1> <final centre> <final width> <menu scale>`).

  off map   moving draws (notes on their way) that land away from where the layout's one mapping puts their own centre (S
            times it: S from the run's log) -- a note that should line up with its button doesn't
  jumps     a moving draw followed from one frame to the next (the same kind, nearest where it was) whose distance from the
            mapping changed: it jumped. Per 100 steps followed, and the worst ones
  shape     the same kind of draw drawn at a different width for its size from one frame to the next (a note's width ratio
            flipping): shape changes per 100 steps
  wobble    a draw that stands still (the same key, the same box as last frame) landing somewhere else on screen
"""
import collections, statistics, sys


def load(path):
    frames = collections.defaultdict(list)
    for line in open(path, errors="replace"):
        if not line.startswith("hudt "): continue
        p = line.split()
        if len(p) < 11: continue
        try:
            fr = int(p[1]); key = p[2]; mv = int(p[3]); x0, x1, y0, y1, fc, fw = map(float, p[4:10])
        except ValueError: continue
        frames[fr].append(dict(key=key, mv=mv, c=0.5 * (x0 + x1), cy=0.5 * (y0 + y1), w=x1 - x0, h=y1 - y0, box=(x0, x1, y0, y1), fc=fc, fw=fw))
    return frames


def layout_factor(path):
    """S, the layout's one position factor, from the log's own line (gfx_gpu.c: "narrower HUD: positions x<S>" / "wider HUD")"""
    for line in open(path, errors="replace"):
        if "HUD: positions x" in line:
            try: return float(line.split("positions x")[1].split()[0])
            except (IndexError, ValueError): pass
    return None


def analyse(path):
    frames = load(path); S = layout_factor(path)
    fs = sorted(frames)
    if len(fs) < 2 or S is None: print(f"{path}: {len(fs)} traced frames, factor {S} -- nothing to measure"); return None
    # off: how far a draw lands from where the one mapping puts its own centre (S * c). A moving draw (a note) should be on it
    # always; a jump is a note's offset changing from one frame to the next -- matching two identical notes the wrong way
    # round (they fly out of the middle both ways at once) changes nothing when both are on the mapping
    off = lambda d: d["fc"] - S * d["c"]
    small = lambda d: d["w"] <= 0.5 and d["h"] <= 1.0
    movers = [d for f in fs for d in frames[f] if d["mv"] and small(d)]
    offmap = [d for d in movers if abs(off(d)) > 0.01]
    steps = jumps = 0; worst = []; wobble = still = 0
    shape = 0
    for a, b in zip(fs, fs[1:]):
        if b != a + 1: continue
        by_key = collections.defaultdict(list)
        for d in frames[a]: by_key[d["key"]].append(d)
        boxes = {(d["key"], d["box"]): d for d in frames[a]}
        for d in frames[b]:
            if not d["mv"]:
                o = boxes.get((d["key"], d["box"]))
                if o: still += 1; wobble += abs(o["fc"] - d["fc"]) > 0.002
                continue
            if not small(d): continue
            cands = by_key.get(d["key"], [])
            if not cands: continue
            o = min(cands, key=lambda e: (e["c"] - d["c"]) ** 2 + (e["cy"] - d["cy"]) ** 2)
            if ((o["c"] - d["c"]) ** 2 + (o["cy"] - d["cy"]) ** 2) ** 0.5 > 0.08: continue
            steps += 1
            dj = off(d) - off(o)
            if abs(dj) > 0.01: jumps += 1; worst.append((abs(dj), b, d["key"], d["c"], off(o), off(d)))
            ra = o["fw"] / o["w"] if o["w"] > 1e-4 else 0; rb = d["fw"] / d["w"] if d["w"] > 1e-4 else 0
            if ra and rb and abs(ra - rb) > 0.02 * max(ra, rb): shape += 1
    n = max(1, steps); nm = max(1, len(movers))
    print(f"{path}: {len(fs)} frames, S {S:.3f}; moving draws off the mapping {100 * len(offmap) / nm:.1f}% ({len(offmap)} of {len(movers)}); "
          f"note steps {steps}: jumps {100 * jumps / n:.2f}/100 ({jumps}), shape changes {100 * shape / n:.2f}/100 ({shape}); still draws that wobbled {wobble} of {still}")
    for w in sorted(worst, reverse=True)[:6]:
        print(f"   jump  frame {w[1]} key {w[2]} at x {w[3]:+.3f}: off the mapping by {w[4]:+.4f}, then {w[5]:+.4f}")
    return dict(steps=steps, jumps=jumps, shape=shape, off=len(offmap), movers=len(movers), wobble=wobble, still=still)


if __name__ == "__main__":
    for p in sys.argv[1:]: analyse(p)
