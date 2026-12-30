"""Wire framing, protocol errors, handle helpers, and trait-based registry."""

from relay.transport.framing import (
    ERR_ADAPTER_MISMATCH,
    ERR_BAD_TOKEN,
    ERR_CONNECT_TIMEOUT,
    ERR_DUPLICATE_ID,
    ERR_FORMAT_UNSUPPORTED,
    ERR_FRAME_TIMEOUT,
    ERR_FRAME_TOO_LARGE,
    ERR_GPU_DEVICE_LOST,
    ERR_HANDLE_IMPORT,
    ERR_HEARTBEAT_LOST,
    ERR_VERSION_MISMATCH,
    MAX_CONTROL_MSG,
    MAX_INLINE_BYTES,
    PROTOCOL_VERSION_V02,
    PROTOCOL_VERSION_V10,
    FrameChannel,
    FrameDecoder,
    ProtocolError,
    encode_frame,
)
from relay.transport.barcode import (
    BARCODE_BITS,
    BARCODE_ROW_HEIGHT,
    decode_barcode,
    stamp_barcode,
    verify_frame_barcode,
)
from relay.transport.gpu_linux import LinuxDmaBufChannel
from relay.transport.gpu_win32 import (
    Win32SharedSurfaceChannel,
    query_dxgi_primary_adapter_luid,
)
from relay.transport.handles import (
    close_win32_handle,
    duplicate_handle_to_child,
    recv_fds_unix,
    send_fds_unix,
)
from relay.transport.registry import select_transport
from relay.transport.ring import SharedSurfaceDesc, SlotHandle, SlotState, SurfaceRing

__all__ = [
    "MAX_CONTROL_MSG",
    "MAX_INLINE_BYTES",
    "PROTOCOL_VERSION_V02",
    "PROTOCOL_VERSION_V10",
    "ERR_BAD_TOKEN",
    "ERR_VERSION_MISMATCH",
    "ERR_FRAME_TOO_LARGE",
    "ERR_DUPLICATE_ID",
    "ERR_ADAPTER_MISMATCH",
    "ERR_HANDLE_IMPORT",
    "ERR_GPU_DEVICE_LOST",
    "ERR_FORMAT_UNSUPPORTED",
    "ERR_CONNECT_TIMEOUT",
    "ERR_FRAME_TIMEOUT",
    "ERR_HEARTBEAT_LOST",
    "ProtocolError",
    "encode_frame",
    "FrameDecoder",
    "FrameChannel",
    "BARCODE_BITS",
    "BARCODE_ROW_HEIGHT",
    "stamp_barcode",
    "decode_barcode",
    "verify_frame_barcode",
    "Win32SharedSurfaceChannel",
    "query_dxgi_primary_adapter_luid",
    "LinuxDmaBufChannel",
    "send_fds_unix",
    "recv_fds_unix",
    "duplicate_handle_to_child",
    "close_win32_handle",
    "select_transport",
    "SlotState",
    "SlotHandle",
    "SharedSurfaceDesc",
    "SurfaceRing",
]
