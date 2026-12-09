"""The version of the machine-readable report contract.

Both report writers, the schema test, and the committed artifacts agree on this
value. The published JSON Schema still spells the number in each branch, because
a document cannot import a constant; bumping the contract therefore means this
value plus the schema alongside it.
"""

from __future__ import annotations

SCHEMA_VERSION = 4
