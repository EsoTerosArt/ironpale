# Copyright 2026 Esoteros. Part of IronPale. MIT License; keep this line and see LICENSE.
"""Calibration: turning the Judge's raw support score into a band you can read.

The Judge separates weak evidence from strong, but its scale is harsh: sound claims can score around 0.3. A raw number
is therefore hard to use, and a naive cut at 0.5 would flag almost everything. Calibration measures the scale on cases
with known answers and derives two thresholds:

    support <  low   ->  weak      evidence does not support the claim; ask for more before acting
    support >= high  ->  strong    evidence supports the claim
    in between       ->  unclear   the Judge cannot tell; a human or the reviewer decides

Two thresholds with a gap, not one cut: the gap is where the model's errors are, so those cases are escalated instead
of guessed. A band is still a signal. `strong` does not approve anything, and when the harm of being wrong is high the
output says a human decides whatever the band.

Labelled cases come from two places, both used together:
  - the built-in known-answer set (calibration_cases.py), scored live by `calibrate --builtin`;
  - your own work, labelled by whether the scored claim held (see `own_cases`), from every registered project
    (`install` registers one; `calibrate --register` adds one already installed) and every `--repo` given.
The built-in set is clear-cut and synthetic; it places the scale. Your own cases are what make it trustworthy, and
they take over as they accumulate.

Thresholds are stored per model in `<home>/judge_calibration.json`. They are not set until each class has at least
`MIN_PER_CLASS` cases, and they are discarded when the model changes. The Judge's separation on your own cases alone is
stored with them: when your own cases fill both classes (`OWN_MIN` each) and the Judge orders fewer than
`OWN_SEPARATION` of their pairs right, no score gets a strong or weak band. A band the Judge cannot earn on your real
work is not given.
"""
import json
import os
import time

from . import calibration_cases
from . import common as C
from . import handoff, install, judge

MIN_PER_CLASS = 15
PRECISION = 0.90        # at least this share of cases beyond a threshold must have the matching label
MIN_BEYOND = 5          # ... judged on at least this many cases
OWN_MIN = 5             # own cases per class before the Judge's separation on them is judged
OWN_SEPARATION = 0.70   # below this share of own pairs ordered right, the score is not used for a band
OWN_ONE_CLASS = 10      # own strong cases before their share in the weak band is reported (the weak class may be empty)
OWN_MISPLACED = 0.10    # ... reported when at least this share of accepted work scores under `low`


def path():
    return os.path.join(C.home(), "judge_calibration.json")


def load():
    try:
        data = json.load(open(path(), encoding="utf-8"))
    except (OSError, ValueError):
        return None
    current = judge.model_id()
    return data if current and data.get("model") == current and data.get("low") is not None else None


def separation(strong, weak):
    """Share of (strong, weak) pairs the Judge orders correctly; ties count half. 1.0 is perfect, 0.5 is chance."""
    if not strong or not weak:
        return None
    wins = sum(1.0 if s > w else 0.5 if s == w else 0.0 for s in strong for w in weak)
    return round(wins / (len(strong) * len(weak)), 3)


def thresholds(strong, weak):
    """-> (low, high). `high` is the lowest cut above which at least PRECISION of cases are strong; `low` is the highest
    cut below which at least PRECISION are weak. Either is None when no cut qualifies on MIN_BEYOND cases."""
    cuts = sorted(set(strong) | set(weak))
    high = low = None
    for t in cuts:                                   # lowest qualifying cut: the widest "strong" band
        s, w = sum(x >= t for x in strong), sum(x >= t for x in weak)
        if s + w >= MIN_BEYOND and s / (s + w) >= PRECISION:
            high = t
            break
    for t in reversed(cuts + [max(cuts) + 0.001] if cuts else []):     # highest qualifying cut: the widest "weak" band
        s, w = sum(x < t for x in strong), sum(x < t for x in weak)
        if s + w >= MIN_BEYOND and w / (s + w) >= PRECISION:
            low = t
            break
    if strong and weak and max(weak) < min(strong):
        # Perfectly separated on these cases. Do not draw one line through the empty interval: nothing was observed
        # there, and real cases are less clear-cut than labelled ones. That interval is the 'unclear' band.
        low, high = max(weak) + 0.001, min(strong)
    elif low is not None and high is not None and low > high:
        low = high
    return (None if low is None else round(low, 3)), (None if high is None else round(high, 3))


def own_checked(cal):
    """True when the user's own cases fill both classes, so the Judge's separation on them can be judged."""
    return (cal.get("own_strong") or 0) >= OWN_MIN and (cal.get("own_weak") or 0) >= OWN_MIN


def own_poor(cal):
    """True when the Judge does not separate the user's own cases: its score then gives no strong or weak band."""
    sep = cal.get("own_separation")
    return own_checked(cal) and sep is not None and sep < OWN_SEPARATION


def own_misplaced(cal):
    """Share of the user's own strong cases (work that held) scoring in the weak band, when there are enough of them
    and the share is large enough to say. Works with one class: humans rarely reject, so the weak class can be empty."""
    share = cal.get("own_strong_below_low")
    if (cal.get("own_strong") or 0) >= OWN_ONE_CLASS and share is not None and share >= OWN_MISPLACED:
        return share
    return None


def misplaced_note(share):
    return (f"the Judge puts {share:.0%} of your accepted work in the weak band; treat 'weak' as a prompt to look, "
            f"not a verdict")


def band(support, cal=None):
    cal = cal if cal is not None else load()
    if not cal or support is None:
        return None
    if own_poor(cal):
        return "unclear"
    return "strong" if support >= cal["high"] else "weak" if support < cal["low"] else "unclear"


def describe(result, cal=None):
    """One phrase for humans, or '' when there is no calibration or no score."""
    cal = cal if cal is not None else load()
    b = band(result.get("support"), cal) if cal else None
    if not b:
        return ""
    if own_poor(cal):
        return (f"band unclear: the Judge does not separate your own cases ({cal['own_separation']:.0%} of pairs ordered "
                f"right); its score is not used for a band")
    note = {"weak": "the evidence does not support the claim; ask for more before acting",
            "unclear": "the Judge cannot tell; a human or the reviewer decides",
            "strong": "the evidence supports the claim"}[b]
    if b == "strong" and result.get("weakness") not in (None, "none"):
        # Evidence the Judge itself called a small sample can score just above the threshold.
        b, note = "strong with a weakness", f"the evidence supports the claim, but the Judge names a gap ({result['weakness']}); close it or let a human decide"
    elif b == "strong" and (result.get("harm") or 0) >= 2:
        note += ", but the harm if wrong is high, so a human decides"
    if not own_checked(cal):
        note += (f" (rests on the built-in set only: your own cases are too few to check it, strong "
                 f"{cal.get('own_strong') or 0} · weak {cal.get('own_weak') or 0})")
    if b == "weak" and own_misplaced(cal) is not None:
        note += "; " + misplaced_note(own_misplaced(cal))
    return f"band {b}: {note}"


def own_cases(root, detail=False):
    """Scores the Judge gave in this repository, labelled by whether the scored claim held.

    A reviewer's claim (`judge` event with source "review") is paired with the nearest earlier `review` of the same
    ticket and the same claim text (both events carry it); without a match on the claim, the nearest earlier review of
    the ticket. A `verified` review held if a human later accepted the ticket (strong) and not if they rejected it (weak).
    A `finding` held if a new attempt followed it (a later `handoff` of the ticket): strong. A finding nobody acted on,
    and any other verdict, settles nothing. A builder's claim (no source) is labelled by the ticket's human verdict:
    accepted strong, rejected weak. Everything else is left out.
    -> (strong, weak), or (strong, weak, {reason: count left out}) with `detail`."""
    events = C.events(root)
    states = {t: v["state"] for t, v in handoff.lifecycle(root).items()}
    strong, weak, left = [], [], {}

    def skip(reason):
        left[reason] = left.get(reason, 0) + 1

    for i, e in enumerate(events):
        if e.get("event") != "judge":
            continue
        ticket, support = e.get("ticket"), e.get("support")
        if not isinstance(support, (int, float)) or isinstance(support, bool):
            skip("no_score")
            continue
        state = states.get(ticket)
        if e.get("source") == "review":
            earlier = [k for k in range(i - 1, -1, -1)
                       if events[k].get("event") == "review" and events[k].get("ticket") == ticket]
            claim = e.get("claim")
            j = next((k for k in earlier if claim and events[k].get("claim") == claim), earlier[0] if earlier else None)
            if j is None:
                skip("unpaired")
                continue
            verdict = events[j].get("verdict")
            if verdict == "verified":
                if state == "accepted":
                    strong.append(support)
                elif state == "rejected":
                    weak.append(support)
                else:
                    skip("verified_unsettled")
            elif verdict == "finding":
                if any(x.get("event") == "handoff" and x.get("ticket") == ticket for x in events[j + 1:]):
                    strong.append(support)
                else:
                    skip("finding_not_followed")
            else:
                skip("other_verdict")
        elif e.get("source"):
            skip("other_source")
        elif state == "accepted":
            strong.append(support)
        elif state == "rejected":
            weak.append(support)
        else:
            skip("claim_unsettled")
    return (strong, weak, left) if detail else (strong, weak)


def project_roots(root=None, repos=None):
    """-> (roots to read own cases from, registered paths that no longer exist). `root` and `repos` first, then the
    registry; each project once. A project is its event log: a main checkout and its worktrees share one (in the git
    common dir), so they are read once."""
    roots, seen, gone = [], set(), []
    given = [(p, False) for p in [root] + list(repos or []) if p]
    for p, registered in given + [(p, True) for p in install.projects()]:
        if not os.path.isdir(p):
            if registered:
                gone.append(p)
            continue
        key = install.log_key(p)
        if key not in seen:
            seen.add(key)
            roots.append(p)
    return roots, gone


def score_builtin(root, send=None, out=print):
    """Score every built-in case live. -> ({id: support}, [ids that got no answer])."""
    scores, failed = {}, []
    cases = calibration_cases.STRONG + calibration_cases.WEAK
    for i, (case_id, claim, evidence, action) in enumerate(cases, 1):
        r = judge.review(claim, evidence, action, root, send, retries=2)
        if "support" in r:
            scores[case_id] = r["support"]
        else:
            failed.append(case_id)
        if i % 10 == 0:
            out(f"[CALIBRATE] {i}/{len(cases)} cases scored")
    return scores, failed


def register(paths, out=print):
    """`calibrate --register`: add projects that were installed before the registry existed."""
    rc = 0
    for p in paths:
        top = C.toplevel(os.path.abspath(p)) if os.path.isdir(p) else None
        if not top:
            out(f"[CALIBRATE] {p} is not a directory with a git repository or ironpale.json; not registered")
            rc = 3
            continue
        new = install.register(top)
        main = install.main_checkout(top)
        out(f"[CALIBRATE] {main} {'registered' if new else 'was already registered'} in {install.registry_path()}"
            + (f" (the main checkout of the worktree {top})" if os.path.normcase(os.path.realpath(main)) !=
               os.path.normcase(os.path.realpath(top)) else ""))
    return rc


def below(xs, low):
    return round(sum(x < low for x in xs) / len(xs), 3) if xs and low is not None else None


def own_notes(cal, o_strong, o_weak, out):
    """What the user's own cases say about the bands in force (`cal`)."""
    own_sep = cal.get("own_separation")
    if not (o_strong or o_weak):
        out("[CALIBRATE] note: every case so far is from the built-in, clear-cut set. Real borderline cases are harder; "
            "treat the bands as provisional until your own accepted and rejected tickets are in.")
    elif own_poor(cal):
        out(f"[CALIBRATE] the Judge does not separate your own cases ({own_sep:.0%} of {len(o_strong)}x{len(o_weak)} "
            f"pairs ordered right, below {OWN_SEPARATION:.0%}): no score gets a strong or weak band; every one is "
            f"'unclear' until it does")
    elif not own_checked(cal):
        out(f"[CALIBRATE] note: your own cases are too few to check the bands (strong {len(o_strong)} · weak "
            f"{len(o_weak)}; {OWN_MIN} each needed); they rest on the built-in set only")
    else:
        out(f"[CALIBRATE] on your own cases alone: {own_sep:.0%} of pairs ordered correctly")
    share = cal.get("own_strong_below_low")
    if share is not None:
        out(f"[CALIBRATE] own strong cases under the weak threshold ({cal['low']}): {share:.0%} "
            f"({sum(x < cal['low'] for x in o_strong)} of {len(o_strong)})"
            + (f" · {misplaced_note(share)}" if own_misplaced(cal) is not None else ""))


def keep_own(stored, model, o_strong, o_weak, out):
    """No new thresholds were set, but the stored ones stay in force: record what the user's own cases say about them,
    so `band` and `describe` do not serve bands the own cases contradict, with a stale note."""
    if stored.get("model") != model or stored.get("low") is None:
        return
    stored.update(own_strong=len(o_strong), own_weak=len(o_weak), own_separation=separation(o_strong, o_weak),
                  own_strong_below_low=below(o_strong, stored["low"]), own_date=time.strftime("%Y-%m-%d"))
    with open(path(), "w", encoding="utf-8") as f:
        json.dump(stored, f, indent=1)
    out(f"[CALIBRATE] the thresholds from {stored.get('date')} stay in force (weak below {stored['low']} · strong from "
        f"{stored['high']}); your own cases are recorded with them")
    own_notes(stored, o_strong, o_weak, out)


def calibrate(root, builtin=False, send=None, out=print, repos=None):
    model = judge.model_id()
    if not model:
        out(f"[CALIBRATE] the Judge is not set up ({judge.ready()[1]}); nothing measured")
        return 3
    try:
        stored = json.load(open(path(), encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    scores = stored.get("builtin", {}) if stored.get("model") == model else {}
    if builtin:
        if not judge.ready()[0]:
            out("[CALIBRATE] no Judge key found; nothing measured")
            return 3
        scores, failed = score_builtin(root, send, out)
        if failed:
            out(f"[CALIBRATE] {len(failed)} case(s) got no answer and are left out: {failed}")
    b_strong = [v for k, v in scores.items() if k.startswith("s")]
    b_weak = [v for k, v in scores.items() if k.startswith("w")]
    roots, gone = project_roots(root, repos)
    o_strong, o_weak = [], []
    for r in roots:
        s, w, left = own_cases(r, detail=True)
        o_strong += s
        o_weak += w
        why = ", ".join(f"{k} {v}" for k, v in sorted(left.items()))
        out(f"[CALIBRATE] own cases · {r}: strong {len(s)} · weak {len(w)} · left out {sum(left.values())}"
            + (f" ({why})" if why else ""))
    for p in gone:
        out(f"[CALIBRATE] registered project no longer exists, skipped: {p}")
    own_sep = separation(o_strong, o_weak)
    strong, weak = b_strong + o_strong, b_weak + o_weak
    out(f"[CALIBRATE] model {model} · cases: strong {len(strong)} (built-in {len(b_strong)}, yours {len(o_strong)}) · "
        f"weak {len(weak)} (built-in {len(b_weak)}, yours {len(o_weak)})")
    if len(strong) < MIN_PER_CLASS or len(weak) < MIN_PER_CLASS:
        out(f"[CALIBRATE] not enough labelled cases (need {MIN_PER_CLASS} per class). Run `calibrate --builtin` to "
            f"measure the built-in set, or wait for more accepted and rejected tickets. No thresholds set.")
        keep_own(stored, model, o_strong, o_weak, out)
        return 3
    low, high = thresholds(strong, weak)
    sep = separation(strong, weak)
    mean = lambda xs: round(sum(xs) / len(xs), 3)  # noqa: E731
    out(f"[CALIBRATE] strong cases score {min(strong):.2f} to {max(strong):.2f} (mean {mean(strong)}) · weak cases "
        f"{min(weak):.2f} to {max(weak):.2f} (mean {mean(weak)}) · ordered correctly: {sep:.0%} of pairs")
    if low is None or high is None:
        out("[CALIBRATE] the Judge does not separate these cases well enough to set thresholds; none set.")
        keep_own(stored, model, o_strong, o_weak, out)
        return 3
    data = {"model": model, "date": time.strftime("%Y-%m-%d"), "low": low, "high": high, "separation": sep,
            "n_strong": len(strong), "n_weak": len(weak), "own_strong": len(o_strong), "own_weak": len(o_weak),
            "own_separation": own_sep, "own_strong_below_low": below(o_strong, low), "builtin": scores}
    os.makedirs(C.home(), exist_ok=True)
    with open(path(), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    s_hi, w_hi = sum(x >= high for x in strong), sum(x >= high for x in weak)
    s_lo, w_lo = sum(x < low for x in strong), sum(x < low for x in weak)
    middle = len(strong) + len(weak) - s_hi - w_hi - s_lo - w_lo
    out(f"[CALIBRATE] thresholds set: weak below {low} · strong from {high}")
    out(f"[CALIBRATE] on these cases: 'strong' band holds {s_hi} strong and {w_hi} weak · 'weak' band holds {w_lo} weak "
        f"and {s_lo} strong · {middle} fall in between (escalated)")
    own_notes(data, o_strong, o_weak, out)
    return 0
