// Pure C++17 Godot 4.x GDExtension for Relay Phase 2 Step 2B D3D12 shared-ring interop.
// Zero external dependencies (no godot-cpp): compiles directly against the header dumped by
// `Godot_v4.8-stable_win64.exe --headless --dump-gdextension-interface`.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <d3d12.h>
#include <dxgi.h>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <new>
#include <string>
#include <vector>

#include "gdextension_interface.h"

namespace {

// What world.gd may expect of this build. Raise it with every method that is added or changed, and the
// script's MIN_DEPTH_INTEROP_VERSION or a new constant like it with what needs that method. A build
// from before this constant has no get_interop_version() and counts as version 1.
//   2: open_depth_ring, copy_frame_and_signal
constexpr int64_t kInteropVersion = 2;

constexpr uint32_t kAllocCount = 3;
constexpr DWORD kInternalFenceTimeoutMs = 2000;
constexpr DWORD kCloseRingWaitTimeoutMs = 500;
constexpr UINT64 kDeviceRemovedFenceValue = 0xFFFFFFFFFFFFFFFFULL;

// Godot 4.x Variant/String/StringName ABI storage buffers (generously aligned for x64).
struct OpaqueString {
    alignas(8) uint8_t bytes[16] = {};
};

struct OpaqueStringName {
    alignas(8) uint8_t bytes[16] = {};
};

struct OpaqueVariant {
    alignas(16) uint8_t bytes[64] = {};
};

struct GodotApi {
    GDExtensionClassLibraryPtr library = nullptr;

    GDExtensionInterfaceGetVariantFromTypeConstructor get_variant_from_type = nullptr;
    GDExtensionInterfaceGetVariantToTypeConstructor get_variant_to_type = nullptr;
    GDExtensionInterfaceVariantGetPtrConstructor variant_get_ptr_constructor = nullptr;
    GDExtensionInterfaceVariantGetPtrDestructor variant_get_ptr_destructor = nullptr;
    GDExtensionInterfaceVariantNewNil variant_new_nil = nullptr;
    GDExtensionInterfaceVariantDestroy variant_destroy = nullptr;
    GDExtensionInterfaceVariantCall variant_call = nullptr;
    GDExtensionInterfaceVariantGetType variant_get_type = nullptr;

    GDExtensionInterfaceStringNewWithUtf8Chars string_new_utf8 = nullptr;
    GDExtensionInterfaceStringNameNewWithUtf8Chars string_name_new_utf8 = nullptr;

    GDExtensionInterfaceObjectDestroy object_destroy = nullptr;
    GDExtensionInterfaceObjectSetInstance object_set_instance = nullptr;
    GDExtensionInterfaceObjectSetInstanceBinding object_set_instance_binding = nullptr;

    GDExtensionInterfaceClassdbConstructObject2 construct_object2 = nullptr;
    GDExtensionInterfaceClassdbConstructObject3 construct_object3 = nullptr;
    GDExtensionInterfaceClassdbRegisterExtensionClass4 register_class4 = nullptr;
    GDExtensionInterfaceClassdbRegisterExtensionClass6 register_class6 = nullptr;
    GDExtensionInterfaceClassdbRegisterExtensionClassMethod register_method = nullptr;
    GDExtensionInterfaceClassdbUnregisterExtensionClass unregister_class = nullptr;

    GDExtensionInterfacePrintError print_error = nullptr;

    GDExtensionVariantFromTypeConstructorFunc from_bool = nullptr;
    GDExtensionVariantFromTypeConstructorFunc from_int = nullptr;
    GDExtensionVariantFromTypeConstructorFunc from_string = nullptr;
    GDExtensionVariantFromTypeConstructorFunc from_packed_i64 = nullptr;

    GDExtensionTypeFromVariantConstructorFunc to_int = nullptr;
    GDExtensionTypeFromVariantConstructorFunc to_packed_i64 = nullptr;

    GDExtensionPtrConstructor packed_i64_ctor = nullptr;
    GDExtensionPtrDestructor packed_i64_dtor = nullptr;
    GDExtensionPtrDestructor string_dtor = nullptr;
    GDExtensionPtrDestructor string_name_dtor = nullptr;

    bool use_class6 = false;
    bool initialized = false;
};

GodotApi g_api;
OpaqueStringName g_class_name;
OpaqueStringName g_parent_name;
bool g_class_registered = false;

template <typename Fn>
bool load_proc(GDExtensionInterfaceGetProcAddress getter, const char *name, Fn &out, bool required = true) {
    out = reinterpret_cast<Fn>(getter(name));
    if (required && out == nullptr) {
        return false;
    }
    return true;
}

void log_error(const char *msg) {
    if (g_api.print_error != nullptr) {
        g_api.print_error(msg, "RelayD3D12Interop", __FILE__, __LINE__, 0);
    }
}

std::string format_hresult(const char *op, HRESULT hr) {
    char buf[256] = {};
    std::snprintf(buf, sizeof(buf), "%s failed: HRESULT 0x%08lX", op, static_cast<unsigned long>(hr));
    return std::string(buf);
}

std::string format_win32_error(const char *op, DWORD code) {
    char buf[256] = {};
    std::snprintf(
        buf,
        sizeof(buf),
        "%s failed: Win32 error %lu (0x%08lX)",
        op,
        static_cast<unsigned long>(code),
        static_cast<unsigned long>(code)
    );
    return std::string(buf);
}

std::string format_luid(const LUID &luid) {
    char buf[64] = {};
    std::snprintf(
        buf,
        sizeof(buf),
        "0x%08x_0x%08x",
        static_cast<unsigned int>(static_cast<uint32_t>(luid.HighPart)),
        static_cast<unsigned int>(static_cast<uint32_t>(luid.LowPart))
    );
    return std::string(buf);
}

bool is_valid_handle(HANDLE h) {
    return h != nullptr && h != INVALID_HANDLE_VALUE;
}

bool is_rgba8_unorm_family(DXGI_FORMAT fmt) {
    return fmt == DXGI_FORMAT_R8G8B8A8_TYPELESS ||
        fmt == DXGI_FORMAT_R8G8B8A8_UNORM ||
        fmt == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
}

bool is_copy_compatible_format(DXGI_FORMAT src_fmt, DXGI_FORMAT dst_fmt) {
    // CopyTextureRegion copies raw bytes between members of one typeless group. Godot's D3D12
    // driver creates every RGBA8 render target as R8G8B8A8_TYPELESS; the bytes in it are already
    // sRGB-encoded, so the R8G8B8A8_UNORM ring contract is unchanged. Other formats (including
    // the SNORM/UINT/SINT members of this group) would be reinterpreted and are rejected.
    return is_rgba8_unorm_family(src_fmt) && is_rgba8_unorm_family(dst_fmt);
}

void make_string(OpaqueString &out, const char *utf8) {
    std::memset(out.bytes, 0, sizeof(out.bytes));
    g_api.string_new_utf8(out.bytes, utf8 != nullptr ? utf8 : "");
}

void destroy_string(OpaqueString &s) {
    if (g_api.string_dtor != nullptr) {
        g_api.string_dtor(s.bytes);
    }
}

void make_string_name(OpaqueStringName &out, const char *utf8) {
    std::memset(out.bytes, 0, sizeof(out.bytes));
    g_api.string_name_new_utf8(out.bytes, utf8 != nullptr ? utf8 : "");
}

void destroy_string_name(OpaqueStringName &sn) {
    if (g_api.string_name_dtor != nullptr) {
        g_api.string_name_dtor(sn.bytes);
    }
}

void variant_set_bool(GDExtensionVariantPtr dst, bool val) {
    GDExtensionBool b = val ? 1 : 0;
    g_api.from_bool(dst, &b);
}

void variant_set_int(GDExtensionVariantPtr dst, int64_t val) {
    GDExtensionInt v = static_cast<GDExtensionInt>(val);
    g_api.from_int(dst, &v);
}

void variant_set_string(GDExtensionVariantPtr dst, const std::string &val) {
    OpaqueString tmp;
    make_string(tmp, val.c_str());
    g_api.from_string(dst, tmp.bytes);
    destroy_string(tmp);
}

bool variant_get_int(GDExtensionConstVariantPtr src, int64_t &out) {
    if (g_api.variant_get_type(src) != GDEXTENSION_VARIANT_TYPE_INT) {
        return false;
    }
    GDExtensionInt v = 0;
    g_api.to_int(&v, const_cast<GDExtensionVariantPtr>(src));
    out = static_cast<int64_t>(v);
    return true;
}

bool ascii_iequals(const char *a, const char *b) {
    while (*a != '\0' && *b != '\0') {
        char ca = *a++;
        char cb = *b++;
        if (ca >= 'A' && ca <= 'Z') ca = static_cast<char>(ca - 'A' + 'a');
        if (cb >= 'A' && cb <= 'Z') cb = static_cast<char>(cb - 'A' + 'a');
        if (ca != cb) {
            return false;
        }
    }
    return *a == '\0' && *b == '\0';
}

bool resolve_src_state(D3D12_RESOURCE_STATES &out_state) {
    char buf[64] = {};
    const DWORD len = GetEnvironmentVariableA("RELAY_GODOT_SRC_STATE", buf, static_cast<DWORD>(sizeof(buf)));
    if (len == 0 || len >= sizeof(buf) || ascii_iequals(buf, "psr")) {
        out_state = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        return true;
    }
    if (ascii_iequals(buf, "rt")) {
        out_state = D3D12_RESOURCE_STATE_RENDER_TARGET;
        return true;
    }
    if (ascii_iequals(buf, "common")) {
        out_state = D3D12_RESOURCE_STATE_COMMON;
        return true;
    }
    if (ascii_iequals(buf, "generic_read")) {
        out_state = D3D12_RESOURCE_STATE_GENERIC_READ;
        return true;
    }
    if (ascii_iequals(buf, "none")) {
        out_state = D3D12_RESOURCE_STATE_COMMON;
        return false;
    }
    out_state = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
    return true;
}

// Enhanced-barrier layout equivalent to each state resolve_src_state() can return.
D3D12_BARRIER_LAYOUT to_barrier_layout(D3D12_RESOURCE_STATES state) {
    switch (state) {
        case D3D12_RESOURCE_STATE_COMMON:
            return D3D12_BARRIER_LAYOUT_COMMON;
        case D3D12_RESOURCE_STATE_RENDER_TARGET:
            return D3D12_BARRIER_LAYOUT_RENDER_TARGET;
        case D3D12_RESOURCE_STATE_GENERIC_READ:
            return D3D12_BARRIER_LAYOUT_GENERIC_READ;
        default:
            return D3D12_BARRIER_LAYOUT_SHADER_RESOURCE;
    }
}

bool read_packed_i64_variant(GDExtensionConstVariantPtr src, std::vector<int64_t> &out) {
    out.clear();
    if (g_api.variant_get_type(src) != GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY) {
        return false;
    }
    OpaqueVariant arr_copy;
    std::memset(arr_copy.bytes, 0, sizeof(arr_copy.bytes));
    alignas(16) uint8_t packed_buf[64] = {};
    g_api.to_packed_i64(packed_buf, const_cast<GDExtensionVariantPtr>(src));
    g_api.from_packed_i64(arr_copy.bytes, packed_buf);
    g_api.packed_i64_dtor(packed_buf);

    OpaqueStringName m_size;
    OpaqueStringName m_get;
    make_string_name(m_size, "size");
    make_string_name(m_get, "get");

    OpaqueVariant size_ret;
    std::memset(size_ret.bytes, 0, sizeof(size_ret.bytes));
    GDExtensionCallError err = {};
    g_api.variant_call(arr_copy.bytes, m_size.bytes, nullptr, 0, size_ret.bytes, &err);
    int64_t count = 0;
    bool ok = (err.error == GDEXTENSION_CALL_OK && variant_get_int(size_ret.bytes, count) && count >= 0);
    g_api.variant_destroy(size_ret.bytes);

    if (ok) {
        out.reserve(static_cast<size_t>(count));
        for (int64_t i = 0; i < count; ++i) {
            OpaqueVariant idx_var;
            OpaqueVariant elem_ret;
            std::memset(idx_var.bytes, 0, sizeof(idx_var.bytes));
            std::memset(elem_ret.bytes, 0, sizeof(elem_ret.bytes));
            variant_set_int(idx_var.bytes, i);
            const GDExtensionConstVariantPtr call_args[1] = {idx_var.bytes};
            err = {};
            g_api.variant_call(arr_copy.bytes, m_get.bytes, call_args, 1, elem_ret.bytes, &err);
            int64_t val = 0;
            const bool elem_ok = (err.error == GDEXTENSION_CALL_OK && variant_get_int(elem_ret.bytes, val));
            g_api.variant_destroy(idx_var.bytes);
            g_api.variant_destroy(elem_ret.bytes);
            if (!elem_ok) {
                ok = false;
                break;
            }
            out.push_back(val);
        }
    }

    destroy_string_name(m_size);
    destroy_string_name(m_get);
    g_api.variant_destroy(arr_copy.bytes);
    if (!ok) {
        out.clear();
    }
    return ok;
}

void write_packed_i64_variant(GDExtensionVariantPtr dst, const std::vector<int64_t> &values) {
    alignas(16) uint8_t packed_buf[64] = {};
    g_api.packed_i64_ctor(packed_buf, nullptr);
    if (values.empty()) {
        g_api.from_packed_i64(dst, packed_buf);
        g_api.packed_i64_dtor(packed_buf);
        return;
    }

    OpaqueVariant tmp_var;
    std::memset(tmp_var.bytes, 0, sizeof(tmp_var.bytes));
    g_api.from_packed_i64(tmp_var.bytes, packed_buf);
    g_api.packed_i64_dtor(packed_buf);

    OpaqueStringName m_append;
    make_string_name(m_append, "append");
    for (int64_t v : values) {
        OpaqueVariant elem_var;
        OpaqueVariant call_ret;
        std::memset(elem_var.bytes, 0, sizeof(elem_var.bytes));
        std::memset(call_ret.bytes, 0, sizeof(call_ret.bytes));
        variant_set_int(elem_var.bytes, v);
        const GDExtensionConstVariantPtr call_args[1] = {elem_var.bytes};
        GDExtensionCallError err = {};
        g_api.variant_call(tmp_var.bytes, m_append.bytes, call_args, 1, call_ret.bytes, &err);
        g_api.variant_destroy(elem_var.bytes);
        g_api.variant_destroy(call_ret.bytes);
    }
    destroy_string_name(m_append);

    alignas(16) uint8_t out_packed[64] = {};
    g_api.to_packed_i64(out_packed, tmp_var.bytes);
    g_api.from_packed_i64(dst, out_packed);
    g_api.packed_i64_dtor(out_packed);
    g_api.variant_destroy(tmp_var.bytes);
}

void assign_ptrcall_string(GDExtensionTypePtr r_ret, const std::string &val) {
    if (g_api.string_dtor != nullptr) {
        g_api.string_dtor(r_ret);
    }
    g_api.string_new_utf8(r_ret, val.c_str());
}

void assign_ptrcall_packed_i64(GDExtensionTypePtr r_ret, const std::vector<int64_t> &values) {
    OpaqueVariant arr_var;
    std::memset(arr_var.bytes, 0, sizeof(arr_var.bytes));
    write_packed_i64_variant(arr_var.bytes, values);
    if (g_api.packed_i64_dtor != nullptr) {
        g_api.packed_i64_dtor(r_ret);
    }
    g_api.to_packed_i64(r_ret, arr_var.bytes);
    g_api.variant_destroy(arr_var.bytes);
}

class RelayD3D12Interop {
public:
    GDExtensionObjectPtr owner = nullptr;

    RelayD3D12Interop() = default;

    ~RelayD3D12Interop() {
        cleanup_all();
    }

    bool init_from_device(int64_t device_ptr, int64_t queue_ptr) {
        cleanup_all();
        last_error_.clear();

        if (device_ptr == 0 || queue_ptr == 0) {
            last_error_ = "init_from_device requires non-null device_ptr and queue_ptr";
            return false;
        }

        auto *raw_device = reinterpret_cast<IUnknown *>(static_cast<uintptr_t>(device_ptr));
        auto *raw_queue = reinterpret_cast<IUnknown *>(static_cast<uintptr_t>(queue_ptr));

        ID3D12Device *dev = nullptr;
        HRESULT hr = raw_device->QueryInterface(IID_PPV_ARGS(&dev));
        if (FAILED(hr) || dev == nullptr) {
            last_error_ = format_hresult("QueryInterface(ID3D12Device)", hr);
            return false;
        }

        ID3D12CommandQueue *q = nullptr;
        hr = raw_queue->QueryInterface(IID_PPV_ARGS(&q));
        if (FAILED(hr) || q == nullptr) {
            dev->Release();
            last_error_ = format_hresult("QueryInterface(ID3D12CommandQueue)", hr);
            return false;
        }

        device_ = dev;
        queue_ = q;
        adapter_luid_ = format_luid(device_->GetAdapterLuid());

        for (uint32_t i = 0; i < kAllocCount; ++i) {
            hr = device_->CreateCommandAllocator(
                D3D12_COMMAND_LIST_TYPE_DIRECT,
                IID_PPV_ARGS(&cmd_allocs_[i])
            );
            if (FAILED(hr) || cmd_allocs_[i] == nullptr) {
                last_error_ = format_hresult("CreateCommandAllocator", hr);
                cleanup_all();
                return false;
            }
            alloc_fence_[i] = 0;
        }

        hr = device_->CreateCommandList(
            0,
            D3D12_COMMAND_LIST_TYPE_DIRECT,
            cmd_allocs_[0],
            nullptr,
            IID_PPV_ARGS(&cmd_list_)
        );
        if (FAILED(hr) || cmd_list_ == nullptr) {
            last_error_ = format_hresult("CreateCommandList", hr);
            cleanup_all();
            return false;
        }
        hr = cmd_list_->Close();
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandList::Close (init)", hr);
            cleanup_all();
            return false;
        }

        // Same query as Godot's D3D12 driver, which uses only enhanced barriers when it succeeds.
        // A texture with an enhanced layout must not be referenced by a legacy ResourceBarrier, so
        // the source copy has to follow the same barrier model.
        D3D12_FEATURE_DATA_D3D12_OPTIONS12 options12 = {};
        hr = device_->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS12, &options12, sizeof(options12));
        if (SUCCEEDED(hr) && options12.EnhancedBarriersSupported) {
            hr = cmd_list_->QueryInterface(IID_PPV_ARGS(&cmd_list7_));
            if (FAILED(hr) || cmd_list7_ == nullptr) {
                last_error_ = format_hresult("QueryInterface(ID3D12GraphicsCommandList7)", hr);
                cleanup_all();
                return false;
            }
        }

        hr = device_->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&internal_fence_));
        if (FAILED(hr) || internal_fence_ == nullptr) {
            last_error_ = format_hresult("CreateFence (internal)", hr);
            cleanup_all();
            return false;
        }

        internal_fence_event_ = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        if (!is_valid_handle(internal_fence_event_)) {
            internal_fence_event_ = nullptr;
            last_error_ = format_win32_error("CreateEventW (internal fence)", GetLastError());
            cleanup_all();
            return false;
        }
        internal_fence_value_ = 0;
        use_src_barrier_ = resolve_src_state(src_state_);
        return true;
    }

    std::string get_adapter_luid() const {
        return adapter_luid_;
    }

    std::vector<int64_t> open_shared_ring(const std::vector<int64_t> &slot_handles, int64_t fence_handle) {
        close_ring();
        last_error_.clear();

        const size_t count = slot_handles.size();
        std::vector<HANDLE> raw_slots(count, nullptr);
        std::vector<bool> slot_closed(count, true);
        for (size_t i = 0; i < count; ++i) {
            raw_slots[i] = reinterpret_cast<HANDLE>(static_cast<uintptr_t>(slot_handles[i]));
            slot_closed[i] = !is_valid_handle(raw_slots[i]);
        }
        HANDLE raw_fence = reinterpret_cast<HANDLE>(static_cast<uintptr_t>(fence_handle));
        bool fence_closed = !is_valid_handle(raw_fence);

        // Single-close helper ensures every valid duplicated NT handle is closed exactly once
        // on both success and partial-failure exits.
        auto close_remaining_handles = [&]() {
            for (size_t i = 0; i < count; ++i) {
                if (!slot_closed[i]) {
                    CloseHandle(raw_slots[i]);
                    slot_closed[i] = true;
                }
            }
            if (!fence_closed) {
                CloseHandle(raw_fence);
                fence_closed = true;
            }
        };

        if (device_ == nullptr) {
            last_error_ = "open_shared_ring called before init_from_device";
            close_remaining_handles();
            return {};
        }
        if (count == 0) {
            last_error_ = "open_shared_ring requires at least one slot handle";
            close_remaining_handles();
            return {};
        }
        if (fence_closed) {
            last_error_ = "open_shared_ring received invalid fence_handle";
            close_remaining_handles();
            return {};
        }
        for (size_t i = 0; i < count; ++i) {
            if (slot_closed[i]) {
                char buf[128] = {};
                std::snprintf(buf, sizeof(buf), "open_shared_ring received invalid handle at slot %zu", i);
                last_error_ = buf;
                close_remaining_handles();
                return {};
            }
        }

        std::vector<ID3D12Resource *> opened_resources;
        opened_resources.reserve(count);
        std::vector<int64_t> out_ptrs;
        out_ptrs.reserve(count);

        for (size_t i = 0; i < count; ++i) {
            ID3D12Resource *res = nullptr;
            const HRESULT hr = device_->OpenSharedHandle(raw_slots[i], IID_PPV_ARGS(&res));
            CloseHandle(raw_slots[i]);
            slot_closed[i] = true;
            if (FAILED(hr) || res == nullptr) {
                char op[64] = {};
                std::snprintf(op, sizeof(op), "OpenSharedHandle(slot=%zu)", i);
                last_error_ = format_hresult(op, hr);
                for (ID3D12Resource *prev : opened_resources) {
                    prev->Release();
                }
                close_remaining_handles();
                return {};
            }
            opened_resources.push_back(res);
            out_ptrs.push_back(static_cast<int64_t>(reinterpret_cast<uintptr_t>(res)));
        }

        ID3D12Fence *fence = nullptr;
        const HRESULT hr = device_->OpenSharedHandle(raw_fence, IID_PPV_ARGS(&fence));
        CloseHandle(raw_fence);
        fence_closed = true;
        if (FAILED(hr) || fence == nullptr) {
            last_error_ = format_hresult("OpenSharedHandle(fence)", hr);
            for (ID3D12Resource *prev : opened_resources) {
                prev->Release();
            }
            close_remaining_handles();
            return {};
        }

        close_remaining_handles();
        slot_resources_ = opened_resources;
        shared_fence_ = fence;
        return out_ptrs;
    }

    bool wait_fence(int64_t fence_value) {
        last_error_.clear();
        if (queue_ == nullptr || shared_fence_ == nullptr) {
            last_error_ = "wait_fence called without active queue and shared fence";
            return false;
        }
        if (fence_value < 0) {
            last_error_ = "wait_fence received negative fence_value";
            return false;
        }
        const HRESULT hr = queue_->Wait(shared_fence_, static_cast<UINT64>(fence_value));
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandQueue::Wait", hr);
            return false;
        }
        return true;
    }

    bool signal_fence(int64_t fence_value) {
        last_error_.clear();
        if (queue_ == nullptr || shared_fence_ == nullptr) {
            last_error_ = "signal_fence called without active queue and shared fence";
            return false;
        }
        if (fence_value < 0) {
            last_error_ = "signal_fence received negative fence_value";
            return false;
        }
        const HRESULT hr = queue_->Signal(shared_fence_, static_cast<UINT64>(fence_value));
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandQueue::Signal", hr);
            return false;
        }
        return true;
    }

    // Opens the optional depth plane of the open ring: one R32_FLOAT texture per slot. Takes ownership
    // of the handles like open_shared_ring(), and first closes a depth plane opened before. If it
    // fails, the colour ring stays usable.
    bool open_depth_ring(const std::vector<int64_t> &slot_handles) {
        close_depth_ring();
        last_error_.clear();

        std::string error;
        if (device_ == nullptr || slot_resources_.empty()) {
            error = "open_depth_ring called before open_shared_ring";
        } else if (slot_handles.size() != slot_resources_.size()) {
            error = "open_depth_ring requires one handle per slot of the colour ring";
        }
        for (size_t i = 0; i < slot_handles.size(); ++i) {
            const HANDLE handle = reinterpret_cast<HANDLE>(static_cast<uintptr_t>(slot_handles[i]));
            if (!is_valid_handle(handle)) {
                if (error.empty()) {
                    error = "open_depth_ring received an invalid handle";
                }
                continue;
            }
            if (error.empty()) {
                ID3D12Resource *res = nullptr;
                const HRESULT hr = device_->OpenSharedHandle(handle, IID_PPV_ARGS(&res));
                if (FAILED(hr) || res == nullptr) {
                    error = format_hresult("OpenSharedHandle(depth)", hr);
                } else {
                    depth_resources_.push_back(res);
                    const D3D12_RESOURCE_DESC desc = res->GetDesc();
                    const D3D12_RESOURCE_DESC color = slot_resources_[i]->GetDesc();
                    if (desc.Format != DXGI_FORMAT_R32_FLOAT || desc.Width != color.Width ||
                        desc.Height != color.Height) {
                        error = "open_depth_ring requires R32_FLOAT textures of the colour ring's size";
                    }
                }
            }
            CloseHandle(handle); // Exactly once, used or not.
        }
        if (error.empty()) {
            error = create_depth_buffer(slot_resources_[0]->GetDesc());
        }
        if (!error.empty()) {
            close_depth_ring();
            last_error_ = error;
            return false;
        }
        return true;
    }

    bool copy_texture_and_signal(
        int64_t src_res_ptr,
        int64_t slot_idx,
        int64_t width,
        int64_t height,
        int64_t write_fence,
        int64_t wait_fence_val
    ) {
        return copy_frame_and_signal(src_res_ptr, 0, slot_idx, width, height, write_fence, wait_fence_val);
    }

    // Copies colour and, if depth_res_ptr is not 0, depth into the same slot in one command list, then
    // signals write_fence once: nobody can see one of them without the other. The depth source is an
    // RGBA8 texture whose four bytes are the float32 bits of the depth in metres.
    bool copy_frame_and_signal(
        int64_t src_res_ptr,
        int64_t depth_res_ptr,
        int64_t slot_idx,
        int64_t width,
        int64_t height,
        int64_t write_fence,
        int64_t wait_fence_val
    ) {
        last_error_.clear();
        if (device_ == nullptr || queue_ == nullptr || shared_fence_ == nullptr || cmd_list_ == nullptr) {
            last_error_ = "copy_texture_and_signal called without active device, queue, and ring";
            return false;
        }
        if (src_res_ptr == 0) {
            last_error_ = "copy_texture_and_signal received null src_res_ptr";
            return false;
        }
        if (slot_idx < 0 || static_cast<size_t>(slot_idx) >= slot_resources_.size()) {
            last_error_ = "copy_texture_and_signal slot_idx out of range";
            return false;
        }
        if (width <= 0 || height <= 0) {
            last_error_ = "copy_texture_and_signal requires positive width and height";
            return false;
        }
        if (write_fence < 0 || wait_fence_val < 0) {
            last_error_ = "copy_texture_and_signal requires non-negative fence values";
            return false;
        }

        auto *src_res = reinterpret_cast<ID3D12Resource *>(static_cast<uintptr_t>(src_res_ptr));
        ID3D12Resource *dst_res = slot_resources_[static_cast<size_t>(slot_idx)];
        const D3D12_RESOURCE_DESC src_desc = src_res->GetDesc();
        const D3D12_RESOURCE_DESC dst_desc = dst_res->GetDesc();

        if (src_desc.Dimension != D3D12_RESOURCE_DIMENSION_TEXTURE2D ||
            dst_desc.Dimension != D3D12_RESOURCE_DIMENSION_TEXTURE2D) {
            last_error_ = "copy_texture_and_signal requires 2D texture resources";
            return false;
        }
        if (static_cast<UINT64>(width) > src_desc.Width ||
            static_cast<UINT64>(height) > src_desc.Height ||
            static_cast<UINT64>(width) > dst_desc.Width ||
            static_cast<UINT64>(height) > dst_desc.Height) {
            char buf[256] = {};
            std::snprintf(
                buf,
                sizeof(buf),
                "copy_texture_and_signal dimensions exceed source or destination texture: "
                "requested=%lldx%lld src=%llux%u dst=%llux%u",
                static_cast<long long>(width),
                static_cast<long long>(height),
                static_cast<unsigned long long>(src_desc.Width),
                static_cast<unsigned int>(src_desc.Height),
                static_cast<unsigned long long>(dst_desc.Width),
                static_cast<unsigned int>(dst_desc.Height)
            );
            last_error_ = buf;
            return false;
        }
        if (!is_copy_compatible_format(src_desc.Format, dst_desc.Format)) {
            char buf[160] = {};
            std::snprintf(
                buf,
                sizeof(buf),
                "copy_texture_and_signal format mismatch: src=%u dst=%u",
                static_cast<unsigned int>(src_desc.Format),
                static_cast<unsigned int>(dst_desc.Format)
            );
            last_error_ = buf;
            return false;
        }

        auto *depth_res = reinterpret_cast<ID3D12Resource *>(static_cast<uintptr_t>(depth_res_ptr));
        if (depth_res != nullptr) {
            if (depth_resources_.empty()) {
                last_error_ = "copy_frame_and_signal received depth without an open depth ring";
                return false;
            }
            // The whole slot is written, so that it never shows a part of an older frame.
            const D3D12_RESOURCE_DESC desc = depth_res->GetDesc();
            if (desc.Dimension != D3D12_RESOURCE_DIMENSION_TEXTURE2D || !is_rgba8_unorm_family(desc.Format) ||
                desc.Width != dst_desc.Width || desc.Height != dst_desc.Height) {
                char buf[192] = {};
                std::snprintf(
                    buf,
                    sizeof(buf),
                    "copy_frame_and_signal requires an RGBA8 depth source of %llux%u, got format=%u %llux%u",
                    static_cast<unsigned long long>(dst_desc.Width),
                    static_cast<unsigned int>(dst_desc.Height),
                    static_cast<unsigned int>(desc.Format),
                    static_cast<unsigned long long>(desc.Width),
                    static_cast<unsigned int>(desc.Height)
                );
                last_error_ = buf;
                return false;
            }
        }

        if (wait_fence_val > 0) {
            const HRESULT whr = queue_->Wait(shared_fence_, static_cast<UINT64>(wait_fence_val));
            if (FAILED(whr)) {
                last_error_ = format_hresult("CommandQueue::Wait(release)", whr);
                return false;
            }
        }

        const uint32_t alloc_idx = static_cast<uint32_t>(slot_idx) % kAllocCount;
        if (!wait_internal_fence(alloc_fence_[alloc_idx], kInternalFenceTimeoutMs)) {
            return false;
        }

        HRESULT hr = cmd_allocs_[alloc_idx]->Reset();
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandAllocator::Reset", hr);
            return false;
        }
        hr = cmd_list_->Reset(cmd_allocs_[alloc_idx], nullptr);
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandList::Reset", hr);
            return false;
        }

        // Slots are legacy-created in D3D12_RESOURCE_STATE_COMMON with ALLOW_SIMULTANEOUS_ACCESS.
        // Their layout is immutable (COMMON), so either barrier model may copy into them without a
        // barrier and they are back in COMMON when ExecuteCommandLists completes.
        transition_source(src_res, true);

        D3D12_TEXTURE_COPY_LOCATION src_loc = {};
        src_loc.pResource = src_res;
        src_loc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        src_loc.SubresourceIndex = 0;

        D3D12_TEXTURE_COPY_LOCATION dst_loc = {};
        dst_loc.pResource = dst_res;
        dst_loc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        dst_loc.SubresourceIndex = 0;

        D3D12_BOX src_box = {};
        src_box.left = 0;
        src_box.top = 0;
        src_box.front = 0;
        src_box.right = static_cast<UINT>(width);
        src_box.bottom = static_cast<UINT>(height);
        src_box.back = 1;

        cmd_list_->CopyTextureRegion(&dst_loc, 0, 0, 0, &src_loc, &src_box);

        transition_source(src_res, false);
        if (depth_res != nullptr) {
            copy_depth(depth_res, depth_resources_[static_cast<size_t>(slot_idx)]);
        }

        hr = cmd_list_->Close();
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandList::Close", hr);
            return false;
        }

        ID3D12CommandList *lists[1] = {cmd_list_};
        queue_->ExecuteCommandLists(1, lists);

        const uint64_t next_internal = ++internal_fence_value_;
        hr = queue_->Signal(internal_fence_, next_internal);
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandQueue::Signal(internal)", hr);
            return false;
        }
        alloc_fence_[alloc_idx] = next_internal;

        hr = queue_->Signal(shared_fence_, static_cast<UINT64>(write_fence));
        if (FAILED(hr)) {
            last_error_ = format_hresult("CommandQueue::Signal(shared)", hr);
            return false;
        }
        return true;
    }

    void close_ring() {
        if (internal_fence_ != nullptr && internal_fence_value_ > 0) {
            // Bounded wait avoids releasing shared COM resources while a direct copy is in flight.
            wait_internal_fence(internal_fence_value_, kCloseRingWaitTimeoutMs);
        }
        release_depth_ring();
        for (ID3D12Resource *res : slot_resources_) {
            if (res != nullptr) {
                res->Release();
            }
        }
        slot_resources_.clear();
        if (shared_fence_ != nullptr) {
            shared_fence_->Release();
            shared_fence_ = nullptr;
        }
    }

    void close_depth_ring() {
        if (internal_fence_ != nullptr && internal_fence_value_ > 0) {
            wait_internal_fence(internal_fence_value_, kCloseRingWaitTimeoutMs);
        }
        release_depth_ring();
    }

    std::string get_last_error() const {
        return last_error_;
    }

    bool uses_enhanced_barriers() const {
        return cmd_list7_ != nullptr;
    }

    // Test hook, not registered with Godot: legacy-created sources need the legacy path even on a
    // device that supports enhanced barriers.
    void use_legacy_barriers_for_test() {
        if (cmd_list7_ != nullptr) {
            cmd_list7_->Release();
            cmd_list7_ = nullptr;
        }
    }

private:
    void release_depth_ring() {
        for (ID3D12Resource *res : depth_resources_) {
            res->Release();
        }
        depth_resources_.clear();
        if (depth_buffer_ != nullptr) {
            depth_buffer_->Release();
            depth_buffer_ = nullptr;
        }
    }

    // RGBA8 and R32_FLOAT are different typeless groups, so a texture cannot be copied straight into
    // the other. A buffer has no format: the same bytes go in as one and out as the other.
    std::string create_depth_buffer(const D3D12_RESOURCE_DESC &slot_desc) {
        const UINT pitch = (static_cast<UINT>(slot_desc.Width) * 4 + D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1) &
            ~static_cast<UINT>(D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1);
        depth_footprint_ = {};
        depth_footprint_.Footprint.Width = static_cast<UINT>(slot_desc.Width);
        depth_footprint_.Footprint.Height = slot_desc.Height;
        depth_footprint_.Footprint.Depth = 1;
        depth_footprint_.Footprint.RowPitch = pitch;

        D3D12_HEAP_PROPERTIES heap = {};
        heap.Type = D3D12_HEAP_TYPE_DEFAULT;
        D3D12_RESOURCE_DESC desc = {};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        desc.Width = static_cast<UINT64>(pitch) * slot_desc.Height;
        desc.Height = 1;
        desc.DepthOrArraySize = 1;
        desc.MipLevels = 1;
        desc.SampleDesc.Count = 1;
        desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        const HRESULT hr = device_->CreateCommittedResource(
            &heap, D3D12_HEAP_FLAG_NONE, &desc, D3D12_RESOURCE_STATE_COMMON, nullptr, IID_PPV_ARGS(&depth_buffer_)
        );
        return FAILED(hr) ? format_hresult("CreateCommittedResource(depth buffer)", hr) : std::string();
    }

    void copy_depth(ID3D12Resource *src_res, ID3D12Resource *dst_res) {
        D3D12_TEXTURE_COPY_LOCATION texture = {};
        texture.pResource = src_res;
        texture.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        D3D12_TEXTURE_COPY_LOCATION buffer = {};
        buffer.pResource = depth_buffer_;
        buffer.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        buffer.PlacedFootprint = depth_footprint_;

        transition_source(src_res, true);
        buffer.PlacedFootprint.Footprint.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
        cmd_list_->CopyTextureRegion(&buffer, 0, 0, 0, &texture, nullptr);
        transition_source(src_res, false);

        // Between command lists the buffer is in COMMON again, from which a copy promotes it.
        if (cmd_list7_ != nullptr) {
            D3D12_BUFFER_BARRIER barrier = {};
            barrier.SyncBefore = D3D12_BARRIER_SYNC_COPY;
            barrier.SyncAfter = D3D12_BARRIER_SYNC_COPY;
            barrier.AccessBefore = D3D12_BARRIER_ACCESS_COPY_DEST;
            barrier.AccessAfter = D3D12_BARRIER_ACCESS_COPY_SOURCE;
            barrier.pResource = depth_buffer_;
            barrier.Offset = 0;
            barrier.Size = UINT64_MAX;
            D3D12_BARRIER_GROUP group = {};
            group.Type = D3D12_BARRIER_TYPE_BUFFER;
            group.NumBarriers = 1;
            group.pBufferBarriers = &barrier;
            cmd_list7_->Barrier(1, &group);
        } else {
            D3D12_RESOURCE_BARRIER barrier = {};
            barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
            barrier.Transition.pResource = depth_buffer_;
            barrier.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
            barrier.Transition.StateBefore = D3D12_RESOURCE_STATE_COPY_DEST;
            barrier.Transition.StateAfter = D3D12_RESOURCE_STATE_COPY_SOURCE;
            cmd_list_->ResourceBarrier(1, &barrier);
        }

        texture.pResource = dst_res;
        buffer.PlacedFootprint.Footprint.Format = DXGI_FORMAT_R32_FLOAT;
        cmd_list_->CopyTextureRegion(&texture, 0, 0, 0, &buffer, nullptr);
    }

    // Moves the source into the copy-source layout (to_copy) or back to where Godot left it.
    // The state defaults to PIXEL_SHADER_RESOURCE / LAYOUT_SHADER_RESOURCE and is overridable via
    // RELAY_GODOT_SRC_STATE=psr|rt|common|generic_read|none (none: no source barrier).
    void transition_source(ID3D12Resource *src_res, bool to_copy) {
        if (!use_src_barrier_) {
            return;
        }
        if (cmd_list7_ != nullptr) {
            // Godot renders and samples the source in other ExecuteCommandLists scopes, and each
            // scope ends with a full finish and flush. This list only has to sync its own copy:
            // the outer side is SYNC_NONE / ACCESS_NO_ACCESS. Only the layout carries over, and it
            // must be restored because it is LayoutBefore of Godot's next barrier.
            const D3D12_BARRIER_LAYOUT godot_layout = to_barrier_layout(src_state_);
            D3D12_TEXTURE_BARRIER barrier = {};
            barrier.SyncBefore = to_copy ? D3D12_BARRIER_SYNC_NONE : D3D12_BARRIER_SYNC_COPY;
            barrier.SyncAfter = to_copy ? D3D12_BARRIER_SYNC_COPY : D3D12_BARRIER_SYNC_NONE;
            barrier.AccessBefore = to_copy ? D3D12_BARRIER_ACCESS_NO_ACCESS : D3D12_BARRIER_ACCESS_COPY_SOURCE;
            barrier.AccessAfter = to_copy ? D3D12_BARRIER_ACCESS_COPY_SOURCE : D3D12_BARRIER_ACCESS_NO_ACCESS;
            barrier.LayoutBefore = to_copy ? godot_layout : D3D12_BARRIER_LAYOUT_COPY_SOURCE;
            barrier.LayoutAfter = to_copy ? D3D12_BARRIER_LAYOUT_COPY_SOURCE : godot_layout;
            barrier.pResource = src_res;
            barrier.Subresources.IndexOrFirstMipLevel = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
            barrier.Flags = D3D12_TEXTURE_BARRIER_FLAG_NONE;

            D3D12_BARRIER_GROUP group = {};
            group.Type = D3D12_BARRIER_TYPE_TEXTURE;
            group.NumBarriers = 1;
            group.pTextureBarriers = &barrier;
            cmd_list7_->Barrier(1, &group);
            return;
        }
        D3D12_RESOURCE_BARRIER barrier = {};
        barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        barrier.Flags = D3D12_RESOURCE_BARRIER_FLAG_NONE;
        barrier.Transition.pResource = src_res;
        barrier.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        barrier.Transition.StateBefore = to_copy ? src_state_ : D3D12_RESOURCE_STATE_COPY_SOURCE;
        barrier.Transition.StateAfter = to_copy ? D3D12_RESOURCE_STATE_COPY_SOURCE : src_state_;
        cmd_list_->ResourceBarrier(1, &barrier);
    }

    bool wait_internal_fence(uint64_t target, DWORD timeout_ms) {
        if (target == 0 || internal_fence_ == nullptr || internal_fence_event_ == nullptr) {
            return true;
        }
        const UINT64 completed = internal_fence_->GetCompletedValue();
        if (completed == kDeviceRemovedFenceValue) {
            last_error_ = "D3D12 device removed sentinel returned by internal fence";
            return false;
        }
        if (completed >= target) {
            return true;
        }
        const HRESULT hr = internal_fence_->SetEventOnCompletion(target, internal_fence_event_);
        if (FAILED(hr)) {
            last_error_ = format_hresult("ID3D12Fence::SetEventOnCompletion", hr);
            return false;
        }
        const DWORD wait_res = WaitForSingleObject(internal_fence_event_, timeout_ms);
        if (wait_res != WAIT_OBJECT_0) {
            last_error_ = "Timed out waiting on internal D3D12 copy fence";
            return false;
        }
        const UINT64 post_completed = internal_fence_->GetCompletedValue();
        if (post_completed == kDeviceRemovedFenceValue) {
            last_error_ = "D3D12 device removed sentinel returned after wait on internal fence";
            return false;
        }
        if (post_completed < target) {
            last_error_ = "Internal D3D12 copy fence signaled below target value";
            return false;
        }
        return true;
    }

    void cleanup_all() {
        close_ring();
        if (cmd_list7_ != nullptr) {
            cmd_list7_->Release();
            cmd_list7_ = nullptr;
        }
        if (cmd_list_ != nullptr) {
            cmd_list_->Release();
            cmd_list_ = nullptr;
        }
        for (uint32_t i = 0; i < kAllocCount; ++i) {
            if (cmd_allocs_[i] != nullptr) {
                cmd_allocs_[i]->Release();
                cmd_allocs_[i] = nullptr;
            }
            alloc_fence_[i] = 0;
        }
        if (internal_fence_ != nullptr) {
            internal_fence_->Release();
            internal_fence_ = nullptr;
        }
        if (internal_fence_event_ != nullptr) {
            CloseHandle(internal_fence_event_);
            internal_fence_event_ = nullptr;
        }
        internal_fence_value_ = 0;
        if (queue_ != nullptr) {
            queue_->Release();
            queue_ = nullptr;
        }
        if (device_ != nullptr) {
            device_->Release();
            device_ = nullptr;
        }
        use_src_barrier_ = true;
        src_state_ = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        adapter_luid_.clear();
    }

    ID3D12Device *device_ = nullptr;
    ID3D12CommandQueue *queue_ = nullptr;
    ID3D12CommandAllocator *cmd_allocs_[kAllocCount] = {};
    uint64_t alloc_fence_[kAllocCount] = {};
    ID3D12GraphicsCommandList *cmd_list_ = nullptr;
    ID3D12GraphicsCommandList7 *cmd_list7_ = nullptr; // Non-null selects the enhanced barrier model.
    ID3D12Fence *internal_fence_ = nullptr;
    HANDLE internal_fence_event_ = nullptr;
    uint64_t internal_fence_value_ = 0;
    bool use_src_barrier_ = true;
    D3D12_RESOURCE_STATES src_state_ = D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;

    std::vector<ID3D12Resource *> slot_resources_;
    std::vector<ID3D12Resource *> depth_resources_; // Empty without a depth plane.
    ID3D12Resource *depth_buffer_ = nullptr;
    D3D12_PLACED_SUBRESOURCE_FOOTPRINT depth_footprint_ = {};
    ID3D12Fence *shared_fence_ = nullptr;
    std::string adapter_luid_;
    std::string last_error_;
};

// Instance binding callbacks are no-ops for lifecycle ownership because Godot invokes
// free_instance_func directly when the RefCounted reaches refcount 0.
void *binding_create(void *, void *) {
    return nullptr;
}

void binding_free(void *, void *, void *) {}

GDExtensionBool binding_reference(void *, void *, GDExtensionBool) {
    return 1;
}

const GDExtensionInstanceBindingCallbacks kBindingCallbacks = {
    binding_create,
    binding_free,
    binding_reference,
};

GDExtensionObjectPtr create_instance_impl(void *, GDExtensionBool) {
    GDExtensionObjectPtr owner = nullptr;
    if (g_api.use_class6 && g_api.construct_object3 != nullptr) {
        owner = g_api.construct_object3(g_parent_name.bytes);
    } else if (g_api.construct_object2 != nullptr) {
        owner = g_api.construct_object2(g_parent_name.bytes);
    }
    if (owner == nullptr) {
        log_error("Failed to construct RefCounted base object");
        return nullptr;
    }
    auto *inst = new (std::nothrow) RelayD3D12Interop();
    if (inst == nullptr) {
        log_error("Out of memory allocating RelayD3D12Interop");
        if (g_api.object_destroy != nullptr) {
            g_api.object_destroy(owner);
        }
        return nullptr;
    }
    inst->owner = owner;
    g_api.object_set_instance(owner, g_class_name.bytes, inst);
    g_api.object_set_instance_binding(owner, g_api.library, inst, &kBindingCallbacks);
    return owner;
}

void free_instance_impl(void *, GDExtensionClassInstancePtr p_instance) {
    auto *inst = static_cast<RelayD3D12Interop *>(p_instance);
    delete inst;
}

bool check_call_argc(GDExtensionInt got, GDExtensionInt expected, GDExtensionCallError *r_error) {
    if (got < expected) {
        r_error->error = GDEXTENSION_CALL_ERROR_TOO_FEW_ARGUMENTS;
        r_error->expected = static_cast<int32_t>(expected);
        return false;
    }
    if (got > expected) {
        r_error->error = GDEXTENSION_CALL_ERROR_TOO_MANY_ARGUMENTS;
        r_error->expected = static_cast<int32_t>(expected);
        return false;
    }
    return true;
}

void set_invalid_arg(GDExtensionCallError *r_error, int32_t arg_idx, GDExtensionVariantType expected) {
    r_error->error = GDEXTENSION_CALL_ERROR_INVALID_ARGUMENT;
    r_error->argument = arg_idx;
    r_error->expected = static_cast<int32_t>(expected);
}

// 1. init_from_device(device_ptr: int, queue_ptr: int) -> bool
void call_init_from_device(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 2, r_error)) {
        return;
    }
    int64_t dev = 0;
    int64_t q = 0;
    if (!variant_get_int(p_args[0], dev)) {
        set_invalid_arg(r_error, 0, GDEXTENSION_VARIANT_TYPE_INT);
        return;
    }
    if (!variant_get_int(p_args[1], q)) {
        set_invalid_arg(r_error, 1, GDEXTENSION_VARIANT_TYPE_INT);
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_bool(r_ret, self->init_from_device(dev, q));
}

void ptrcall_init_from_device(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    const int64_t dev = *static_cast<const int64_t *>(p_args[0]);
    const int64_t q = *static_cast<const int64_t *>(p_args[1]);
    *static_cast<GDExtensionBool *>(r_ret) = self->init_from_device(dev, q) ? 1 : 0;
}

// 2. get_adapter_luid() -> String
void call_get_adapter_luid(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 0, r_error)) {
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_string(r_ret, self->get_adapter_luid());
}

void ptrcall_get_adapter_luid(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *,
    GDExtensionTypePtr r_ret
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    assign_ptrcall_string(r_ret, self->get_adapter_luid());
}

// 3. open_shared_ring(slot_handles: PackedInt64Array, fence_handle: int) -> PackedInt64Array
void call_open_shared_ring(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 2, r_error)) {
        return;
    }
    std::vector<int64_t> handles;
    if (!read_packed_i64_variant(p_args[0], handles)) {
        set_invalid_arg(r_error, 0, GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY);
        return;
    }
    int64_t fence_h = 0;
    if (!variant_get_int(p_args[1], fence_h)) {
        set_invalid_arg(r_error, 1, GDEXTENSION_VARIANT_TYPE_INT);
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    write_packed_i64_variant(r_ret, self->open_shared_ring(handles, fence_h));
}

void ptrcall_open_shared_ring(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    OpaqueVariant arr_var;
    std::memset(arr_var.bytes, 0, sizeof(arr_var.bytes));
    g_api.from_packed_i64(arr_var.bytes, const_cast<GDExtensionTypePtr>(p_args[0]));
    std::vector<int64_t> handles;
    read_packed_i64_variant(arr_var.bytes, handles);
    g_api.variant_destroy(arr_var.bytes);

    const int64_t fence_h = *static_cast<const int64_t *>(p_args[1]);
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    assign_ptrcall_packed_i64(r_ret, self->open_shared_ring(handles, fence_h));
}

// 4. wait_fence(fence_value: int) -> bool
void call_wait_fence(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 1, r_error)) {
        return;
    }
    int64_t val = 0;
    if (!variant_get_int(p_args[0], val)) {
        set_invalid_arg(r_error, 0, GDEXTENSION_VARIANT_TYPE_INT);
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_bool(r_ret, self->wait_fence(val));
}

void ptrcall_wait_fence(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    const int64_t val = *static_cast<const int64_t *>(p_args[0]);
    *static_cast<GDExtensionBool *>(r_ret) = self->wait_fence(val) ? 1 : 0;
}

// 5. signal_fence(fence_value: int) -> bool
void call_signal_fence(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 1, r_error)) {
        return;
    }
    int64_t val = 0;
    if (!variant_get_int(p_args[0], val)) {
        set_invalid_arg(r_error, 0, GDEXTENSION_VARIANT_TYPE_INT);
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_bool(r_ret, self->signal_fence(val));
}

void ptrcall_signal_fence(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    const int64_t val = *static_cast<const int64_t *>(p_args[0]);
    *static_cast<GDExtensionBool *>(r_ret) = self->signal_fence(val) ? 1 : 0;
}

// 6. copy_texture_and_signal(src_res_ptr: int, slot_idx: int, width: int, height: int,
//                            write_fence: int, wait_fence_val: int) -> bool
void call_copy_texture_and_signal(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 6, r_error)) {
        return;
    }
    int64_t v[6] = {};
    for (int i = 0; i < 6; ++i) {
        if (!variant_get_int(p_args[i], v[i])) {
            set_invalid_arg(r_error, i, GDEXTENSION_VARIANT_TYPE_INT);
            return;
        }
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_bool(r_ret, self->copy_texture_and_signal(v[0], v[1], v[2], v[3], v[4], v[5]));
}

void ptrcall_copy_texture_and_signal(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    const bool ok = self->copy_texture_and_signal(
        *static_cast<const int64_t *>(p_args[0]),
        *static_cast<const int64_t *>(p_args[1]),
        *static_cast<const int64_t *>(p_args[2]),
        *static_cast<const int64_t *>(p_args[3]),
        *static_cast<const int64_t *>(p_args[4]),
        *static_cast<const int64_t *>(p_args[5])
    );
    *static_cast<GDExtensionBool *>(r_ret) = ok ? 1 : 0;
}

// 7. close_ring() -> void
void call_close_ring(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 0, r_error)) {
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    self->close_ring();
    g_api.variant_new_nil(r_ret);
}

void ptrcall_close_ring(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *,
    GDExtensionTypePtr
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    self->close_ring();
}

// 8. get_last_error() -> String
void call_get_last_error(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 0, r_error)) {
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_string(r_ret, self->get_last_error());
}

void ptrcall_get_last_error(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *,
    GDExtensionTypePtr r_ret
) {
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    assign_ptrcall_string(r_ret, self->get_last_error());
}

// 9. get_interop_version() -> int
void call_get_interop_version(
    void *,
    GDExtensionClassInstancePtr,
    const GDExtensionConstVariantPtr *,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (check_call_argc(p_arg_count, 0, r_error)) {
        variant_set_int(r_ret, kInteropVersion);
    }
}

void ptrcall_get_interop_version(
    void *,
    GDExtensionClassInstancePtr,
    const GDExtensionConstTypePtr *,
    GDExtensionTypePtr r_ret
) {
    *static_cast<int64_t *>(r_ret) = kInteropVersion;
}

// 10. open_depth_ring(slot_handles: PackedInt64Array) -> bool
void call_open_depth_ring(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 1, r_error)) {
        return;
    }
    std::vector<int64_t> handles;
    if (!read_packed_i64_variant(p_args[0], handles)) {
        set_invalid_arg(r_error, 0, GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY);
        return;
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_bool(r_ret, self->open_depth_ring(handles));
}

void ptrcall_open_depth_ring(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    OpaqueVariant arr_var;
    std::memset(arr_var.bytes, 0, sizeof(arr_var.bytes));
    g_api.from_packed_i64(arr_var.bytes, const_cast<GDExtensionTypePtr>(p_args[0]));
    std::vector<int64_t> handles;
    read_packed_i64_variant(arr_var.bytes, handles);
    g_api.variant_destroy(arr_var.bytes);
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    *static_cast<GDExtensionBool *>(r_ret) = self->open_depth_ring(handles) ? 1 : 0;
}

// 11. copy_frame_and_signal(src_res_ptr: int, depth_res_ptr: int, slot_idx: int, width: int,
//                           height: int, write_fence: int, wait_fence_val: int) -> bool
void call_copy_frame_and_signal(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstVariantPtr *p_args,
    GDExtensionInt p_arg_count,
    GDExtensionVariantPtr r_ret,
    GDExtensionCallError *r_error
) {
    *r_error = {};
    if (!check_call_argc(p_arg_count, 7, r_error)) {
        return;
    }
    int64_t v[7] = {};
    for (int i = 0; i < 7; ++i) {
        if (!variant_get_int(p_args[i], v[i])) {
            set_invalid_arg(r_error, i, GDEXTENSION_VARIANT_TYPE_INT);
            return;
        }
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    variant_set_bool(r_ret, self->copy_frame_and_signal(v[0], v[1], v[2], v[3], v[4], v[5], v[6]));
}

void ptrcall_copy_frame_and_signal(
    void *,
    GDExtensionClassInstancePtr p_instance,
    const GDExtensionConstTypePtr *p_args,
    GDExtensionTypePtr r_ret
) {
    int64_t v[7] = {};
    for (int i = 0; i < 7; ++i) {
        v[i] = *static_cast<const int64_t *>(p_args[i]);
    }
    auto *self = static_cast<RelayD3D12Interop *>(p_instance);
    const bool ok = self->copy_frame_and_signal(v[0], v[1], v[2], v[3], v[4], v[5], v[6]);
    *static_cast<GDExtensionBool *>(r_ret) = ok ? 1 : 0;
}

struct PropHolder {
    OpaqueStringName name;
    OpaqueStringName class_name;
    OpaqueString hint_string;
    GDExtensionPropertyInfo info = {};

    void init(GDExtensionVariantType type, const char *prop_name) {
        make_string_name(name, prop_name);
        make_string_name(class_name, "");
        make_string(hint_string, "");
        info.type = type;
        info.name = name.bytes;
        info.class_name = class_name.bytes;
        info.hint = 0;
        info.hint_string = hint_string.bytes;
        info.usage = 6; // PROPERTY_USAGE_DEFAULT
    }

    void destroy() {
        destroy_string_name(name);
        destroy_string_name(class_name);
        destroy_string(hint_string);
    }
};

struct ArgSpec {
    GDExtensionVariantType type;
    const char *name;
    GDExtensionClassMethodArgumentMetadata meta;
};

void register_method(
    const char *method_name,
    GDExtensionClassMethodCall call_fn,
    GDExtensionClassMethodPtrCall ptrcall_fn,
    bool has_return,
    GDExtensionVariantType ret_type,
    GDExtensionClassMethodArgumentMetadata ret_meta,
    const std::vector<ArgSpec> &args,
    bool is_const = false
) {
    OpaqueStringName name_sn;
    make_string_name(name_sn, method_name);

    PropHolder ret_holder;
    if (has_return) {
        ret_holder.init(ret_type, "");
    }

    std::vector<PropHolder> arg_holders(args.size());
    std::vector<GDExtensionPropertyInfo> arg_infos(args.size());
    std::vector<GDExtensionClassMethodArgumentMetadata> arg_metas(args.size());
    for (size_t i = 0; i < args.size(); ++i) {
        arg_holders[i].init(args[i].type, args[i].name);
        arg_infos[i] = arg_holders[i].info;
        arg_metas[i] = args[i].meta;
    }

    GDExtensionClassMethodInfo mi = {};
    mi.name = name_sn.bytes;
    mi.method_userdata = nullptr;
    mi.call_func = call_fn;
    mi.ptrcall_func = ptrcall_fn;
    mi.method_flags = is_const
        ? (GDEXTENSION_METHOD_FLAG_NORMAL | GDEXTENSION_METHOD_FLAG_CONST)
        : GDEXTENSION_METHOD_FLAG_NORMAL;
    mi.has_return_value = has_return ? 1 : 0;
    mi.return_value_info = has_return ? &ret_holder.info : nullptr;
    mi.return_value_metadata = has_return ? ret_meta : GDEXTENSION_METHOD_ARGUMENT_METADATA_NONE;
    mi.argument_count = static_cast<uint32_t>(args.size());
    mi.arguments_info = args.empty() ? nullptr : arg_infos.data();
    mi.arguments_metadata = args.empty() ? nullptr : arg_metas.data();
    mi.default_argument_count = 0;
    mi.default_arguments = nullptr;

    g_api.register_method(g_api.library, g_class_name.bytes, &mi);

    for (auto &holder : arg_holders) {
        holder.destroy();
    }
    if (has_return) {
        ret_holder.destroy();
    }
    destroy_string_name(name_sn);
}

void initialize_module(void *, GDExtensionInitializationLevel p_level) {
    if (p_level != GDEXTENSION_INITIALIZATION_SCENE || !g_api.initialized || g_class_registered) {
        return;
    }

    make_string_name(g_class_name, "RelayD3D12Interop");
    make_string_name(g_parent_name, "RefCounted");

    if (g_api.use_class6 && g_api.register_class6 != nullptr && g_api.construct_object3 != nullptr) {
        GDExtensionClassCreationInfo6 info6 = {};
        info6.is_virtual = 0;
        info6.is_abstract = 0;
        info6.is_exposed = 1;
        info6.is_runtime = 1;
        info6.create_instance_func = create_instance_impl;
        info6.free_instance_func = free_instance_impl;
        g_api.register_class6(g_api.library, g_class_name.bytes, g_parent_name.bytes, &info6);
    } else if (g_api.register_class4 != nullptr && g_api.construct_object2 != nullptr) {
        GDExtensionClassCreationInfo4 info4 = {};
        info4.is_virtual = 0;
        info4.is_abstract = 0;
        info4.is_exposed = 1;
        info4.is_runtime = 1;
        info4.create_instance_func = create_instance_impl;
        info4.free_instance_func = free_instance_impl;
        g_api.register_class4(g_api.library, g_class_name.bytes, g_parent_name.bytes, &info4);
    } else {
        log_error("No compatible classdb_register_extension_class{4,6} symbol available");
        destroy_string_name(g_class_name);
        destroy_string_name(g_parent_name);
        return;
    }

    g_class_registered = true;

    constexpr auto kMetaNone = GDEXTENSION_METHOD_ARGUMENT_METADATA_NONE;
    constexpr auto kMetaI64 = GDEXTENSION_METHOD_ARGUMENT_METADATA_INT_IS_INT64;

    register_method(
        "get_interop_version",
        call_get_interop_version,
        ptrcall_get_interop_version,
        true,
        GDEXTENSION_VARIANT_TYPE_INT,
        kMetaI64,
        {},
        true
    );
    register_method(
        "open_depth_ring",
        call_open_depth_ring,
        ptrcall_open_depth_ring,
        true,
        GDEXTENSION_VARIANT_TYPE_BOOL,
        kMetaNone,
        {{GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY, "slot_handles", kMetaNone}}
    );
    register_method(
        "copy_frame_and_signal",
        call_copy_frame_and_signal,
        ptrcall_copy_frame_and_signal,
        true,
        GDEXTENSION_VARIANT_TYPE_BOOL,
        kMetaNone,
        {
            {GDEXTENSION_VARIANT_TYPE_INT, "src_res_ptr", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "depth_res_ptr", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "slot_idx", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "width", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "height", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "write_fence", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "wait_fence_val", kMetaI64},
        }
    );
    register_method(
        "init_from_device",
        call_init_from_device,
        ptrcall_init_from_device,
        true,
        GDEXTENSION_VARIANT_TYPE_BOOL,
        kMetaNone,
        {
            {GDEXTENSION_VARIANT_TYPE_INT, "device_ptr", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "queue_ptr", kMetaI64},
        }
    );
    register_method(
        "get_adapter_luid",
        call_get_adapter_luid,
        ptrcall_get_adapter_luid,
        true,
        GDEXTENSION_VARIANT_TYPE_STRING,
        kMetaNone,
        {},
        true
    );
    register_method(
        "open_shared_ring",
        call_open_shared_ring,
        ptrcall_open_shared_ring,
        true,
        GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY,
        kMetaNone,
        {
            {GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY, "slot_handles", kMetaNone},
            {GDEXTENSION_VARIANT_TYPE_INT, "fence_handle", kMetaI64},
        }
    );
    register_method(
        "wait_fence",
        call_wait_fence,
        ptrcall_wait_fence,
        true,
        GDEXTENSION_VARIANT_TYPE_BOOL,
        kMetaNone,
        {{GDEXTENSION_VARIANT_TYPE_INT, "fence_value", kMetaI64}}
    );
    register_method(
        "signal_fence",
        call_signal_fence,
        ptrcall_signal_fence,
        true,
        GDEXTENSION_VARIANT_TYPE_BOOL,
        kMetaNone,
        {{GDEXTENSION_VARIANT_TYPE_INT, "fence_value", kMetaI64}}
    );
    register_method(
        "copy_texture_and_signal",
        call_copy_texture_and_signal,
        ptrcall_copy_texture_and_signal,
        true,
        GDEXTENSION_VARIANT_TYPE_BOOL,
        kMetaNone,
        {
            {GDEXTENSION_VARIANT_TYPE_INT, "src_res_ptr", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "slot_idx", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "width", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "height", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "write_fence", kMetaI64},
            {GDEXTENSION_VARIANT_TYPE_INT, "wait_fence_val", kMetaI64},
        }
    );
    register_method(
        "close_ring",
        call_close_ring,
        ptrcall_close_ring,
        false,
        GDEXTENSION_VARIANT_TYPE_NIL,
        kMetaNone,
        {}
    );
    register_method(
        "get_last_error",
        call_get_last_error,
        ptrcall_get_last_error,
        true,
        GDEXTENSION_VARIANT_TYPE_STRING,
        kMetaNone,
        {},
        true
    );
}

void deinitialize_module(void *, GDExtensionInitializationLevel p_level) {
    if (p_level != GDEXTENSION_INITIALIZATION_SCENE || !g_class_registered) {
        return;
    }
    if (g_api.unregister_class != nullptr) {
        g_api.unregister_class(g_api.library, g_class_name.bytes);
    }
    destroy_string_name(g_class_name);
    destroy_string_name(g_parent_name);
    g_class_registered = false;
}

} // namespace

extern "C" {

__declspec(dllexport) GDExtensionBool relay_d3d12_interop_init(
    GDExtensionInterfaceGetProcAddress p_get_proc_address,
    GDExtensionClassLibraryPtr p_library,
    GDExtensionInitialization *r_initialization
) {
    if (p_get_proc_address == nullptr || p_library == nullptr || r_initialization == nullptr) {
        return 0;
    }

    g_api = GodotApi{};
    g_api.library = p_library;

    bool ok = true;
    ok = ok && load_proc(p_get_proc_address, "get_variant_from_type_constructor", g_api.get_variant_from_type);
    ok = ok && load_proc(p_get_proc_address, "get_variant_to_type_constructor", g_api.get_variant_to_type);
    ok = ok && load_proc(p_get_proc_address, "variant_get_ptr_constructor", g_api.variant_get_ptr_constructor);
    ok = ok && load_proc(p_get_proc_address, "variant_get_ptr_destructor", g_api.variant_get_ptr_destructor);
    ok = ok && load_proc(p_get_proc_address, "variant_new_nil", g_api.variant_new_nil);
    ok = ok && load_proc(p_get_proc_address, "variant_destroy", g_api.variant_destroy);
    ok = ok && load_proc(p_get_proc_address, "variant_call", g_api.variant_call);
    ok = ok && load_proc(p_get_proc_address, "variant_get_type", g_api.variant_get_type);
    ok = ok && load_proc(p_get_proc_address, "string_new_with_utf8_chars", g_api.string_new_utf8);
    ok = ok && load_proc(p_get_proc_address, "string_name_new_with_utf8_chars", g_api.string_name_new_utf8);
    load_proc(p_get_proc_address, "object_destroy", g_api.object_destroy, false);
    ok = ok && load_proc(p_get_proc_address, "object_set_instance", g_api.object_set_instance);
    ok = ok && load_proc(p_get_proc_address, "object_set_instance_binding", g_api.object_set_instance_binding);
    ok = ok && load_proc(p_get_proc_address, "classdb_register_extension_class_method", g_api.register_method);
    ok = ok && load_proc(p_get_proc_address, "classdb_unregister_extension_class", g_api.unregister_class);
    load_proc(p_get_proc_address, "print_error", g_api.print_error, false);

    // Pair class6 + construct_object3 (Godot 4.7/4.8 refcount=1) or class4 + construct_object2 (4.4-4.6 refcount=0).
    load_proc(p_get_proc_address, "classdb_register_extension_class6", g_api.register_class6, false);
    load_proc(p_get_proc_address, "classdb_construct_object3", g_api.construct_object3, false);
    load_proc(p_get_proc_address, "classdb_register_extension_class4", g_api.register_class4, false);
    load_proc(p_get_proc_address, "classdb_construct_object2", g_api.construct_object2, false);

    if (g_api.register_class6 != nullptr && g_api.construct_object3 != nullptr) {
        g_api.use_class6 = true;
    } else if (g_api.register_class4 != nullptr && g_api.construct_object2 != nullptr) {
        g_api.use_class6 = false;
    } else {
        ok = false;
    }

    if (!ok) {
        return 0;
    }

    g_api.from_bool = g_api.get_variant_from_type(GDEXTENSION_VARIANT_TYPE_BOOL);
    g_api.from_int = g_api.get_variant_from_type(GDEXTENSION_VARIANT_TYPE_INT);
    g_api.from_string = g_api.get_variant_from_type(GDEXTENSION_VARIANT_TYPE_STRING);
    g_api.from_packed_i64 = g_api.get_variant_from_type(GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY);

    g_api.to_int = g_api.get_variant_to_type(GDEXTENSION_VARIANT_TYPE_INT);
    g_api.to_packed_i64 = g_api.get_variant_to_type(GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY);

    g_api.packed_i64_ctor = g_api.variant_get_ptr_constructor(GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY, 0);
    g_api.packed_i64_dtor = g_api.variant_get_ptr_destructor(GDEXTENSION_VARIANT_TYPE_PACKED_INT64_ARRAY);
    g_api.string_dtor = g_api.variant_get_ptr_destructor(GDEXTENSION_VARIANT_TYPE_STRING);
    g_api.string_name_dtor = g_api.variant_get_ptr_destructor(GDEXTENSION_VARIANT_TYPE_STRING_NAME);

    if (g_api.from_bool == nullptr || g_api.from_int == nullptr ||
        g_api.from_string == nullptr || g_api.from_packed_i64 == nullptr ||
        g_api.to_int == nullptr || g_api.to_packed_i64 == nullptr ||
        g_api.packed_i64_ctor == nullptr || g_api.packed_i64_dtor == nullptr ||
        g_api.string_dtor == nullptr || g_api.string_name_dtor == nullptr) {
        return 0;
    }

    g_api.initialized = true;
    r_initialization->minimum_initialization_level = GDEXTENSION_INITIALIZATION_SCENE;
    r_initialization->userdata = nullptr;
    r_initialization->initialize = initialize_module;
    r_initialization->deinitialize = deinitialize_module;
    return 1;
}

} // extern "C"
