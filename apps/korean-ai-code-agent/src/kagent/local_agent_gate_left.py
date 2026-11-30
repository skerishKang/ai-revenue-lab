"""The owner took a job out of its PC's line while the job waited for its turn (#9124).

A job that has been claimed but is still waiting behind earlier commands on the same PC no
longer gives up by itself after a fixed time. The owner decides: keep waiting (the default),
or stop it. A stop read while waiting leaves the line with this exception, and the executor
answers the dispatch as cancelled without ever running it. Kept in a module of its own so the
service copy of the executor (run with ``python -m``) and the one the concurrency module
imports raise and catch the very same class.
"""
from __future__ import annotations


class GateLeft(Exception):
    """This claim was stopped by its owner before its turn came."""
