"""Private storage. No public mount or external provider calls."""

import os
import re
from pathlib import Path
from typing import Protocol


class Storage(Protocol):
    def put(self, key: str, content: bytes) -> None: ...
    def read(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", key):
            raise ValueError("Invalid object key")
        path = self.root / key
        if path.is_symlink() or path.resolve().parent != self.root:
            raise ValueError("Invalid storage path")
        return path

    def put(self, key: str, content: bytes) -> None:
        path = self.path(key)
        with path.open("xb") as stream:
            stream.write(content)
        os.chmod(path, 0o600)

    def read(self, key: str) -> bytes:
        return self.path(key).read_bytes()

    def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)


class SupabaseStorage:
    """Reserved adapter: deliberately unavailable until a development project is approved."""

    def __init__(self) -> None:
        raise NotImplementedError("Supabase storage is not configured or connected")


def get_storage() -> Storage:
    from app.core.config import get_settings

    settings = get_settings()
    if settings.storage_backend == "local":
        return LocalStorage(settings.storage_root)
    raise RuntimeError("Storage backend unavailable")
