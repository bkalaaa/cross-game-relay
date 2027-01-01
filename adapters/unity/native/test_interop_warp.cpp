// Test of relay_unity_interop.cpp on WARP, Microsoft's software adapter: no GPU and no Unity.
// The host's side is Direct3D 12 with the flags of relay/transport/d3d12_ring.py. Unity's side is Direct3D 11 with
// textures like Unity's, and a second thread in place of its render thread. Each part runs even if another one fails,
// and names the call that failed. Built and run by `build_plugin.ps1 -WarpTest`. [SW: WARP], correctness only.

#include <windows.h>

// Counts how often the plugin closes each handle.
#include <map>
static std::map<HANDLE, int> g_closed;
static BOOL counted_close(HANDLE handle) {
    ++g_closed[handle];
    return CloseHandle(handle);
}
#define CloseHandle counted_close
#include "relay_unity_interop.cpp"
#undef CloseHandle

#include <d3d12.h>
#include <dxgi1_4.h>

#include <functional>
#include <stdexcept>
#include <thread>
#include <vector>

namespace {

constexpr UINT kWidth = 67, kHeight = 41, kSlots = 3;  // The width is no multiple of a row pitch.
constexpr UINT kRowPitch = (kWidth * 4 + D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1) & ~(D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1u);
constexpr DWORD kTimeoutMs = 10000;
using Pixels = std::vector<uint32_t>;

void require(bool ok, const std::string &what) {
    if (!ok) throw std::runtime_error(what);
}

void check_hr(HRESULT hr, const char *call) { require(SUCCEEDED(hr), failed(call, hr)); }

std::string plugin_error() {
    char text[512] = {};
    relay_unity_error(text, sizeof(text));
    return text;
}

// Different in every pixel and for every seed. As R32_FLOAT the same bits are ordinary numbers.
Pixels pattern(uint32_t seed) {
    Pixels pixels(kWidth * kHeight);
    for (uint32_t i = 0; i < pixels.size(); ++i) pixels[i] = 0x3f000000u + seed * 0x10000u + i;
    return pixels;
}

struct Host {
    ComPtr<IDXGIAdapter> adapter;
    ComPtr<ID3D12Device> device;
    ComPtr<ID3D12CommandQueue> queue;
    ComPtr<ID3D12CommandAllocator> allocator;
    ComPtr<ID3D12GraphicsCommandList> list;
    ComPtr<ID3D12Resource> readback;
    ComPtr<ID3D12Fence> idle;
    UINT64 idle_value = 0;

    Host() {
        ComPtr<IDXGIFactory4> factory;
        check_hr(CreateDXGIFactory1(IID_PPV_ARGS(&factory)), "CreateDXGIFactory1");
        check_hr(factory->EnumWarpAdapter(IID_PPV_ARGS(&adapter)), "EnumWarpAdapter");
        check_hr(D3D12CreateDevice(adapter.Get(), D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)), "D3D12CreateDevice(WARP)");
        D3D12_COMMAND_QUEUE_DESC about = {};
        about.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        check_hr(device->CreateCommandQueue(&about, IID_PPV_ARGS(&queue)), "CreateCommandQueue");
        check_hr(device->CreateCommandAllocator(about.Type, IID_PPV_ARGS(&allocator)), "CreateCommandAllocator");
        check_hr(device->CreateCommandList(0, about.Type, allocator.Get(), nullptr, IID_PPV_ARGS(&list)), "CreateCommandList");
        check_hr(list->Close(), "CommandList::Close");
        check_hr(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&idle)), "CreateFence(idle)");
        D3D12_RESOURCE_DESC buffer = {};
        buffer.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        buffer.Width = static_cast<UINT64>(kRowPitch) * kHeight;
        buffer.Height = buffer.DepthOrArraySize = buffer.MipLevels = 1;
        buffer.SampleDesc.Count = 1;
        buffer.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        create(buffer, D3D12_HEAP_TYPE_READBACK, D3D12_HEAP_FLAG_NONE, D3D12_RESOURCE_STATE_COPY_DEST, readback);
    }

    void create(const D3D12_RESOURCE_DESC &about, D3D12_HEAP_TYPE type, D3D12_HEAP_FLAGS flags,
                D3D12_RESOURCE_STATES state, ComPtr<ID3D12Resource> &made) {
        D3D12_HEAP_PROPERTIES heap = {};
        heap.Type = type;
        check_hr(device->CreateCommittedResource(&heap, flags, &about, state, nullptr, IID_PPV_ARGS(&made)),
                 "CreateCommittedResource");
    }

    uint64_t share(ID3D12DeviceChild *object, const char *call) {
        HANDLE handle = nullptr;
        check_hr(device->CreateSharedHandle(object, nullptr, GENERIC_ALL, nullptr, &handle), call);
        g_closed[handle] = 0;  // Windows uses the numbers of closed handles again.
        return static_cast<uint64_t>(reinterpret_cast<uintptr_t>(handle));
    }

    // The bytes of a shared texture. The queue runs only what the test gives it, so the caller orders this.
    Pixels read(ID3D12Resource *texture, DXGI_FORMAT format) {
        check_hr(allocator->Reset(), "CommandAllocator::Reset");
        check_hr(list->Reset(allocator.Get(), nullptr), "CommandList::Reset");
        D3D12_TEXTURE_COPY_LOCATION to = {}, from = {};
        to.pResource = readback.Get();
        to.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        to.PlacedFootprint.Footprint = {format, kWidth, kHeight, 1, kRowPitch};
        from.pResource = texture;
        from.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        list->CopyTextureRegion(&to, 0, 0, 0, &from, nullptr);
        check_hr(list->Close(), "CommandList::Close");
        ID3D12CommandList *lists[] = {list.Get()};
        queue->ExecuteCommandLists(1, lists);
        check_hr(queue->Signal(idle.Get(), ++idle_value), "CommandQueue::Signal");
        wait_for(idle.Get(), idle_value, "the host's queue");
        uint8_t *data = nullptr;
        check_hr(readback->Map(0, nullptr, reinterpret_cast<void **>(&data)), "Map(readback)");
        Pixels pixels(kWidth * kHeight);
        for (UINT y = 0; y < kHeight; ++y) std::memcpy(&pixels[y * kWidth], data + y * kRowPitch, kWidth * 4);
        readback->Unmap(0, nullptr);
        return pixels;
    }

    static void wait_for(ID3D12Fence *fence, UINT64 value, const std::string &what) {
        const ULONGLONG end = GetTickCount64() + kTimeoutMs;
        while (fence->GetCompletedValue() < value) {
            require(GetTickCount64() < end, "no fence value " + std::to_string(value) + " from " + what);
            Sleep(1);
        }
        require(fence->GetCompletedValue() != ~0ull, "the D3D12 device was removed");
    }
};

// One surface_init of the host: textures, fence and a fresh handle for each.
struct Surface {
    relay_surface wire = {};
    ComPtr<ID3D12Resource> slots[kSlots];
    ComPtr<ID3D12Fence> fence;
    std::vector<HANDLE> handles;

    Surface(Host &host, bool is_depth, UINT width = kWidth, DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN) {
        if (format == DXGI_FORMAT_UNKNOWN) format = is_depth ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_R8G8B8A8_UNORM;
        D3D12_RESOURCE_DESC about = {};
        about.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        about.Width = width;
        about.Height = kHeight;
        about.DepthOrArraySize = about.MipLevels = 1;
        about.Format = format;
        about.SampleDesc.Count = 1;
        about.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET | D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS;
        const LUID luid = host.device->GetAdapterLuid();
        wire.adapter_luid_high = luid.HighPart;
        wire.adapter_luid_low = luid.LowPart;
        wire.width = width;
        wire.height = kHeight;
        wire.slot_count = kSlots;
        wire.bottom_left = 1;
        for (UINT i = 0; i < kSlots; ++i) {
            host.create(about, D3D12_HEAP_TYPE_DEFAULT, D3D12_HEAP_FLAG_SHARED, D3D12_RESOURCE_STATE_COMMON, slots[i]);
            wire.slots[i].slot = i;
            wire.slots[i].handle = keep(host.share(slots[i].Get(), "ID3D12Device::CreateSharedHandle(texture)"));
        }
        if (is_depth) return;
        check_hr(host.device->CreateFence(0, D3D12_FENCE_FLAG_SHARED, IID_PPV_ARGS(&fence)), "ID3D12Device::CreateFence(shared)");
        wire.fence_handle = keep(host.share(fence.Get(), "ID3D12Device::CreateSharedHandle(fence)"));
    }

    uint64_t keep(uint64_t handle) {
        handles.push_back(reinterpret_cast<HANDLE>(static_cast<uintptr_t>(handle)));
        return handle;
    }

    void require_closed_once(const std::string &when) {
        for (HANDLE handle : handles) {
            require(g_closed[handle] == 1, when + ": a handle was closed " + std::to_string(g_closed[handle]) + " times");
        }
    }
};

// Unity's side: a device, and the two render textures that the plugin copies from.
struct Guest {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    ComPtr<ID3D11Texture2D> color, depth;

    explicit Guest(Host &host) {
        check_hr(D3D11CreateDevice(host.adapter.Get(), D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION,
                                   &device, nullptr, &context), "D3D11CreateDevice(WARP)");
        color = texture(DXGI_FORMAT_R8G8B8A8_TYPELESS);
        depth = texture(DXGI_FORMAT_R32_TYPELESS);
    }

    ComPtr<ID3D11Texture2D> texture(DXGI_FORMAT format) {
        D3D11_TEXTURE2D_DESC about = {};
        about.Width = kWidth;
        about.Height = kHeight;
        about.MipLevels = about.ArraySize = about.SampleDesc.Count = 1;
        about.Format = format;
        about.BindFlags = D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE;
        ComPtr<ID3D11Texture2D> made;
        check_hr(device->CreateTexture2D(&about, nullptr, &made), "ID3D11Device::CreateTexture2D");
        return made;
    }

    void draw(uint32_t seed) {
        context->UpdateSubresource(color.Get(), 0, nullptr, pattern(seed).data(), kWidth * 4, 0);
        context->UpdateSubresource(depth.Get(), 0, nullptr, pattern(seed + 100).data(), kWidth * 4, 0);
    }

    void open() {
        char luid[22] = {};
        require(relay_unity_open_device(color.Get(), depth.Get(), luid), "open_device: " + plugin_error());
    }

    // What PluginGpuPath.cs does for a frame. Nothing else uses the context meanwhile.
    bool copy(const relay_gpu_frame &frame) {
        if (!relay_unity_submit(&frame)) return false;
        std::thread render_thread([] { reinterpret_cast<void(__stdcall *)(int)>(relay_unity_event())(0); });
        const bool ok = relay_unity_wait(kTimeoutMs) != 0;
        if (!ok && plugin_error().find("did not finish") != std::string::npos) {
            // The thread hangs in Direct3D, so joining it would hide the reason.
            std::printf("[warp] FAIL: the copy blocks the CPU: %s\n", plugin_error().c_str());
            std::fflush(stdout);
            std::_Exit(1);
        }
        render_thread.join();
        return ok;
    }
};

relay_gpu_frame make_frame(uint32_t slot, uint64_t wait, uint64_t signal, bool depth) {
    relay_gpu_frame frame = {};
    frame.slot = slot;
    frame.wait_value = wait;
    frame.signal_value = signal;
    frame.write_depth = depth;
    return frame;
}

void expect_error(bool ok, const std::string &wanted) {
    const std::string got = plugin_error();
    require(!ok && got.find(wanted) != std::string::npos, "expected the error '" + wanted + "', got '" + (ok ? "success" : got) + "'");
    std::printf("[warp]   refused as expected: %s\n", got.c_str());
}

void test_device(Host &host) {
    Guest guest(host);
    char luid[22] = {}, want[22] = {};
    require(relay_unity_open_device(guest.color.Get(), guest.depth.Get(), luid), "open_device: " + plugin_error());
    const LUID own = host.device->GetAdapterLuid();
    relay_format_luid(own.HighPart, own.LowPart, want);
    require(std::strcmp(luid, want) == 0, std::string("LUID ") + luid + " instead of " + want);
    expect_error(relay_unity_open_device(nullptr, guest.depth.Get(), luid), "no native texture");
    expect_error(relay_unity_open_device(guest.depth.Get(), guest.depth.Get(), luid), "colour texture cannot be copied: 67x41");
    expect_error(relay_unity_open_device(guest.device.Get(), guest.depth.Get(), luid), "QueryInterface(ID3D11Texture2D) of the colour");
}

void test_events(Host &host) {
    Guest guest(host);
    guest.open();
    require(relay_unity_submit(nullptr), "submit: " + plugin_error());
    expect_error(relay_unity_submit(nullptr), "not finished");
    expect_error(relay_unity_wait(20), "did not start the copy within 20 ms");
    on_render_event(0);  // Too late: nothing may happen now.
    require(!relay_unity_wait(0), "a frame that was given up ran after all");
    require(relay_unity_submit(nullptr), "submit: " + plugin_error());
    on_render_event(0);
    require(relay_unity_wait(0), "an event without a frame failed");
    expect_error(guest.copy(make_frame(0, 0, 1, false)), "Slot 0 is not open");
}

void test_refusals(Host &host) {
    Guest guest(host);
    guest.open();
    const auto refused = [&](Surface &surface, bool is_depth, const std::string &why) {
        expect_error(relay_unity_open_ring(&surface.wire, is_depth), why);
        surface.require_closed_once(why);
    };
    Surface too_wide(host, false, kWidth + 1);
    refused(too_wide, false, "is 68x41 in DXGI format 28");
    Surface wrong_format(host, false, kWidth, DXGI_FORMAT_R32_FLOAT);
    refused(wrong_format, false, "in DXGI format 41");
    Surface other_card(host, false);
    other_card.wire.adapter_luid_low ^= 1;
    refused(other_card, false, "another graphics card");
    Surface top_down(host, false);
    top_down.wire.bottom_left = 0;
    refused(top_down, false, "do not begin at the bottom");
    Surface twice(host, false);
    twice.wire.slots[2].slot = 1;
    refused(twice, false, "wrong slot number");
    Surface no_fence(host, false);
    const HANDLE fence = no_fence.handles.back();
    no_fence.handles.pop_back();
    no_fence.wire.fence_handle = 0;
    refused(no_fence, false, "No handle for the fence");
    CloseHandle(fence);
    Surface fence_as_slot(host, false);
    std::swap(fence_as_slot.wire.slots[1].handle, fence_as_slot.wire.fence_handle);
    refused(fence_as_slot, false, "OpenSharedResource1(colour slot 1) failed: HRESULT 0x");
    Surface too_many(host, false);
    too_many.wire.slot_count = 9;
    refused(too_many, false, "9 slots");
    Surface early(host, true);
    refused(early, true, "the colour ring 0");
}

void test_frames(Host &host) {
    Guest guest(host);
    guest.open();
    Surface color(host, false), depth(host, true);
    require(relay_unity_open_ring(&color.wire, 0), plugin_error());
    color.require_closed_once("colour ring");
    Surface bad(host, true, kWidth + 1);
    expect_error(relay_unity_open_ring(&bad.wire, 1), "is 68x41 in DXGI format 41");
    bad.require_closed_once("refused depth ring");
    require(relay_unity_open_ring(&depth.wire, 1), plugin_error());
    depth.require_closed_once("depth ring");

    uint64_t signal = 0, release = 0, released[kSlots] = {};
    Pixels in_slot[kSlots];
    const auto step = [&](uint32_t slot, uint32_t seed, bool with_depth) {
        guest.draw(seed);
        signal = relay_next_fence_value(signal, release);
        require(guest.copy(make_frame(slot, released[slot], signal, with_depth)), "copy: " + plugin_error());
        check_hr(host.queue->Wait(color.fence.Get(), signal), "ID3D12CommandQueue::Wait");
        const std::string where = "frame " + std::to_string(seed) + " in slot " + std::to_string(slot);
        require(host.read(color.slots[slot].Get(), DXGI_FORMAT_R8G8B8A8_UNORM) == pattern(seed), where + ": wrong colour");
        if (with_depth) in_slot[slot] = pattern(seed + 100);
        if (!in_slot[slot].empty()) {
            require(host.read(depth.slots[slot].Get(), DXGI_FORMAT_R32_FLOAT) == in_slot[slot],
                    where + (with_depth ? ": wrong depth" : ": the depth of a frame without depth was touched"));
        }
        release = released[slot] = signal + 1;
        check_hr(host.queue->Signal(color.fence.Get(), release), "ID3D12CommandQueue::Signal");
    };
    for (uint32_t i = 0; i < 4 * kSlots; ++i) step(i % kSlots, i + 1, i < kSlots || i % 2 == 0);
    std::printf("[warp]   %u frames over %u slots: colour and depth are byte for byte right\n", 4 * kSlots, kSlots);

    // The host is not done with slot 0 yet: the GPU must wait for it, and the plugin must not.
    const uint64_t late = release + 2;
    guest.draw(50);
    signal = relay_next_fence_value(late, release);
    const ULONGLONG start = GetTickCount64();
    require(guest.copy(make_frame(0, late, signal, true)), "copy: " + plugin_error());
    const ULONGLONG took = GetTickCount64() - start;
    Sleep(100);
    require(color.fence->GetCompletedValue() < late, "the copy did not wait for the host's release");
    require(host.read(color.slots[0].Get(), DXGI_FORMAT_R8G8B8A8_UNORM) != pattern(50), "the slot was written too early");
    check_hr(color.fence->Signal(late), "ID3D12Fence::Signal");
    Host::wait_for(color.fence.Get(), signal, "the plugin after a late release");
    require(host.read(color.slots[0].Get(), DXGI_FORMAT_R8G8B8A8_UNORM) == pattern(50), "wrong colour after a late release");
    require(took < 2000, "the plugin blocked for " + std::to_string(took) + " ms");
    std::printf("[warp]   a late release is waited for on the GPU (the call took %llu ms)\n", took);
    release = signal + 1;
    check_hr(color.fence->Signal(release), "ID3D12Fence::Signal");

    // Refused frames signal nothing.
    expect_error(guest.copy(make_frame(0, 0, signal, false)), "is not above");
    expect_error(guest.copy(make_frame(0, release + 2, release + 1, false)), "is not above");
    expect_error(guest.copy(make_frame(kSlots, 0, release + 1, false)), "Slot 3 is not open");
    relay_unity_close_rings(1);
    expect_error(guest.copy(make_frame(0, 0, release + 1, true)), "The depth ring is not open");
    Sleep(50);
    require(color.fence->GetCompletedValue() == release, "a refused frame signalled the fence");
    in_slot[1].clear();
    step(1, 60, false);  // The colour goes on without the depth ring.
    relay_unity_close_rings(0);
    expect_error(guest.copy(make_frame(0, 0, release + 1, false)), "Slot 0 is not open");

    // A second ring after the first has a fence of its own that starts again at 0.
    Surface again(host, false);
    require(relay_unity_open_ring(&again.wire, 0), plugin_error());
    require(guest.copy(make_frame(2, 0, 1, false)), "copy into a second ring: " + plugin_error());
    Host::wait_for(again.fence.Get(), 1, "the second ring");
}

}  // namespace

int main() {
    std::setvbuf(stdout, nullptr, _IONBF, 0);
    int wrong = 0;
    const std::pair<const char *, void (*)(Host &)> parts[] = {
        {"device and textures", test_device},
        {"render events", test_events},
        {"refused surfaces", test_refusals},
        {"frames", test_frames},
    };
    for (const auto &part : parts) {
        std::string result = "PASS";
        try {
            Host host;
            part.second(host);
        } catch (const std::exception &e) {
            result = std::string("FAIL: ") + e.what();
            ++wrong;
        }
        relay_unity_close_device();
        std::printf("[warp] %s: %s\n", part.first, result.c_str());
    }
    std::printf("[warp] %s [SW: WARP]\n", wrong == 0 ? "PASS: Direct3D 11 copies into Direct3D 12 textures" : "FAIL");
    return wrong == 0 ? 0 : 1;
}
