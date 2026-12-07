"""Locate the bundled Chrome extension files."""

from pathlib import Path


def extension_directory() -> Path:
    """Return the extension folder, packaged in a wheel or at the source root."""
    packaged = Path(__file__).resolve().parents[1] / "extension"
    if packaged.is_dir():
        return packaged
    return Path(__file__).resolve().parents[3] / "extension"
