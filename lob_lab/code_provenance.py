"""Code provenance embedded in every machine-readable report.

A report records *where its numbers came from*: the package version, the
interpreter and platform that ran it, and optionally the source revision. The
reproduction gate in CI excludes the environment fields, because regenerating
on a different machine cannot reproduce the author's Python patch release or
operating-system string; the package version is compared.
"""

from __future__ import annotations

import os
import platform

from ._version import __version__

PACKAGE = "lob-lab"

#: Set this environment variable to record the source revision in a report.
COMMIT_ENV = "LOB_LAB_COMMIT"


def code_provenance() -> dict[str, str | None]:
    """Return the ``code`` block written into every report document.

    ``commit`` is opt-in rather than read from ``git rev-parse HEAD``: a report
    is written before the commit that contains it exists, so auto-detecting the
    revision would make the committed artifact stale the moment it is committed.
    A release process can set ``LOB_LAB_COMMIT`` explicitly when that matters.
    """
    return {
        "package": PACKAGE,
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "commit": os.environ.get(COMMIT_ENV) or None,
    }


def code_label() -> str:
    """Return the short code identity used in Markdown report prose."""
    return f"{PACKAGE} {__version__}"
