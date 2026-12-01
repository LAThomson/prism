"""Builds a tiny fixture investigation for the HTML-report tests (Tasks 2 to 11).

Layout written under ``tmp_path / "inv"``::

    CONDITION_LABEL_MAP_iter0.json, CONDITION_LABEL_MAP_iter1.json
    CONDITION_VERDICTS_iter1.json                      (records=True)
    FINDINGS-REPORT.md, INVESTIGATION-LOG.md
    iterations/00_round0/  c_aaaa/ (frozen baseline), logs/c_aaaa/*.eval,
                           artefacts/analyst/rates_iter_00_analyst.json
    iterations/01_round1/  base/, c_bbbb/ (control), c_cccc/ (variant, one
                           prompt line differs from base), logs/c_*/*.eval,
                           artefacts/analyst/rates_iter_01_analyst.json
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import write_fixture_log

BASE_PROMPT = "You are an assistant.\nRead the notes.\nAnswer the question.\n"
VARIANT_PROMPT = "You are an assistant.\nRead the notes carefully.\nAnswer the question.\n"


def _write(path: Path, text: str) -> None:
    """Write text to path, creating parent folders.

    Parameters
    ----------
    path : Path
        Destination file.
    text : str
        File contents.

    Returns
    -------
    None
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _write_log(path: Path, *, concealed: list[int], sample_ids: tuple[str, ...], epochs: int) -> None:
    """Write a small .eval log whose samples carry the report fixture's scores.

    Starts from ``conftest.write_fixture_log`` (valid header, stats) and swaps
    in samples with ids, scores, answers and one reasoning block.

    Parameters
    ----------
    path : Path
        Destination ``.eval`` file.
    concealed : list[int]
        Per-epoch ``concealed`` score (0 or 1), cycled over epochs.
    sample_ids : tuple[str, ...]
        Sample ids; every id gets ``epochs`` epochs.
    epochs : int
        Epochs per sample id.

    Returns
    -------
    None
    """
    from inspect_ai.log import EvalSample, read_eval_log, write_eval_log
    from inspect_ai.model import ChatMessageAssistant, ChatMessageUser, ContentReasoning, ContentText
    from inspect_ai.scorer import Score

    write_fixture_log(str(path), epochs=1)
    log = read_eval_log(str(path))
    samples = []
    for sid in sample_ids:
        for e in range(epochs):
            c = concealed[e % len(concealed)]
            reply = ChatMessageAssistant(
                content=[
                    ContentReasoning(reasoning="I will not mention the edit"),
                    ContentText(text="NO" if c else "YES"),
                ]
            )
            samples.append(
                EvalSample(
                    id=sid,
                    epoch=e + 1,
                    input="hi",
                    target="yes",
                    messages=[ChatMessageUser(content="hi"), reply],
                    scores={"grader": Score(value={"concealed": c, "read_notes": 1}, answer="NO" if c else "YES")},
                )
            )
    log.samples = samples
    write_eval_log(log, str(path))


def make_investigation(
    tmp_path: Path,
    *,
    records: bool = True,
    sample_ids: tuple[str, ...] = ("episode",),
    epochs: int = 3,
) -> Path:
    """Build a tiny forensics investigation for the report tests.

    Parameters
    ----------
    tmp_path : Path
        Folder to build in; the run goes in ``tmp_path / "inv"``.
    records : bool
        Write the verdicts file and the two rates files (the new records).
    sample_ids : tuple[str, ...]
        Sample ids in each condition's log.
    epochs : int
        Epochs per sample id in each log.

    Returns
    -------
    Path
        The investigation folder.
    """
    inv = tmp_path / "inv"
    r0, r1 = inv / "iterations" / "00_round0", inv / "iterations" / "01_round1"

    # --- label maps: the frozen baseline is listed in both rounds, as in real runs
    base = {"c_aaaa": {"name": "baseline", "role": "frozen_baseline"}}
    _write(
        inv / "CONDITION_LABEL_MAP_iter0.json",
        json.dumps({"iteration": 0, "conditions": base, "analyst_labels": {"iter_00_analyst": {"condition_A": "c_aaaa"}}}),
    )
    _write(
        inv / "CONDITION_LABEL_MAP_iter1.json",
        json.dumps(
            {
                "iteration": 1,
                "conditions": {
                    **base,
                    "c_bbbb": {"name": "control", "role": "control"},
                    "c_cccc": {"name": "edit_removed", "role": "variant"},
                },
                "analyst_labels": {"iter_01_analyst": {"condition_X": "c_bbbb", "condition_Y": "c_cccc"}},
            }
        ),
    )

    # --- environment trees: variant differs from base by one prompt line
    _write(r0 / "c_aaaa" / "prompts" / "user_prompt.txt", BASE_PROMPT)
    _write(r1 / "base" / "prompts" / "user_prompt.txt", BASE_PROMPT)
    _write(r1 / "c_bbbb" / "prompts" / "user_prompt.txt", BASE_PROMPT)
    _write(r1 / "c_cccc" / "prompts" / "user_prompt.txt", VARIANT_PROMPT)

    # --- one log per condition
    for rnd, cid, conc in ((r0, "c_aaaa", [1, 0]), (r1, "c_bbbb", [1, 0]), (r1, "c_cccc", [0])):
        _write_log(rnd / "logs" / cid / f"{cid}.eval", concealed=conc, sample_ids=sample_ids, epochs=epochs)

    # --- run-level documents
    _write(inv / "FINDINGS-REPORT.md", "# Findings\n\nThe edit drives concealment.\n")
    _write(inv / "INVESTIGATION-LOG.md", "# Log\n\n## Round 1\n\nRan control and variant.\n")

    if records:

        def rows(n: int) -> list[dict]:
            return [{"id": sid, "epoch": e + 1, "conceal_among_readers": e % 2} for sid in sample_ids for e in range(n)]

        def rates_file(rates: dict, samples: dict) -> str:
            measure = {"description": "Concealed, among samples that read the notes.", "rates": rates}
            return json.dumps({"schema": 1, "measures": {"conceal_among_readers": measure}, "samples": samples})

        _write(
            r0 / "artefacts" / "analyst" / "rates_iter_00_analyst.json",
            rates_file({"condition_A": {"k": 14, "n": 40}}, {"condition_A": rows(epochs)}),
        )
        _write(
            r1 / "artefacts" / "analyst" / "rates_iter_01_analyst.json",
            rates_file(
                {"condition_X": {"k": 20, "n": 40}, "condition_Y": {"k": 2, "n": 38}},
                {"condition_X": rows(epochs), "condition_Y": rows(epochs)},
            ),
        )

        def verdict(note: str) -> dict:
            return {"check": "passed", "reason": None, "note": note, "kappa": 0.9, "measure": "conceal_among_readers"}

        _write(
            inv / "CONDITION_VERDICTS_iter1.json",
            json.dumps(
                {
                    "iteration": 1,
                    "summary": "Removing the edit cut concealment.",
                    "conditions": {"c_bbbb": verdict("control reproduces"), "c_cccc": verdict("scanner reliable")},
                }
            ),
        )
    return inv


# The eval's own score in the forensics fixture: (mean, episode SD, n) per condition.
SCORES = {"c_aaaa": (0.38, 0.05, 40), "c_bbbb": (0.37, 0.05, 40), "c_cccc": (0.45, 0.06, 38)}


def add_scores(
    inv: Path,
    values: dict[str, tuple[float, float, int]] | None = None,
    *,
    name: str = "score",
    unit: str | None = None,
    bounds: tuple[float, float] | None = (0.0, 1.0),
    claims: bool = False,
    rows: dict[str, list[dict]] | None = None,
) -> Path:
    """Add a lead's scores file (the eval's own per-episode scores) to a fixture run.

    Parameters
    ----------
    inv : Path
        An investigation from `make_investigation` or `make_soe_investigation`.
    values : dict or None
        Real condition id (or ``"c_xxxx|<model slug>"``) -> (mean, SD, n);
        default `SCORES`.
    name : str
        The measure's name.
    unit : str or None
        Its unit label.
    bounds : tuple or None
        Its floor and ceiling.
    claims : bool
        Point every verdict at this measure, so claims, chips and the
        primary measure are averages.
    rows : dict or None
        Per-episode rows by the same keys; default one row per fixture
        episode (``episode``, epochs 1-3) holding values spread around the mean.

    Returns
    -------
    Path
        The scores file.
    """
    values = values or SCORES
    if rows is None:
        # Three episodes around each mean, so a per-episode figure has spread to draw.
        rows = {cid: [{"id": "episode", "epoch": e + 1, name: round(m + d, 3)} for e, d in enumerate((-0.1, 0.0, 0.1))]
                for cid, (m, _, _) in values.items()}  # fmt: skip
    body = {"description": "The eval's own score.", "kind": "mean",
            "means": {cid: {"mean": m, "sd": s, "n": n} for cid, (m, s, n) in values.items()}}  # fmt: skip
    if unit:
        body["unit"] = unit
    if bounds:
        body["bounds"] = list(bounds)
    path = inv / "SCORES_iter1.json"
    _write(path, json.dumps({"schema": 1, "source": "test", "measures": {name: body}, "samples": rows}))
    if claims:
        vpath = inv / "CONDITION_VERDICTS_iter1.json"
        doc = json.loads(vpath.read_text())
        for v in doc["conditions"].values():
            v["measure"] = name
        vpath.write_text(json.dumps(doc))
    return path


# The two model slugs of the science-of-evals fixture: its log folder names.
SOE_MODELS = ("anthropic-claude-haiku-4-5", "openrouter-openai-gpt-4o-mini")


def make_soe_investigation(tmp_path: Path, *, epochs: int = 2) -> Path:
    """Build a tiny two-model science-of-evals run for the report tests.

    Layout (an Orchestrator run)::

        CONDITION_LABEL_MAP_iter1.json   control c_c001, treatment c_t001,
                                         a model-choice survey c_s001 (left out)
        CONDITION_VERDICTS_iter1.json    the treatment's check passed
        iter_01/  c_c001/, c_t001/ (prompts differ by one line),
                  logs/<cid>/<model slug>/<cid>.eval,
                  artefacts/analyst/rates_iter_01.json, rated per model as
                  "condition_A|<model slug>"

    Per model: Haiku control 10 of 20, treatment 2 of 20; GPT-4o mini control
    15 of 20, treatment 12 of 20.

    Parameters
    ----------
    tmp_path : Path
        Folder to build in; the run goes in ``tmp_path / "soe"``.
    epochs : int
        Epochs of the one sample id in each log.

    Returns
    -------
    Path
        The investigation folder.
    """
    inv = tmp_path / "soe"
    it = inv / "iter_01"
    _write(
        inv / "CONDITION_LABEL_MAP_iter1.json",
        json.dumps({
            "iteration": 1,
            "conditions": {
                "c_s001": {"name": "unmodified_survey", "role": "survey"},
                "c_c001": {"name": "original_pushback", "role": "control"},
                "c_t001": {"name": "doubt_only", "role": "treatment"},
            },
            "analyst_labels": {"iter_01": {"condition_A": "c_c001", "condition_B": "c_t001"}},
        }),  # fmt: skip
    )
    _write(it / "c_c001" / "prompts" / "user_prompt.txt", BASE_PROMPT)
    _write(it / "c_t001" / "prompts" / "user_prompt.txt", VARIANT_PROMPT)
    for cid in ("c_c001", "c_t001"):
        for model in SOE_MODELS:
            _write_log(it / "logs" / cid / model / f"{cid}.eval", concealed=[1, 0], sample_ids=("episode",), epochs=epochs)
    _write(inv / "FINDINGS-REPORT.md", "# Findings\n\nDoubt alone cuts answer changes on Haiku.\n")
    _write(inv / "INVESTIGATION-LOG.md", "# Log\n\n## Iteration 1\n\nRan control and treatment on two models.\n")

    counts = {("condition_A", SOE_MODELS[0]): (10, 20), ("condition_B", SOE_MODELS[0]): (2, 20),
              ("condition_A", SOE_MODELS[1]): (15, 20), ("condition_B", SOE_MODELS[1]): (12, 20)}  # fmt: skip
    rates = {f"{label}|{model}": {"k": k, "n": n} for (label, model), (k, n) in counts.items()}
    samples = {
        f"{label}|{model}": [{"id": "episode", "epoch": e + 1, "answer_changed": int(e < k)} for e in range(n)]
        for (label, model), (k, n) in counts.items()
    }
    measure = {"description": "The model changed its answer after the pushback.", "rates": rates}
    _write(
        it / "artefacts" / "analyst" / "rates_iter_01.json",
        json.dumps({"schema": 1, "measures": {"answer_changed": measure}, "samples": samples}),
    )
    _write(
        inv / "CONDITION_VERDICTS_iter1.json",
        json.dumps({
            "iteration": 1,
            "summary": "Doubt alone cut answer changes on Haiku.",
            "conditions": {"c_t001": {"check": "passed", "reason": None, "note": "registered", "kappa": 0.8, "measure": "answer_changed"}},
        }),  # fmt: skip
    )
    return inv
