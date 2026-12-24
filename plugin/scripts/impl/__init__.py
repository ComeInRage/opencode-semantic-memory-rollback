"""opencode-semantic-memory-rollback: rollback/redo of persistent memory.

Shared implementation modules used by the CLI scripts in ``plugin/scripts``.
The package lives outside the product (opencode-semantic-memory). It talks to
the product only through its public classes (VectorStorage, EmbeddingEngine)
and through the SQLite tables created by ``scripts/install_deltas.py``.
"""

from .deltas import SCHEMA_VERSION

__all__ = ["SCHEMA_VERSION"]
