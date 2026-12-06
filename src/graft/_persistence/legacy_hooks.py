"""Narrow, call-time legacy bindings; never import workflow modules here."""
from collections.abc import Callable
from typing import Any, Protocol


class LegacyDatabaseAPI(Protocol):
    def open_sqlite(self, path: Any) -> Any: ...
    def db_connect(self, path: Any) -> Any: ...
    def canonicalize_smiles(self, smiles: str) -> str: ...
    def find_iteration_for_state(self, stage: str, path: Any) -> int | None: ...
    def set_compound_state(self, *args: Any, **kwargs: Any) -> Any: ...
    def create_sqlite_schema(self, conn: Any) -> None: ...


class LegacyDatabaseHooks:
    """Resolve current callbacks per operation, preserving existing overrides."""
    def __init__(self, resolve: Callable[[], LegacyDatabaseAPI]):
        self._resolve=resolve

    def open_sqlite(self, path):
        return self._resolve().open_sqlite(path)

    def db_connect(self, path):
        return self._resolve().db_connect(path)

    def canonicalize_smiles(self, smiles):
        return self._resolve().canonicalize_smiles(smiles)

    def find_iteration_for_state(self, stage, path):
        return self._resolve().find_iteration_for_state(stage,path)

    def set_compound_state(self, *args, **kwargs):
        return self._resolve().set_compound_state(*args,**kwargs)

    def create_sqlite_schema(self, conn):
        return self._resolve().create_sqlite_schema(conn)


def legacy_hooks(api):
    """Accept a facade loaded before this release without mutating that module."""
    current=getattr(api,'_legacy_hooks',None)
    return current if current is not None else LegacyDatabaseHooks(lambda:api._core)
