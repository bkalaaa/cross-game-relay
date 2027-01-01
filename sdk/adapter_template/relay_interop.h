/* Relay Adapter Protocol 1.0: constants and plain structures for native code.
 *
 * C99 or C++11, no dependencies. Copy it into your engine plugin. Only an adapter that offers the transport
 * "gpu_win32_nt" needs the structures; the limits and error codes are of use to every native adapter.
 * docs/protocol-v1.0.md of the Relay repository describes the messages. All structures have a fixed layout
 * without hidden padding, so they can be passed from managed code.
 *
 * Order of work for one requested frame (frame_req with surface_id and surface_slot):
 *   1. let the GPU queue wait for wait_value of this slot (not the CPU),
 *   2. draw or copy into the slot's texture,
 *   3. let the queue signal signal_value, and submit (flush) everything,
 *   4. only then send frame_resp with surface_slot and fence_value = signal_value.
 *
 * Shared depth (capability "depth_shared"): a second surface_init with plane "depth" describes one more
 * texture per slot. Write it in step 2, before the one signal of step 3. It has no fence of its own.
 */
#ifndef RELAY_INTEROP_H
#define RELAY_INTEROP_H

#include <stdint.h>

#define RELAY_PROTOCOL_VERSION "1.0.0"

#define RELAY_MAX_CONTROL_MSG 1048576u  /* bytes of one JSON body */
#define RELAY_MAX_INLINE_BYTES 67108864u /* bytes of all inline planes of one message */

/* Error codes of "error", and of "hello_ack" with accepted = false. */
#define RELAY_ERR_BAD_TOKEN 1001
#define RELAY_ERR_VERSION_MISMATCH 1002
#define RELAY_ERR_FRAME_TOO_LARGE 1003
#define RELAY_ERR_DUPLICATE_ID 1004
#define RELAY_ERR_ADAPTER_MISMATCH 2001
#define RELAY_ERR_HANDLE_IMPORT 2002
#define RELAY_ERR_GPU_DEVICE_LOST 2003
#define RELAY_ERR_FORMAT_UNSUPPORTED 2004
#define RELAY_ERR_INVALID_PORTAL 3001
#define RELAY_ERR_CLIP_DEGENERATE 3002
#define RELAY_ERR_CONNECT_TIMEOUT 4001
#define RELAY_ERR_FRAME_TIMEOUT 4002
#define RELAY_ERR_HEARTBEAT_LOST 4003
#define RELAY_ERR_HANDOFF_NACK 5001
#define RELAY_ERR_RESERVATION_EXPIRED 5002
#define RELAY_ERR_INPUT_EPOCH_STALE 5003

/* More slots than any host of protocol 1.0 sends. Refuse a surface_init with more. */
#define RELAY_MAX_SLOTS 8u

/* One texture of the ring: surface_init.slots[i]. */
typedef struct relay_surface_slot {
    uint64_t handle;       /* NT handle, already valid in this process. Close it after the import. */
    uint64_t offset_bytes;
    uint32_t slot;         /* the number that frame_req.surface_slot refers to */
    uint32_t stride_bytes;
} relay_surface_slot;

/* surface_init: a ring of R8G8B8A8_UNORM textures with sRGB-encoded colours, and the fence they share.
 * With plane "depth" the textures are R32_SFLOAT, with the distance along the direction of view in metres,
 * and fence_handle is 0: the slots, the size and the fence are those of the colour ring. */
typedef struct relay_surface {
    uint64_t allocation_size_bytes;
    uint64_t fence_handle; /* NT handle of a shared D3D12 fence. Close it after the import. */
    int32_t adapter_luid_high;
    uint32_t adapter_luid_low;
    uint32_t width;
    uint32_t height;
    uint32_t bottom_left;  /* 1 if row 0 is the bottom of the picture (origin "bottom_left") */
    uint32_t slot_count;
    relay_surface_slot slots[RELAY_MAX_SLOTS];
} relay_surface;

/* What a render thread needs to answer one frame_req. */
typedef struct relay_gpu_frame {
    uint64_t frame_id;
    uint64_t wait_value;   /* last slot_release.release_fence_value of this slot, 0 if it was never released */
    uint64_t signal_value; /* from relay_next_fence_value() */
    uint32_t slot;
    uint32_t write_depth;  /* 1 if frame_req has depth_surface_id: write the slot's depth texture too */
} relay_gpu_frame;

/* Fails to compile if a compiler lays a structure out in another way. */
typedef char relay_check_slot_size[sizeof(relay_surface_slot) == 24 ? 1 : -1];
typedef char relay_check_surface_size[sizeof(relay_surface) == 40 + 24 * RELAY_MAX_SLOTS ? 1 : -1];
typedef char relay_check_frame_size[sizeof(relay_gpu_frame) == 32 ? 1 : -1];

/* The value to signal after drawing. Adapters signal odd values and the host signals even ones, and the
 * fence only ever rises. last_signal is the adapter's own last value, last_release the highest
 * release_fence_value of any slot; 0 at the start. */
static inline uint64_t relay_next_fence_value(uint64_t last_signal, uint64_t last_release) {
    uint64_t last = last_signal > last_release ? last_signal : last_release;
    return last + 1u + (last & 1u);
}

/* Metres along the direction of view for a value d of a depth buffer with range 0 to 1. reversed is 1 if
 * the near plane is at 1. d = 1 (or 0 if reversed), where nothing was drawn, gives far_m. The same formula
 * belongs in the shader that fills the shared depth texture. */
static inline float relay_linear_depth(float d, float near_m, float far_m, int reversed) {
    float t = reversed ? d : 1.0f - d;
    return near_m * far_m / (near_m + t * (far_m - near_m));
}

/* Read count hex digits. Returns 0 if one of them is none. */
static inline int relay_parse_hex(const char *text, int count, uint64_t *out) {
    uint64_t value = 0;
    int i;
    for (i = 0; i < count; i++) {
        char c = text[i];
        uint64_t digit;
        if (c >= '0' && c <= '9') digit = (uint64_t)(c - '0');
        else if (c >= 'a' && c <= 'f') digit = (uint64_t)(c - 'a') + 10u;
        else if (c >= 'A' && c <= 'F') digit = (uint64_t)(c - 'A') + 10u;
        else return 0;
        value = value * 16u + digit;
    }
    *out = value;
    return 1;
}

/* Read a handle such as "0x00001A2C". Returns 0 if the text is no handle. */
static inline int relay_parse_handle(const char *text, uint64_t *out) {
    int count = 0;
    if (text[0] != '0' || text[1] != 'x') return 0;
    while (count < 17 && text[2 + count] != '\0') count++;
    return count >= 1 && count <= 16 && relay_parse_hex(text + 2, count, out);
}

/* Read or write an adapter LUID, "0x<high, 8 digits>_0x<low, 8 digits>" as in hello and surface_init. */
static inline int relay_parse_luid(const char *text, int32_t *high, uint32_t *low) {
    uint64_t h = 0, l = 0;
    int i;
    for (i = 0; i < 21; i++) {
        if (text[i] == '\0') return 0;
    }
    if (text[0] != '0' || text[1] != 'x' || text[10] != '_' || text[11] != '0' || text[12] != 'x') return 0;
    if (text[21] != '\0' || !relay_parse_hex(text + 2, 8, &h) || !relay_parse_hex(text + 13, 8, &l)) return 0;
    *high = (int32_t)(uint32_t)h;
    *low = (uint32_t)l;
    return 1;
}

static inline void relay_format_luid(int32_t high, uint32_t low, char out[22]) {
    static const char digits[] = "0123456789abcdef";
    uint32_t parts[2];
    int p, i;
    parts[0] = (uint32_t)high;
    parts[1] = low;
    for (p = 0; p < 2; p++) {
        char *at = out + p * 11;
        at[0] = '0';
        at[1] = 'x';
        for (i = 0; i < 8; i++) at[2 + i] = digits[(parts[p] >> (28 - 4 * i)) & 15u];
    }
    out[10] = '_';
    out[21] = '\0';
}

#endif /* RELAY_INTEROP_H */
