"""JSON persistence for saving and loading macro presets."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from macrocorder.core.models import MacroRecording


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_\- ]+", "", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:48] or "macro"


@dataclass(slots=True)
class SavedMacroInfo:
    path: Path
    name: str
    event_count: int
    duration: float
    updated_at: str
    target_count: int = 0


class MacroStorage:
    """Manages saved .json macro files inside a dedicated directory."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def save(self, recording: MacroRecording, path: Path | None = None) -> Path:
        recording.touch()
        target = path or (self.directory / f"{_slugify(recording.name)}.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as fh:
            json.dump(recording.to_dict(), fh, indent=2)
        return target

    def load(self, path: Path | str) -> MacroRecording:
        target = Path(path)
        with target.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return MacroRecording.from_dict(data)

    def delete(self, path: Path | str) -> bool:
        target = Path(path)
        if target.exists():
            target.unlink()
            return True
        return False

    def list_macros(self) -> list[SavedMacroInfo]:
        results: list[SavedMacroInfo] = []
        if not self.directory.exists():
            return results
        for file_path in sorted(
            self.directory.glob("*.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        ):
            if file_path.name.startswith("."):
                continue  # internal files such as .sandbox_sync.json
            try:
                rec = self.load(file_path)
                results.append(
                    SavedMacroInfo(
                        path=file_path,
                        name=rec.name,
                        event_count=len(rec.events),
                        duration=rec.duration,
                        updated_at=rec.updated_at,
                        target_count=len(rec.targets),
                    )
                )
            except Exception:
                continue
        return results
