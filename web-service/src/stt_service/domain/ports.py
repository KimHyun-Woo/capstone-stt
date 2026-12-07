from pathlib import Path
from typing import Protocol

from .models import MediaInspection


class MediaInspector(Protocol):
    def inspect(self, path: Path, extension: str) -> MediaInspection: ...
