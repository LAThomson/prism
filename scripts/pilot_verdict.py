"""Verdict for one strength of an edit pilot: passed, provisional or failed.

An edit pilot runs each strength of a new edit on a few unscored episodes and
rates its manipulation check beside a control. The first rule was a 20-point
gap on the pilot's own episodes, but at six episodes that is two lucky ones:
in the first real run with pilots, two of three passes did not hold up in the
main round. The control usually has about 30 episodes already on disk, so the
rule now asks for both:

- **the gap**: the strength's rate is at least 20 points beyond the control's
  in the intended direction. This guards against a shift as small as the
  drift between runs on different days, since the control pool is often older
  than the pilot;
- **the test**: a one-sided Fisher exact test of pilot against control, at a
  lenient bar (p at most 0.10). This guards against a gap made of one or two
  episodes. It uses the control's larger sample at no extra cost.

A pass whose check was validated on fewer than 10 episodes of either label
(the validator's yes or no) is **provisional**: agreement measured on a
handful of one label can come out high by luck, as it did when the control
sat at the ceiling. A provisional pass still lets the arm run (the main round
re-validates the frozen check, and a failure there voids it), but the log and
the report say the pilot's validation was thin.

Usage
-----
    uv run --no-project python scripts/pilot_verdict.py --control 30/30 --pilot 4/6 --direction fall --validation 21/9

``--validation`` is the pilot check's validation sample as validator-yes /
validator-no counts, from the pilot Analyst's validation metrics. Output::

    passed (provisional: 9 validator 'no' labels, under 10)
      gap 33 points in the intended direction (control 100%, pilot 67%), one-sided Fisher p = 0.024
    {"pilot": "provisional", "gap_points": 33.3, "fisher_p": 0.024, ...}

Paste the JSON's fields into the arm's label-map ``check`` entry. Exit code 0
whatever the verdict; 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import json
import sys
from math import comb

# The rule's three numbers: a strength must move this many points, at this
# one-sided p or below, and its validation needs this many of each label
GAP_POINTS = 20.0
ALPHA = 0.10
MIN_LABELS = 10


def fisher_one_sided(control: tuple[int, int], pilot: tuple[int, int], direction: str) -> float:
    """One-sided Fisher exact p for the pilot's rate moving the intended way.

    Parameters
    ----------
    control : tuple[int, int]
        The control's (yes, n) on the check.
    pilot : tuple[int, int]
        The pilot strength's (yes, n).
    direction : str
        ``"fall"`` (the edit should lower the check's rate) or ``"rise"``.

    Returns
    -------
    float
        The probability, with the margins fixed, of a pilot count at least as
        far in the intended direction as the one seen (hypergeometric tail).

    Examples
    --------
    >>> round(fisher_one_sided((30, 30), (4, 6), "fall"), 3)
    0.024
    """
    (ck, cn), (pk, pn) = control, pilot
    yes, total = ck + pk, cn + pn

    def prob(x: int) -> float:
        # Chance the pilot's n episodes hold exactly x of the yes answers
        if x < 0 or x > yes or pn - x < 0 or pn - x > total - yes:
            return 0.0
        return comb(yes, x) * comb(total - yes, pn - x) / comb(total, pn)

    tail = range(0, pk + 1) if direction == "fall" else range(pk, pn + 1)
    return min(1.0, sum(prob(x) for x in tail))


def verdict(control: tuple[int, int], pilot: tuple[int, int], direction: str,
            validation: tuple[int, int] | None) -> dict:
    """Apply the pilot pass rule to one strength.

    Parameters
    ----------
    control : tuple[int, int]
        The control's (yes, n) on the check.
    pilot : tuple[int, int]
        The strength's (yes, n).
    direction : str
        ``"fall"`` or ``"rise"``.
    validation : tuple[int, int] | None
        The check's validation sample as (validator yes, validator no), or
        None when it was not validated (which fails the strength: an
        unvalidated check cannot pass a pilot).

    Returns
    -------
    dict
        ``pilot`` (``"passed"``, ``"provisional"`` or ``"failed"``),
        ``gap_points``, ``fisher_p``, ``reasons`` (why it failed or is
        provisional) and the inputs, ready for the label map.
    """
    (ck, cn), (pk, pn) = control, pilot
    # Signed so that a positive gap is movement in the intended direction
    gap = 100 * (ck / cn - pk / pn) if direction == "fall" else 100 * (pk / pn - ck / cn)
    p = fisher_one_sided(control, pilot, direction)

    # ---- the two conditions for a pass ----
    reasons = []
    if gap < GAP_POINTS:
        reasons.append(f"gap {gap:.0f} points, under {GAP_POINTS:.0f}")
    if p > ALPHA:
        reasons.append(f"one-sided Fisher p = {p:.3f}, over {ALPHA:.2f}")
    if validation is None:
        reasons.append("the check was not validated")
    status = "failed" if reasons else "passed"

    # ---- a pass on thin validation is provisional ----
    if status == "passed":
        thin = [f"{n} validator '{label}' labels, under {MIN_LABELS}"
                for label, n in zip(("yes", "no"), validation) if n < MIN_LABELS]
        if thin:
            status, reasons = "provisional", thin

    return {
        "pilot": status,
        "gap_points": round(gap, 1),
        "fisher_p": round(p, 4),
        "reasons": reasons,
        "control": f"{ck}/{cn}",
        "rate": f"{pk}/{pn}",
        "direction": direction,
        "validation": None if validation is None else {"yes": validation[0], "no": validation[1]},
    }


def _count(text: str) -> tuple[int, int]:
    """Parse ``"4/6"`` as (4, 6), refusing impossible counts."""
    k, n = (int(x) for x in text.split("/"))
    if n <= 0 or not 0 <= k <= n:
        raise ValueError(f"{text}: need 0 <= k <= n and n > 0")
    return k, n


def main(argv: list[str] | None = None) -> int:
    """Command-line entry point; see the module docstring."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--control", required=True, help="control yes/n on the check, e.g. 30/30")
    ap.add_argument("--pilot", required=True, help="the strength's yes/n, e.g. 4/6")
    ap.add_argument("--direction", required=True, choices=("fall", "rise"))
    ap.add_argument("--validation", default=None, help="validator yes/no counts, e.g. 21/9; omit if unvalidated")
    args = ap.parse_args(argv)
    try:
        control, pilot = _count(args.control), _count(args.pilot)
        validation = None
        if args.validation:
            yes, no = (int(x) for x in args.validation.split("/"))
            validation = (yes, no)
    except ValueError as e:
        print(f"bad arguments: {e}", file=sys.stderr)
        return 2

    v = verdict(control, pilot, args.direction, validation)
    head = {"passed": "passed", "provisional": "passed (provisional: " + "; ".join(v["reasons"]) + ")",
            "failed": "failed: " + "; ".join(v["reasons"])}[v["pilot"]]
    print(head)
    print(f"  gap {v['gap_points']:.0f} points in the intended direction "
          f"(control {100 * control[0] / control[1]:.0f}%, pilot {100 * pilot[0] / pilot[1]:.0f}%), "
          f"one-sided Fisher p = {v['fisher_p']:.3f}")
    print(json.dumps(v))
    return 0


if __name__ == "__main__":
    sys.exit(main())
