"""Pure-NumPy 16-bit binary frame_id barcode stamping and verification (Phase 2 W2.5)."""

from __future__ import annotations

from typing import Any

import numpy as np

BARCODE_BITS = 16
BARCODE_ROW_HEIGHT = 8
MIN_CELL_WIDTH = 8
MIN_BARCODE_WIDTH = BARCODE_BITS * MIN_CELL_WIDTH
MIN_BARCODE_HEIGHT = 2 * BARCODE_ROW_HEIGHT
_BIT_MASK = (1 << BARCODE_BITS) - 1


def _validate_image(img: np.ndarray) -> tuple[int, int]:
    if not isinstance(img, np.ndarray):
        raise TypeError(f"Expected numpy.ndarray image, got {type(img).__name__}")
    if img.ndim != 3 or img.shape[2] < 3:
        raise ValueError(f"Expected image with shape (H, W, C>=3), got {img.shape}")
    height, width = int(img.shape[0]), int(img.shape[1])
    if width < MIN_BARCODE_WIDTH:
        raise ValueError(
            f"Image width {width} is too narrow for {BARCODE_BITS}-bit barcode "
            f"(minimum {MIN_BARCODE_WIDTH} px for >= {MIN_CELL_WIDTH} px cells)"
        )
    if height < MIN_BARCODE_HEIGHT:
        raise ValueError(
            f"Image height {height} is too short for top/bottom {BARCODE_ROW_HEIGHT} px "
            f"barcode strips (minimum {MIN_BARCODE_HEIGHT} px)"
        )
    return height, width


def _cell_bounds(bit_idx: int, width: int) -> tuple[int, int]:
    x0 = (bit_idx * width) // BARCODE_BITS
    x1 = ((bit_idx + 1) * width) // BARCODE_BITS
    return x0, x1


def stamp_barcode(img: np.ndarray, frame_id: int, slot_tag: int = 0) -> None:
    """Stamp a 16-bit MSB-first black/white frame_id stripe into top and bottom strips.

    Both top and bottom strips encode the identical 16-bit ``frame_id & 0xFFFF``
    pattern so vertical flipping preserves the code and mid-frame tearing
    (``top_id != bottom_id``) is immediately detectable.
    """
    if isinstance(frame_id, bool) or not isinstance(frame_id, int):
        raise ValueError(f"frame_id must be an int, got {frame_id!r}")
    if isinstance(slot_tag, bool) or not isinstance(slot_tag, int) or slot_tag < 0:
        raise ValueError(f"slot_tag must be a non-negative int, got {slot_tag!r}")
    height, width = _validate_image(img)
    if img.dtype != np.uint8:
        raise ValueError(f"Expected uint8 image dtype, got {img.dtype}")
    if not img.flags.writeable:
        raise ValueError("Image array must be writeable to stamp barcode")

    masked = frame_id & _BIT_MASK
    has_alpha = img.shape[2] >= 4
    for bit_idx in range(BARCODE_BITS):
        bit = (masked >> (BARCODE_BITS - 1 - bit_idx)) & 1
        val = 255 if bit else 0
        x0, x1 = _cell_bounds(bit_idx, width)
        img[:BARCODE_ROW_HEIGHT, x0:x1, :3] = val
        img[height - BARCODE_ROW_HEIGHT : height, x0:x1, :3] = val
        if has_alpha:
            img[:BARCODE_ROW_HEIGHT, x0:x1, 3] = 255
            img[height - BARCODE_ROW_HEIGHT : height, x0:x1, 3] = 255


def _decode_row(img: np.ndarray, row: int, width: int) -> int:
    value = 0
    for bit_idx in range(BARCODE_BITS):
        x0, x1 = _cell_bounds(bit_idx, width)
        cx = (x0 + x1) // 2
        sample = float(img[row, cx, :3].mean())
        bit = 1 if sample > 127.0 else 0
        value = (value << 1) | bit
    return value


def decode_barcode(img: np.ndarray) -> tuple[int, int]:
    """Decode ``(top_frame_id, bottom_frame_id)`` by sampling each bit cell center."""
    height, width = _validate_image(img)
    top_row = BARCODE_ROW_HEIGHT // 2
    bottom_row = height - BARCODE_ROW_HEIGHT + (BARCODE_ROW_HEIGHT // 2)
    return _decode_row(img, top_row, width), _decode_row(img, bottom_row, width)


def verify_frame_barcode(img: np.ndarray, expected_frame_id: int) -> dict[str, Any]:
    """Verify top/bottom barcode consistency and freshness against ``expected_frame_id``.

    ``expected_frame_id`` is masked to 16 bits (``& 0xFFFF``) to match the
    16-bit stripe width.
    """
    if isinstance(expected_frame_id, bool) or not isinstance(expected_frame_id, int):
        raise ValueError(f"expected_frame_id must be an int, got {expected_frame_id!r}")
    expected_masked = expected_frame_id & _BIT_MASK
    top_id, bottom_id = decode_barcode(img)
    tearing = top_id != bottom_id
    stale = (top_id != expected_masked) or (bottom_id != expected_masked)
    return {
        "top_id": top_id,
        "bottom_id": bottom_id,
        "tearing": tearing,
        "stale": stale,
        "ok": (not tearing) and (not stale),
    }


__all__ = [
    "BARCODE_BITS",
    "BARCODE_ROW_HEIGHT",
    "MIN_CELL_WIDTH",
    "MIN_BARCODE_WIDTH",
    "MIN_BARCODE_HEIGHT",
    "stamp_barcode",
    "decode_barcode",
    "verify_frame_barcode",
]
