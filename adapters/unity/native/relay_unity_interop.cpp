// Native plugin of the Unity adapter: copies Unity's colour and depth textures into the textures that Relay's host
// shares, with Direct3D 11.4 and without a readback. It needs none of Unity's headers: the device comes from a
// texture, and Unity calls relay_unity_event() on its render thread (GL.IssuePluginEvent).
// build_win64.ps1 compiles it. test_interop_warp.cpp tests it without Unity and without a GPU.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <d3d11_4.h>
#include <dxgi.h>
#include <wrl/client.h>

#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <string>

#include "../../../sdk/adapter_template/relay_interop.h"

#define RELAY_EXPORT extern "C" __declspec(dllexport)

namespace {

using Microsoft::WRL::ComPtr;

// Player/PluginGpuPath.cs expects this value. Raise both if a function or its meaning changes.
constexpr int kInteropVersion = 1;

std::string failed(const std::string &call, HRESULT hr) {
    char code[32];
    std::snprintf(code, sizeof(code), "0x%08X", static_cast<uint32_t>(hr));
    return call + " failed: HRESULT " + code;
}

std::string size_text(uint32_t width, uint32_t height) {
    return std::to_string(width) + "x" + std::to_string(height);
}

// CopyResource copies between the formats of one typeless family. The bytes stay as they are.
bool can_copy(const D3D11_TEXTURE2D_DESC &source, bool is_depth) {
    const DXGI_FORMAT f = source.Format;
    const bool family = is_depth
        ? f == DXGI_FORMAT_R32_TYPELESS || f == DXGI_FORMAT_R32_FLOAT
        : f == DXGI_FORMAT_R8G8B8A8_TYPELESS || f == DXGI_FORMAT_R8G8B8A8_UNORM || f == DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
    return family && source.MipLevels == 1 && source.ArraySize == 1 && source.SampleDesc.Count == 1;
}

// The handles of a surface_init belong to this process. This closes each of them once, however the import ends.
struct HandleOwner {
    const relay_surface &surface;
    explicit HandleOwner(const relay_surface &s) : surface(s) {}
    HandleOwner(const HandleOwner &) = delete;
    HandleOwner &operator=(const HandleOwner &) = delete;
    ~HandleOwner() {
        for (uint32_t i = 0; i < surface.slot_count && i < RELAY_MAX_SLOTS; ++i) close(surface.slots[i].handle);
        close(surface.fence_handle);
    }
    static void close(uint64_t handle) {
        if (handle != 0) CloseHandle(reinterpret_cast<HANDLE>(static_cast<uintptr_t>(handle)));
    }
};

struct Ring {
    ComPtr<ID3D11Texture2D> slots[RELAY_MAX_SLOTS];
    uint32_t count = 0;
};

class Interop {
public:
    // ---- On the main thread ----

    bool open_device(IUnknown *color, IUnknown *depth, char luid[22]) {
        std::lock_guard<std::mutex> gpu(gpu_);
        release();
        if (!find_device(color, depth)) {
            release();
            return false;
        }
        relay_format_luid(static_cast<int32_t>(luid_.HighPart), static_cast<uint32_t>(luid_.LowPart), luid);
        return true;
    }

    bool open_ring(const relay_surface &surface, bool is_depth) {
        HandleOwner owner(surface);
        std::lock_guard<std::mutex> gpu(gpu_);
        Ring opened;
        ComPtr<ID3D11Fence> fence;
        if (!import(surface, is_depth, opened, fence)) return false;
        if (is_depth) {
            depth_ = opened;
        } else {
            depth_ = Ring();
            color_ = opened;
            fence_ = fence;
            last_signal_ = 0;
        }
        return true;
    }

    void close_rings(bool only_depth) {
        std::lock_guard<std::mutex> gpu(gpu_);
        depth_ = Ring();
        if (only_depth) return;
        color_ = Ring();
        fence_.Reset();
    }

    void close_device() {
        std::lock_guard<std::mutex> gpu(gpu_);
        release();
    }

    // Keeps the frame for the next event. Without a frame that event does nothing but show that it runs.
    bool submit(const relay_gpu_frame *frame) {
        std::lock_guard<std::mutex> lock(state_lock_);
        if (state_ == State::queued || state_ == State::running) {
            error_ = "The copy of an earlier frame is not finished";
            return false;
        }
        has_frame_ = frame != nullptr;
        if (has_frame_) frame_ = *frame;
        state_ = State::queued;
        return true;
    }

    // A frame that is not started by then never will be, so its fence value cannot appear later.
    bool wait(uint32_t timeout_ms) {
        std::unique_lock<std::mutex> lock(state_lock_);
        const bool ended = changed_.wait_for(lock, std::chrono::milliseconds(timeout_ms), [this] {
            return state_ != State::queued && state_ != State::running;
        });
        if (ended) return state_ == State::done;
        const bool started = state_ == State::running;
        error_ = std::string(started ? "The copy did not finish" : "Unity's render thread did not start the copy") +
            " within " + std::to_string(timeout_ms) + " ms";
        if (!started) state_ = State::failed;
        return false;
    }

    std::string error() {
        std::lock_guard<std::mutex> lock(state_lock_);
        return error_;
    }

    // ---- On Unity's render thread ----

    void run() {
        relay_gpu_frame frame = {};
        bool has_frame = false;
        {
            std::lock_guard<std::mutex> lock(state_lock_);
            if (state_ != State::queued) return;
            state_ = State::running;
            frame = frame_;
            has_frame = has_frame_;
        }
        bool ok = true;
        if (has_frame) {
            std::lock_guard<std::mutex> gpu(gpu_);
            ok = copy(frame);
        }
        {
            std::lock_guard<std::mutex> lock(state_lock_);
            state_ = ok ? State::done : State::failed;
        }
        changed_.notify_all();
    }

private:
    enum class State { idle, queued, running, done, failed };

    bool fail(const std::string &why) {
        std::lock_guard<std::mutex> lock(state_lock_);
        error_ = why;
        return false;
    }

    bool find_device(IUnknown *color, IUnknown *depth) {
        if (color == nullptr || depth == nullptr) return fail("Unity gave no native texture");
        for (const bool is_depth : {false, true}) {
            const std::string plane = is_depth ? "depth" : "colour";
            ComPtr<ID3D11Texture2D> &source = is_depth ? depth_source_ : color_source_;
            const HRESULT hr = (is_depth ? depth : color)->QueryInterface(IID_PPV_ARGS(&source));
            if (FAILED(hr)) return fail(failed("QueryInterface(ID3D11Texture2D) of the " + plane, hr));
            D3D11_TEXTURE2D_DESC about = {};
            source->GetDesc(&about);
            if (!can_copy(about, is_depth)) {
                return fail("Unity's " + plane + " texture cannot be copied: " + size_text(about.Width, about.Height) +
                    ", DXGI format " + std::to_string(about.Format) + ", " + std::to_string(about.MipLevels) +
                    " mip levels, " + std::to_string(about.ArraySize) + " layers, " +
                    std::to_string(about.SampleDesc.Count) + " samples");
            }
        }

        ComPtr<ID3D11Device> device;
        color_source_->GetDevice(&device);
        HRESULT hr = device.As(&device_);
        if (FAILED(hr)) return fail(failed("QueryInterface(ID3D11Device5)", hr));
        ComPtr<ID3D11DeviceContext> context;
        device->GetImmediateContext(&context);
        hr = context.As(&context_);
        if (FAILED(hr)) return fail(failed("QueryInterface(ID3D11DeviceContext4)", hr));
        hr = device_->GetDeviceRemovedReason();
        if (FAILED(hr)) return fail(failed("The graphics device: GetDeviceRemovedReason", hr));

        ComPtr<IDXGIDevice> dxgi;
        ComPtr<IDXGIAdapter> adapter;
        DXGI_ADAPTER_DESC about = {};
        hr = device.As(&dxgi);
        if (SUCCEEDED(hr)) hr = dxgi->GetAdapter(&adapter);
        if (SUCCEEDED(hr)) hr = adapter->GetDesc(&about);
        if (FAILED(hr)) return fail(failed("Finding the graphics card (IDXGIDevice, IDXGIAdapter)", hr));
        luid_ = about.AdapterLuid;

        // A driver without shared fences says so here, before the host is told that the GPU path works.
        ComPtr<ID3D11Fence> probe;
        hr = device_->CreateFence(0, D3D11_FENCE_FLAG_SHARED, IID_PPV_ARGS(&probe));
        return SUCCEEDED(hr) || fail(failed("CreateFence(shared)", hr));
    }

    bool import(const relay_surface &surface, bool is_depth, Ring &ring, ComPtr<ID3D11Fence> &fence) {
        const std::string plane = is_depth ? "depth" : "colour";
        if (!device_) return fail("No graphics device is open");
        const HRESULT removed = device_->GetDeviceRemovedReason();
        if (FAILED(removed)) return fail(failed("The graphics device is lost: GetDeviceRemovedReason", removed));
        if (surface.slot_count == 0 || surface.slot_count > RELAY_MAX_SLOTS) {
            return fail("The " + plane + " ring has " + std::to_string(surface.slot_count) + " slots, not 1 to 8");
        }
        if (is_depth && surface.slot_count != color_.count) {
            return fail("The depth ring has " + std::to_string(surface.slot_count) + " slots, the colour ring " +
                std::to_string(color_.count));
        }
        if (surface.adapter_luid_high != static_cast<int32_t>(luid_.HighPart) ||
            surface.adapter_luid_low != static_cast<uint32_t>(luid_.LowPart)) {
            return fail("The host's textures are on another graphics card than Unity");
        }
        if (surface.bottom_left == 0) return fail("The rows of the " + plane + " ring do not begin at the bottom");
        D3D11_TEXTURE2D_DESC source = {};
        (is_depth ? depth_source_ : color_source_)->GetDesc(&source);
        const DXGI_FORMAT format = is_depth ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        for (uint32_t i = 0; i < surface.slot_count; ++i) {
            const relay_surface_slot &slot = surface.slots[i];
            if (slot.slot >= surface.slot_count || ring.slots[slot.slot] || slot.offset_bytes != 0) {
                return fail("The " + plane + " ring has a wrong slot number or offset at place " + std::to_string(i));
            }
            const std::string name = plane + " slot " + std::to_string(slot.slot);
            if (slot.handle == 0) return fail("No handle for " + name);
            const HRESULT hr = device_->OpenSharedResource1(
                reinterpret_cast<HANDLE>(static_cast<uintptr_t>(slot.handle)), IID_PPV_ARGS(&ring.slots[slot.slot])
            );
            if (FAILED(hr)) return fail(failed("OpenSharedResource1(" + name + ")", hr));
            D3D11_TEXTURE2D_DESC shared = {};
            ring.slots[slot.slot]->GetDesc(&shared);
            if (shared.Width != source.Width || shared.Height != source.Height || shared.Width != surface.width ||
                shared.Height != surface.height || shared.Format != format || shared.MipLevels != 1 ||
                shared.ArraySize != 1 || shared.SampleDesc.Count != 1) {
                return fail("The host's " + name + " is " + size_text(shared.Width, shared.Height) + " in DXGI format " +
                    std::to_string(shared.Format) + ", described as " + size_text(surface.width, surface.height) +
                    "; Unity's texture is " + size_text(source.Width, source.Height) + " in format " +
                    std::to_string(source.Format));
            }
        }
        ring.count = surface.slot_count;
        if (is_depth) return true;
        if (surface.fence_handle == 0) return fail("No handle for the fence");
        const HRESULT hr = device_->OpenSharedFence(
            reinterpret_cast<HANDLE>(static_cast<uintptr_t>(surface.fence_handle)), IID_PPV_ARGS(&fence)
        );
        return SUCCEEDED(hr) || fail(failed("OpenSharedFence", hr));
    }

    bool copy(const relay_gpu_frame &frame) {
        if (!fence_ || frame.slot >= color_.count) return fail("Slot " + std::to_string(frame.slot) + " is not open");
        if (frame.write_depth != 0 && depth_.count == 0) return fail("The depth ring is not open");
        if (frame.signal_value <= last_signal_ || frame.signal_value <= frame.wait_value) {
            return fail("Fence value " + std::to_string(frame.signal_value) + " is not above " +
                std::to_string(last_signal_) + " and " + std::to_string(frame.wait_value));
        }
        HRESULT hr = device_->GetDeviceRemovedReason();
        if (FAILED(hr)) return fail(failed("The graphics device is lost: GetDeviceRemovedReason", hr));
        if (frame.wait_value != 0) {
            hr = context_->Wait(fence_.Get(), frame.wait_value);  // The GPU waits, not this thread.
            if (FAILED(hr)) return fail(failed("ID3D11DeviceContext4::Wait(" + std::to_string(frame.wait_value) + ")", hr));
        }
        context_->CopyResource(color_.slots[frame.slot].Get(), color_source_.Get());
        if (frame.write_depth != 0) context_->CopyResource(depth_.slots[frame.slot].Get(), depth_source_.Get());
        last_signal_ = frame.signal_value;
        hr = context_->Signal(fence_.Get(), frame.signal_value);
        if (FAILED(hr)) return fail(failed("ID3D11DeviceContext4::Signal(" + std::to_string(frame.signal_value) + ")", hr));
        context_->Flush();
        hr = device_->GetDeviceRemovedReason();
        return SUCCEEDED(hr) || fail(failed("The graphics device was lost in a copy: GetDeviceRemovedReason", hr));
    }

    void release() {
        depth_ = Ring();
        color_ = Ring();
        fence_.Reset();
        color_source_.Reset();
        depth_source_.Reset();
        context_.Reset();
        device_.Reset();
    }

    std::mutex gpu_;  // Device, rings and fence. Taken before state_lock_ where both are needed.
    ComPtr<ID3D11Device5> device_;
    ComPtr<ID3D11DeviceContext4> context_;
    ComPtr<ID3D11Texture2D> color_source_, depth_source_;
    LUID luid_ = {};
    Ring color_, depth_;
    ComPtr<ID3D11Fence> fence_;
    uint64_t last_signal_ = 0;

    std::mutex state_lock_;  // The frame, its state and the last error. Never held during a call to Direct3D.
    std::condition_variable changed_;
    relay_gpu_frame frame_ = {};
    bool has_frame_ = false;
    State state_ = State::idle;
    std::string error_;
};

// Never destroyed: at the end of the process Direct3D may be unloaded before this library.
Interop &interop() {
    static Interop *const only = new Interop();
    return *only;
}

void __stdcall on_render_event(int) { interop().run(); }

}  // namespace

// All functions that return int return 1 if it worked, and otherwise 0 with a reason in relay_unity_error().

RELAY_EXPORT int relay_unity_version() { return kInteropVersion; }

// The ID3D11Resource pointers of Unity's colour (RGBA8) and depth (R32_FLOAT, metres) render textures.
RELAY_EXPORT int relay_unity_open_device(void *color, void *depth, char *luid) {
    return interop().open_device(static_cast<IUnknown *>(color), static_cast<IUnknown *>(depth), luid);
}

// Takes over every handle of the surface, also if it fails. A refused depth ring leaves the colour ring open.
RELAY_EXPORT int relay_unity_open_ring(const relay_surface *surface, int is_depth) {
    return interop().open_ring(*surface, is_depth != 0);
}

RELAY_EXPORT void relay_unity_close_rings(int only_depth) { interop().close_rings(only_depth != 0); }

RELAY_EXPORT void relay_unity_close_device() { interop().close_device(); }

// Order for each frame: relay_unity_submit, GL.IssuePluginEvent(relay_unity_event()), relay_unity_wait.
RELAY_EXPORT int relay_unity_submit(const relay_gpu_frame *frame) { return interop().submit(frame); }

RELAY_EXPORT void *relay_unity_event() { return reinterpret_cast<void *>(&on_render_event); }

RELAY_EXPORT int relay_unity_wait(uint32_t timeout_ms) { return interop().wait(timeout_ms); }

RELAY_EXPORT void relay_unity_error(char *text, int size) { std::snprintf(text, static_cast<size_t>(size), "%s", interop().error().c_str()); }
