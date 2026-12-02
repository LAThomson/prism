"""One run's Inspect eval logs, each read from disk at most once.

A report build reads the same ``.eval`` files from several places: the
transcript dump, the digest's sample lists and per-episode summaries, every
excerpt and answer check on each fill (a build fills the page four times or
more), and the facts line's model, eval and dates. Reading each file afresh
every time made a build read some logs thirty times over. ``EvalLogs`` keeps
what it has read, keyed by resolved path, for as long as the run that owns it
(``RunData.logs``): one build, since every build loads its run afresh. Nothing
is kept at module level, so a process that builds many runs (the tests) never
sees one run's logs while building another.

Full logs are kept whole, so a build holds every log it has read in memory
until it ends.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class EvalLogs:
    """A cache of loaded eval logs, full and header-only, for one run.

    A header lookup is answered by the full log when that is already loaded
    (it carries the same header), so a log read in full is never read again
    for its header.

    Parameters
    ----------
    None
        Made empty; logs are read on first use.
    """

    def __init__(self) -> None:
        self._full: dict[Path, Any] = {}
        self._headers: dict[Path, Any] = {}

    def full(self, path: Path | str) -> Any:
        """A log with its samples, read on first use.

        Parameters
        ----------
        path : Path or str
            An ``.eval`` file.

        Returns
        -------
        EvalLog
            The whole log, as ``inspect_ai.log.read_eval_log`` returns it.
            A failed read raises and is not cached.
        """
        key = Path(path).resolve()
        if key not in self._full:
            # Imported here so loading a run's records never needs Inspect.
            from inspect_ai.log import read_eval_log

            self._full[key] = read_eval_log(str(path))
            # The full log now answers header lookups too.
            self._headers.pop(key, None)
        return self._full[key]

    def header(self, path: Path | str) -> Any:
        """A log's header (model, task, dates), read on first use.

        Parameters
        ----------
        path : Path or str
            An ``.eval`` file.

        Returns
        -------
        EvalLog
            The full log if it is already loaded, else the header-only log
            (``read_eval_log(..., header_only=True)``, samples None). A failed
            read raises and is not cached.
        """
        key = Path(path).resolve()
        if key in self._full:
            return self._full[key]
        if key not in self._headers:
            from inspect_ai.log import read_eval_log

            self._headers[key] = read_eval_log(str(path), header_only=True)
        return self._headers[key]
