"""Local persistence (SQLite by default)."""

from basecognition.storage.sqlite import SQLiteStore, StoreError

__all__ = ["SQLiteStore", "StoreError"]
