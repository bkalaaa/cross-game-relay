// Native regression test for RelayD3D12Interop on the WARP software adapter (no GPU, no Godot).
// Reproduces the resource setup of a real Step 2B session: a Godot-style R8G8B8A8_TYPELESS render
// target that was last sampled, copied into a shared 3-slot R8G8B8A8_UNORM ring. It runs once per
// barrier model Godot can use: legacy (PIXEL_SHADER_RESOURCE state) and, when the device supports
// it, enhanced (SHADER_RESOURCE layout).
// Built and run by `build_win64.ps1 -WarpTest`. Validates correctness only, never speed [SW: WARP].

// The extension keeps everything in an anonymous namespace, so include it as one translation unit.
// RelayD3D12Interop's own methods never touch g_api, so no Godot runtime is needed.
#include "relay_d3d12_interop.cpp"

#include <d3d12sdklayers.h>
#include <dxgi1_4.h>

#include <stdexcept>

namespace {

constexpr UINT kWidth = 67; // Deliberately not a multiple of the 256-byte row pitch.
constexpr UINT kHeight = 41;
constexpr UINT kSlots = 3;
constexpr UINT kRounds = 2;
constexpr UINT kDepthSeed = 100;
constexpr UINT kRowPitch = (kWidth * 4 + D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1) &
    ~static_cast<UINT>(D3D12_TEXTURE_DATA_PITCH_ALIGNMENT - 1);
constexpr DWORD kTimeoutMs = 10000;

void require(bool ok, const std::string &what) {
    if (!ok) {
        throw std::runtime_error(what);
    }
}

void check_hr(HRESULT hr, const char *op) {
    require(SUCCEEDED(hr), format_hresult(op, hr));
}

int64_t to_i64(const void *ptr) {
    return static_cast<int64_t>(reinterpret_cast<uintptr_t>(ptr));
}

uint8_t pattern_byte(UINT seed, UINT x, UINT y, UINT channel) {
    return static_cast<uint8_t>(x * 3 + y * 7 + channel * 61 + seed * 37);
}

// A texture and the barrier model it was created for; the two must never be mixed on one texture.
struct SourceTexture {
    ID3D12Resource *res = nullptr;
    bool enhanced = false;
};

// Process-lifetime COM objects are intentionally not released: the process exits right after.
struct WarpFixture {
    ID3D12Device *device = nullptr;
    ID3D12CommandQueue *queue = nullptr;
    ID3D12CommandAllocator *alloc = nullptr;
    ID3D12GraphicsCommandList *list = nullptr;
    ID3D12Device10 *device10 = nullptr; // Set together with list7 when enhanced barriers work.
    ID3D12GraphicsCommandList7 *list7 = nullptr;
    ID3D12InfoQueue *info_queue = nullptr; // Set when the D3D12 debug layer is on.
    ID3D12Fence *idle_fence = nullptr;
    UINT64 idle_value = 0;
    ID3D12Resource *upload = nullptr;
    ID3D12Resource *readback = nullptr;

    WarpFixture() {
        ID3D12Debug *debug = nullptr;
        if (SUCCEEDED(D3D12GetDebugInterface(IID_PPV_ARGS(&debug))) && debug != nullptr) {
            debug->EnableDebugLayer();
        }
        IDXGIFactory4 *factory = nullptr;
        check_hr(CreateDXGIFactory1(IID_PPV_ARGS(&factory)), "CreateDXGIFactory1");
        IDXGIAdapter *warp = nullptr;
        check_hr(factory->EnumWarpAdapter(IID_PPV_ARGS(&warp)), "EnumWarpAdapter");
        check_hr(D3D12CreateDevice(warp, D3D_FEATURE_LEVEL_11_0, IID_PPV_ARGS(&device)), "D3D12CreateDevice(WARP)");
        if (debug != nullptr) {
            check_hr(device->QueryInterface(IID_PPV_ARGS(&info_queue)), "QueryInterface(ID3D12InfoQueue)");
            check_hr(info_queue->SetMessageCountLimit(~static_cast<UINT64>(0)), "SetMessageCountLimit");
        }
        D3D12_COMMAND_QUEUE_DESC queue_desc = {};
        queue_desc.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
        check_hr(device->CreateCommandQueue(&queue_desc, IID_PPV_ARGS(&queue)), "CreateCommandQueue");
        check_hr(
            device->CreateCommandAllocator(D3D12_COMMAND_LIST_TYPE_DIRECT, IID_PPV_ARGS(&alloc)),
            "CreateCommandAllocator"
        );
        check_hr(
            device->CreateCommandList(0, D3D12_COMMAND_LIST_TYPE_DIRECT, alloc, nullptr, IID_PPV_ARGS(&list)),
            "CreateCommandList"
        );
        check_hr(list->Close(), "CommandList::Close");
        D3D12_FEATURE_DATA_D3D12_OPTIONS12 options12 = {};
        if (SUCCEEDED(device->CheckFeatureSupport(D3D12_FEATURE_D3D12_OPTIONS12, &options12, sizeof(options12))) &&
            options12.EnhancedBarriersSupported) {
            check_hr(device->QueryInterface(IID_PPV_ARGS(&device10)), "QueryInterface(ID3D12Device10)");
            check_hr(list->QueryInterface(IID_PPV_ARGS(&list7)), "QueryInterface(ID3D12GraphicsCommandList7)");
        }
        check_hr(device->CreateFence(0, D3D12_FENCE_FLAG_NONE, IID_PPV_ARGS(&idle_fence)), "CreateFence(idle)");
        upload = create_buffer(D3D12_HEAP_TYPE_UPLOAD, D3D12_RESOURCE_STATE_GENERIC_READ);
        readback = create_buffer(D3D12_HEAP_TYPE_READBACK, D3D12_RESOURCE_STATE_COPY_DEST);
    }

    ID3D12Resource *create_buffer(D3D12_HEAP_TYPE heap_type, D3D12_RESOURCE_STATES state) {
        D3D12_HEAP_PROPERTIES heap = {};
        heap.Type = heap_type;
        D3D12_RESOURCE_DESC desc = {};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER;
        desc.Width = static_cast<UINT64>(kRowPitch) * kHeight;
        desc.Height = 1;
        desc.DepthOrArraySize = 1;
        desc.MipLevels = 1;
        desc.SampleDesc.Count = 1;
        desc.Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR;
        ID3D12Resource *res = nullptr;
        check_hr(
            device->CreateCommittedResource(
                &heap, D3D12_HEAP_FLAG_NONE, &desc, state, nullptr, IID_PPV_ARGS(&res)
            ),
            "CreateCommittedResource(buffer)"
        );
        return res;
    }

    ID3D12Resource *create_texture(
        UINT width,
        UINT height,
        DXGI_FORMAT format,
        D3D12_HEAP_FLAGS heap_flags,
        D3D12_RESOURCE_FLAGS flags,
        D3D12_RESOURCE_STATES state
    ) {
        D3D12_HEAP_PROPERTIES heap = {};
        heap.Type = D3D12_HEAP_TYPE_DEFAULT;
        D3D12_RESOURCE_DESC desc = {};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        desc.Width = width;
        desc.Height = height;
        desc.DepthOrArraySize = 1;
        desc.MipLevels = 1;
        desc.Format = format;
        desc.SampleDesc.Count = 1;
        desc.Flags = flags;
        ID3D12Resource *res = nullptr;
        check_hr(
            device->CreateCommittedResource(&heap, heap_flags, &desc, state, nullptr, IID_PPV_ARGS(&res)),
            "CreateCommittedResource(texture)"
        );
        return res;
    }

    // Same source flavour as a Godot D3D12 render target, in the state sampling leaves it in.
    SourceTexture create_source(UINT width, UINT height, DXGI_FORMAT format, bool enhanced) {
        SourceTexture src;
        src.enhanced = enhanced;
        if (!enhanced) {
            src.res = create_texture(
                width,
                height,
                format,
                D3D12_HEAP_FLAG_NONE,
                D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET,
                D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE
            );
            return src;
        }
        D3D12_HEAP_PROPERTIES heap = {};
        heap.Type = D3D12_HEAP_TYPE_DEFAULT;
        D3D12_RESOURCE_DESC1 desc = {};
        desc.Dimension = D3D12_RESOURCE_DIMENSION_TEXTURE2D;
        desc.Width = width;
        desc.Height = height;
        desc.DepthOrArraySize = 1;
        desc.MipLevels = 1;
        desc.Format = format;
        desc.SampleDesc.Count = 1;
        desc.Flags = D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET;
        check_hr(
            device10->CreateCommittedResource3(
                &heap,
                D3D12_HEAP_FLAG_NONE,
                &desc,
                D3D12_BARRIER_LAYOUT_UNDEFINED,
                nullptr,
                nullptr,
                0,
                nullptr,
                IID_PPV_ARGS(&src.res)
            ),
            "CreateCommittedResource3(source)"
        );
        D3D12_TEXTURE_BARRIER barrier = {};
        barrier.SyncBefore = D3D12_BARRIER_SYNC_NONE;
        barrier.SyncAfter = D3D12_BARRIER_SYNC_ALL_SHADING;
        barrier.AccessBefore = D3D12_BARRIER_ACCESS_NO_ACCESS;
        barrier.AccessAfter = D3D12_BARRIER_ACCESS_SHADER_RESOURCE;
        barrier.LayoutBefore = D3D12_BARRIER_LAYOUT_UNDEFINED;
        barrier.LayoutAfter = D3D12_BARRIER_LAYOUT_SHADER_RESOURCE;
        barrier.Flags = D3D12_TEXTURE_BARRIER_FLAG_DISCARD;
        begin();
        texture_barrier(src.res, barrier);
        submit_and_wait();
        return src;
    }

    void begin() {
        check_hr(alloc->Reset(), "CommandAllocator::Reset");
        check_hr(list->Reset(alloc, nullptr), "CommandList::Reset");
    }

    void submit_and_wait() {
        check_hr(list->Close(), "CommandList::Close");
        ID3D12CommandList *lists[1] = {list};
        queue->ExecuteCommandLists(1, lists);
        check_hr(queue->Signal(idle_fence, ++idle_value), "CommandQueue::Signal(idle)");
        wait_fence_cpu(idle_fence, idle_value, "idle fence");
    }

    static void wait_fence_cpu(ID3D12Fence *fence, UINT64 value, const char *what) {
        const ULONGLONG deadline = GetTickCount64() + kTimeoutMs;
        while (fence->GetCompletedValue() < value) {
            require(GetTickCount64() < deadline, std::string("Timed out waiting for ") + what);
            Sleep(1);
        }
        require(fence->GetCompletedValue() != kDeviceRemovedFenceValue, "D3D12 device removed");
    }

    void texture_barrier(ID3D12Resource *res, D3D12_TEXTURE_BARRIER barrier) {
        barrier.pResource = res;
        barrier.Subresources.IndexOrFirstMipLevel = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        D3D12_BARRIER_GROUP group = {};
        group.Type = D3D12_BARRIER_TYPE_TEXTURE;
        group.NumBarriers = 1;
        group.pTextureBarriers = &barrier;
        list7->Barrier(1, &group);
    }

    // Stands in for Godot's own barriers around one copy that uses the sampled source texture.
    void source_barrier(const SourceTexture &src, bool to_copy, bool copy_writes) {
        if (src.enhanced) {
            const D3D12_BARRIER_ACCESS copy_access =
                copy_writes ? D3D12_BARRIER_ACCESS_COPY_DEST : D3D12_BARRIER_ACCESS_COPY_SOURCE;
            const D3D12_BARRIER_LAYOUT copy_layout =
                copy_writes ? D3D12_BARRIER_LAYOUT_COPY_DEST : D3D12_BARRIER_LAYOUT_COPY_SOURCE;
            D3D12_TEXTURE_BARRIER barrier = {};
            barrier.SyncBefore = to_copy ? D3D12_BARRIER_SYNC_ALL_SHADING : D3D12_BARRIER_SYNC_COPY;
            barrier.SyncAfter = to_copy ? D3D12_BARRIER_SYNC_COPY : D3D12_BARRIER_SYNC_ALL_SHADING;
            barrier.AccessBefore = to_copy ? D3D12_BARRIER_ACCESS_SHADER_RESOURCE : copy_access;
            barrier.AccessAfter = to_copy ? copy_access : D3D12_BARRIER_ACCESS_SHADER_RESOURCE;
            barrier.LayoutBefore = to_copy ? D3D12_BARRIER_LAYOUT_SHADER_RESOURCE : copy_layout;
            barrier.LayoutAfter = to_copy ? copy_layout : D3D12_BARRIER_LAYOUT_SHADER_RESOURCE;
            texture_barrier(src.res, barrier);
            return;
        }
        const D3D12_RESOURCE_STATES copy_state =
            copy_writes ? D3D12_RESOURCE_STATE_COPY_DEST : D3D12_RESOURCE_STATE_COPY_SOURCE;
        D3D12_RESOURCE_BARRIER barrier = {};
        barrier.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION;
        barrier.Transition.pResource = src.res;
        barrier.Transition.Subresource = D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES;
        barrier.Transition.StateBefore = to_copy ? D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE : copy_state;
        barrier.Transition.StateAfter = to_copy ? copy_state : D3D12_RESOURCE_STATE_PIXEL_SHADER_RESOURCE;
        list->ResourceBarrier(1, &barrier);
    }

    // Fails on every ERROR or CORRUPTION message the debug layer stored since the last call.
    void require_no_debug_errors(const std::string &label) {
        if (info_queue == nullptr) {
            return;
        }
        std::string errors;
        const UINT64 count = info_queue->GetNumStoredMessages();
        for (UINT64 i = 0; i < count; ++i) {
            SIZE_T size = 0;
            check_hr(info_queue->GetMessage(i, nullptr, &size), "ID3D12InfoQueue::GetMessage(size)");
            std::vector<UINT64> storage(size / sizeof(UINT64) + 1); // 8-byte aligned.
            auto *msg = reinterpret_cast<D3D12_MESSAGE *>(storage.data());
            check_hr(info_queue->GetMessage(i, msg, &size), "ID3D12InfoQueue::GetMessage");
            if (msg->Severity == D3D12_MESSAGE_SEVERITY_ERROR || msg->Severity == D3D12_MESSAGE_SEVERITY_CORRUPTION) {
                errors += std::string("\n  ") + msg->pDescription;
            }
        }
        info_queue->ClearStoredMessages();
        require(errors.empty(), label + ": D3D12 debug layer errors:" + errors);
    }

    static D3D12_TEXTURE_COPY_LOCATION texture_location(ID3D12Resource *res) {
        D3D12_TEXTURE_COPY_LOCATION loc = {};
        loc.pResource = res;
        loc.Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX;
        return loc;
    }

    static D3D12_TEXTURE_COPY_LOCATION buffer_location(
        ID3D12Resource *res, DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UNORM
    ) {
        D3D12_TEXTURE_COPY_LOCATION loc = {};
        loc.pResource = res;
        loc.Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT;
        loc.PlacedFootprint.Footprint.Format = format;
        loc.PlacedFootprint.Footprint.Width = kWidth;
        loc.PlacedFootprint.Footprint.Height = kHeight;
        loc.PlacedFootprint.Footprint.Depth = 1;
        loc.PlacedFootprint.Footprint.RowPitch = kRowPitch;
        return loc;
    }

    void fill_source(const SourceTexture &src, UINT seed) {
        uint8_t *data = nullptr;
        check_hr(upload->Map(0, nullptr, reinterpret_cast<void **>(&data)), "Map(upload)");
        for (UINT y = 0; y < kHeight; ++y) {
            for (UINT x = 0; x < kWidth; ++x) {
                for (UINT c = 0; c < 4; ++c) {
                    data[y * kRowPitch + x * 4 + c] = pattern_byte(seed, x, y, c);
                }
            }
        }
        upload->Unmap(0, nullptr);

        begin();
        source_barrier(src, true, true);
        const D3D12_TEXTURE_COPY_LOCATION dst_loc = texture_location(src.res);
        const D3D12_TEXTURE_COPY_LOCATION src_loc = buffer_location(upload);
        list->CopyTextureRegion(&dst_loc, 0, 0, 0, &src_loc, nullptr);
        source_barrier(src, false, true);
        submit_and_wait();
    }

    // Slots are SIMULTANEOUS_ACCESS textures in COMMON, so they promote to COPY_SOURCE implicitly.
    void require_slot_matches(
        ID3D12Resource *slot_res, UINT seed, const std::string &label, DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UNORM
    ) {
        begin();
        copy_to_readback(slot_res, format);
        submit_and_wait();
        require_readback_matches(seed, label);
    }

    // Uses the source again exactly as Godot's next frame would, from the sampled state.
    void require_source_reusable(const SourceTexture &src, UINT seed, const std::string &label) {
        begin();
        source_barrier(src, true, false);
        copy_to_readback(src.res);
        source_barrier(src, false, false);
        submit_and_wait();
        require_readback_matches(seed, label);
    }

    void copy_to_readback(ID3D12Resource *res, DXGI_FORMAT format = DXGI_FORMAT_R8G8B8A8_UNORM) {
        const D3D12_TEXTURE_COPY_LOCATION dst_loc = buffer_location(readback, format);
        const D3D12_TEXTURE_COPY_LOCATION src_loc = texture_location(res);
        list->CopyTextureRegion(&dst_loc, 0, 0, 0, &src_loc, nullptr);
    }

    void require_readback_matches(UINT seed, const std::string &label) {
        uint8_t *data = nullptr;
        check_hr(readback->Map(0, nullptr, reinterpret_cast<void **>(&data)), "Map(readback)");
        UINT mismatches = 0;
        for (UINT y = 0; y < kHeight; ++y) {
            for (UINT x = 0; x < kWidth; ++x) {
                for (UINT c = 0; c < 4; ++c) {
                    if (data[y * kRowPitch + x * 4 + c] != pattern_byte(seed, x, y, c)) {
                        ++mismatches;
                    }
                }
            }
        }
        const D3D12_RANGE nothing_written = {0, 0};
        readback->Unmap(0, &nothing_written);
        require(mismatches == 0, label + ": " + std::to_string(mismatches) + " bytes differ from the pattern");
    }
};

void require_rejected(
    RelayD3D12Interop &interop,
    ID3D12Fence *fence,
    ID3D12Resource *src,
    UINT width,
    UINT height,
    const std::string &expected_error
) {
    const UINT64 before = fence->GetCompletedValue();
    const int64_t write_fence = static_cast<int64_t>(before) + 1;
    const bool copied = interop.copy_texture_and_signal(to_i64(src), 0, width, height, write_fence, 0);
    require(!copied, "Copy was accepted but should fail with: " + expected_error);
    const std::string err = interop.get_last_error();
    require(err.find(expected_error) != std::string::npos, "Expected '" + expected_error + "' in error: " + err);
    require(fence->GetCompletedValue() == before, "Rejected copy still signaled the shared fence");
    std::printf("[warp] rejected as expected: %s\n", err.c_str());
}

// Host side: same resource and heap flags as relay/transport/d3d12_ring.py.
std::vector<int64_t> create_shared_slots(
    WarpFixture &gpu, DXGI_FORMAT format, UINT height, ID3D12Resource *(&slots)[kSlots]
) {
    std::vector<int64_t> handles;
    for (UINT i = 0; i < kSlots; ++i) {
        slots[i] = gpu.create_texture(
            kWidth,
            height,
            format,
            D3D12_HEAP_FLAG_SHARED,
            D3D12_RESOURCE_FLAG_ALLOW_RENDER_TARGET | D3D12_RESOURCE_FLAG_ALLOW_SIMULTANEOUS_ACCESS,
            D3D12_RESOURCE_STATE_COMMON
        );
        HANDLE handle = nullptr;
        check_hr(
            gpu.device->CreateSharedHandle(slots[i], nullptr, GENERIC_ALL, nullptr, &handle),
            "CreateSharedHandle(slot)"
        );
        handles.push_back(to_i64(handle));
    }
    return handles;
}

void require_depth_ring_refused(RelayD3D12Interop &interop, const std::vector<int64_t> &handles, const char *why) {
    require(!interop.open_depth_ring(handles), std::string("open_depth_ring should fail with: ") + why);
    const std::string err = interop.get_last_error();
    require(err.find(why) != std::string::npos, std::string("Expected '") + why + "' in error: " + err);
    std::printf("[warp] rejected as expected: %s\n", err.c_str());
}

// One full producer session; enhanced selects the barrier model of both the source and the interop.
void run_session(WarpFixture &gpu, bool enhanced) {
    const std::string model = enhanced ? "enhanced barriers" : "legacy barriers";

    ID3D12Resource *slots[kSlots] = {};
    ID3D12Resource *depth_slots[kSlots] = {};
    std::vector<int64_t> slot_handles = create_shared_slots(gpu, DXGI_FORMAT_R8G8B8A8_UNORM, kHeight, slots);
    ID3D12Fence *shared_fence = nullptr;
    check_hr(gpu.device->CreateFence(0, D3D12_FENCE_FLAG_SHARED, IID_PPV_ARGS(&shared_fence)), "CreateFence(shared)");
    HANDLE fence_handle = nullptr;
    check_hr(
        gpu.device->CreateSharedHandle(shared_fence, nullptr, GENERIC_ALL, nullptr, &fence_handle),
        "CreateSharedHandle(fence)"
    );

    // Producer side: the real extension class. open_shared_ring() takes ownership of the handles.
    RelayD3D12Interop interop;
    const bool init_ok = interop.init_from_device(to_i64(gpu.device), to_i64(gpu.queue));
    require(init_ok, "init_from_device: " + interop.get_last_error());
    require(!interop.get_adapter_luid().empty(), "Empty adapter LUID");
    require(
        interop.uses_enhanced_barriers() == (gpu.list7 != nullptr),
        "init_from_device chose a different barrier model than Godot would on this device"
    );
    if (!enhanced) {
        interop.use_legacy_barriers_for_test();
    }
    const size_t opened = interop.open_shared_ring(slot_handles, to_i64(fence_handle)).size();
    require(opened == kSlots, "open_shared_ring: " + interop.get_last_error());

    const SourceTexture src = gpu.create_source(kWidth, kHeight, DXGI_FORMAT_R8G8B8A8_TYPELESS, enhanced);
    // The depth pass's output: float32 bits in an RGBA8 render target.
    const SourceTexture depth_src = gpu.create_source(kWidth, kHeight, DXGI_FORMAT_R8G8B8A8_TYPELESS, enhanced);
    require(
        !interop.copy_frame_and_signal(to_i64(src.res), to_i64(depth_src.res), 0, kWidth, kHeight, 1, 0) &&
            shared_fence->GetCompletedValue() == 0,
        "Depth was accepted without a depth ring"
    );
    require_depth_ring_refused(
        interop,
        create_shared_slots(gpu, DXGI_FORMAT_R8G8B8A8_UNORM, kHeight, depth_slots),
        "requires R32_FLOAT textures"
    );
    require_depth_ring_refused(
        interop,
        create_shared_slots(gpu, DXGI_FORMAT_R32_FLOAT, kHeight - 1, depth_slots),
        "of the colour ring's size"
    );
    require_depth_ring_refused(interop, {}, "one handle per slot");
    require(
        interop.open_depth_ring(create_shared_slots(gpu, DXGI_FORMAT_R32_FLOAT, kHeight, depth_slots)),
        "open_depth_ring: " + interop.get_last_error()
    );
    UINT64 write_fence = 1;
    UINT64 release_fence = 0;
    UINT depth_seeds[kSlots] = {};
    for (UINT round = 0; round < kRounds; ++round) {
        for (UINT slot = 0; slot < kSlots; ++slot) {
            const UINT seed = round * kSlots + slot + 1;
            const std::string label = model + " round " + std::to_string(round) + " slot " + std::to_string(slot);
            gpu.fill_source(src, seed);
            // Every second frame asks for no depth. Its slot of the depth plane must stay untouched.
            const bool with_depth = seed % 2 == 1;
            gpu.fill_source(depth_src, seed + kDepthSeed);
            const bool copied = interop.copy_frame_and_signal(
                to_i64(src.res),
                with_depth ? to_i64(depth_src.res) : 0,
                slot,
                kWidth,
                kHeight,
                static_cast<int64_t>(write_fence),
                static_cast<int64_t>(release_fence)
            );
            require(copied, label + ": " + interop.get_last_error());
            if (release_fence > 0) {
                // The host has not released yet, so the producer's GPU-side wait must hold the copy.
                Sleep(20);
                require(
                    shared_fence->GetCompletedValue() < release_fence,
                    label + ": copy did not wait for the release fence"
                );
                check_hr(shared_fence->Signal(release_fence), "Fence::Signal(release)");
            }
            WarpFixture::wait_fence_cpu(shared_fence, write_fence, "shared write fence");
            gpu.require_slot_matches(slots[slot], seed, label + " (slot)");
            gpu.require_source_reusable(src, seed, label + " (source after copy)");
            if (with_depth) {
                depth_seeds[slot] = seed + kDepthSeed;
            }
            if (depth_seeds[slot] != 0) {
                gpu.require_slot_matches(depth_slots[slot], depth_seeds[slot], label + " (depth slot)", DXGI_FORMAT_R32_FLOAT);
            }
            gpu.require_source_reusable(depth_src, seed + kDepthSeed, label + " (depth source after copy)");
            release_fence = write_fence + 1;
            write_fence += 2;
        }
    }
    std::printf("[warp] %s: %u copies matched byte for byte, colour and depth\n", model.c_str(), kRounds * kSlots);

    // A depth source of another size would leave a part of an older frame in the slot.
    require(
        !interop.copy_frame_and_signal(
            to_i64(src.res),
            to_i64(gpu.create_source(kWidth - 3, kHeight, DXGI_FORMAT_R8G8B8A8_TYPELESS, enhanced).res),
            0,
            kWidth,
            kHeight,
            static_cast<int64_t>(write_fence),
            0
        ) && shared_fence->GetCompletedValue() < write_fence,
        "A depth source of the wrong size was accepted"
    );
    std::printf("[warp] rejected as expected: %s\n", interop.get_last_error().c_str());
    // The colour ring goes on without its depth plane.
    interop.close_depth_ring();
    gpu.fill_source(src, 99);
    require(
        interop.copy_texture_and_signal(
            to_i64(src.res), 0, kWidth, kHeight, static_cast<int64_t>(write_fence), 0
        ),
        "Colour copy after close_depth_ring: " + interop.get_last_error()
    );
    WarpFixture::wait_fence_cpu(shared_fence, write_fence, "shared write fence");
    gpu.require_slot_matches(slots[0], 99, model + " after close_depth_ring");

    require_rejected(
        interop,
        shared_fence,
        gpu.create_source(kWidth, kHeight, DXGI_FORMAT_B8G8R8A8_UNORM, enhanced).res,
        kWidth,
        kHeight,
        "format mismatch: src=87 dst=28"
    );
    require_rejected(
        interop,
        shared_fence,
        gpu.create_source(kWidth, kHeight, DXGI_FORMAT_R8G8B8A8_SNORM, enhanced).res,
        kWidth,
        kHeight,
        "format mismatch: src=31 dst=28"
    );
    // A source smaller than the ring is what a clamped 1920x1080 window would produce.
    require_rejected(
        interop,
        shared_fence,
        gpu.create_source(kWidth - 3, kHeight - 2, DXGI_FORMAT_R8G8B8A8_TYPELESS, enhanced).res,
        kWidth,
        kHeight,
        "requested=67x41 src=64x39 dst=67x41"
    );
    require_rejected(interop, shared_fence, src.res, kWidth + 1, kHeight, "requested=68x41 src=67x41 dst=67x41");
    interop.close_ring();
    gpu.require_no_debug_errors(model);
}

void run_test() {
    WarpFixture gpu;
    std::printf("[warp] D3D12 debug layer: %s\n", gpu.info_queue != nullptr ? "on" : "off (not installed)");
    run_session(gpu, false);
    if (gpu.list7 != nullptr) {
        run_session(gpu, true);
    } else {
        std::printf("[warp] enhanced barriers: NOT RUN (OPTIONS12 reports no support on this device)\n");
    }
}

} // namespace

int main() {
    try {
        run_test();
    } catch (const std::exception &exc) {
        std::printf("[warp] FAIL: %s\n", exc.what());
        return 1;
    }
    std::printf("[warp] PASS: RelayD3D12Interop colour and depth copy, fence and rejection checks [SW: WARP]\n");
    return 0;
}
