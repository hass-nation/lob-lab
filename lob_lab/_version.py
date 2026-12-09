"""Package version, kept in one module so report writers can import it.

``pyproject.toml`` carries the same value; ``tests/test_report_schemas.py``
asserts the two agree, so a release bump cannot update one and forget the other.
"""

from __future__ import annotations

__version__ = "0.8.0"
