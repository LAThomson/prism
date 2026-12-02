"""One run's Inspect eval logs, each read from disk at most once while memory allows.

A report build reads the same ``.eval`` files from several places: the
transcript dump, the digest's sample lists and per-episode summaries, every
excerpt and answer check on each fill (a build fills the page four times or
more), and the facts line's model, eval and dates. Reading each file afresh
every time made a build read some logs thirty times over. ``EvalLogs`` keeps
what it has read, keyed by resolved path, for as long as the run that owns it
(``RunData.logs``): one build, since every build loads its run afresh. Nothing
is kept at module level, so a process that builds many runs (the tests) never
sees one run's logs while building another.

A loaded log takes about twenty times its file's size in memory (``.eval``
files are zip-compressed), so full logs are kept only up to a budget counted
in file bytes, ``MAX_LOG_BYTES``. Past it, the least recently used log is
dropped and read again if asked for. A run whose logs fit (every demo run so
far: 44 MB for the largest) reads each log once; a run of long agent
transcripts re-reads only the logs that no longer fit, instead of needing
tens of GB.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any

# File bytes of full logs kept at once: about 6 GB once loaded
MAX_LOG_BYTES = 300 * 2**20


class EvalLogs:
    """A cache of loaded eval logs, full and header-only, for one run.

    A header lookup is answered by the full log when that is already loaded
    (it carries the same header), so a log read in full is never read again
    for its header while it is kept. Full logs are kept in order of last
    use with their file sizes, and the least recently used are dropped while
    the kept files exceed ``max_bytes``. The log just read is always kept,
    even one larger than the budget on its own, since its caller is about to
    use it. Header-only logs are small and are all kept.

    Parameters
    ----------
    max_bytes : int
        Budget for the full logs kept, in file bytes (default
        ``MAX_LOG_BYTES``).
    """

    def __init__(self, max_bytes: int = MAX_LOG_BYTES) -> None:
        self.max_bytes = max_bytes
        self._full: OrderedDict[Path, Any] = OrderedDict()  # least recently used first
        self._sizes: dict[Path, int] = {}  # file bytes of each kept full log
        self._headers: dict[Path, Any] = {}

    def full(self, path: Path | str) -> Any:
        """A log with its samples, read on first use (or again once dropped).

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
        if key in self._full:
            self._full.move_to_end(key)  # now the most recently used
            return self._full[key]
        # Imported here so loading a run's records never needs Inspect.
        from inspect_ai.log import read_eval_log

        log = read_eval_log(str(path))
        self._full[key] = log
        self._sizes[key] = key.stat().st_size
        # The full log now answers header lookups too.
        self._headers.pop(key, None)
        self._evict()
        return log

    def header(self, path: Path | str) -> Any:
        """A log's header (model, task, dates), read on first use.

        Parameters
        ----------
        path : Path or str
            An ``.eval`` file.

        Returns
        -------
        EvalLog
            The full log if it is kept, else the header-only log
            (``read_eval_log(..., header_only=True)``, samples None). A failed
            read raises and is not cached.
        """
        key = Path(path).resolve()
        if key in self._full:
            self._full.move_to_end(key)
            return self._full[key]
        if key not in self._headers:
            from inspect_ai.log import read_eval_log

            self._headers[key] = read_eval_log(str(path), header_only=True)
        return self._headers[key]

    def _evict(self) -> None:
        """Drop the least recently used full logs while the kept files exceed the budget.

        Returns
        -------
        None
            The newest log is never dropped, so at least one is always kept.
        """
        while len(self._full) > 1 and sum(self._sizes.values()) > self.max_bytes:
            old, _ = self._full.popitem(last=False)
            del self._sizes[old]
