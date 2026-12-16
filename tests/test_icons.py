"""Official icon packing: .ico header/directory layout and PNG frame sizes."""

from __future__ import annotations

import struct

from macrocorder.ui.icons import ICO_SIZES, build_ico_bytes


def test_build_ico_bytes_directory_layout() -> None:
    frames = [(16, b"\x89PNG-a"), (256, b"\x89PNG-bbbb")]
    data = build_ico_bytes(frames)
    assert struct.unpack("<HHH", data[:6]) == (0, 1, 2)
    e1 = struct.unpack("<BBBBHHII", data[6:22])
    e2 = struct.unpack("<BBBBHHII", data[22:38])
    assert e1 == (16, 16, 0, 0, 1, 32, 6, 38)
    assert e2 == (0, 0, 0, 0, 1, 32, 9, 44)  # 256 px is stored as 0
    assert data[38:44] == b"\x89PNG-a" and data[44:] == b"\x89PNG-bbbb"


def test_official_ico_sizes() -> None:
    assert ICO_SIZES == (16, 24, 32, 48, 64, 128, 256)
