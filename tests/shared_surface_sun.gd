# The real Godot adapter with a double of its D3D12 extension (see shared_surface_doubles.py). The double
# takes the same native texture pointers as the extension. It looks up which viewport they belong to, so a
# wrong one fails, and writes that texture to the file behind the slot's handle.
extends "res://world.gd"

class OldInterop extends RefCounted:
    var main: SceneTree
    var dir := OS.get_environment("RELAY_TEST_SHARED_DIR")
    var slots := PackedInt64Array()
    var fence := 0
    var error := ""

    func get_adapter_luid() -> String:
        return "0x00000000_0x00014a3c"

    func get_last_error() -> String:
        return error

    func open_shared_ring(handles: PackedInt64Array, fence_handle: int) -> PackedInt64Array:
        slots = handles
        fence = fence_handle
        for handle in handles:
            _close(handle)
        _close(fence_handle)
        return handles

    func copy_texture_and_signal(src: int, slot: int, w: int, h: int, write_fence: int, wait_value: int) -> bool:
        return _copy(src, "scene_viewport", slots, slot, w, h) and _signal(write_fence, wait_value)

    func wait_fence(_value: int) -> bool:
        return true

    func signal_fence(value: int) -> bool:
        return _signal(value, 0)

    func close_ring() -> void:
        slots.clear()

    func _path(handle: int) -> String:
        return "%s/%04x.bin" % [dir, handle >> 4]

    func _close(handle: int) -> void:
        var path = dir + "/closed.log"
        var log = FileAccess.open(path, FileAccess.READ_WRITE if FileAccess.file_exists(path) else FileAccess.WRITE)
        log.seek_end()
        log.store_line("0x%x" % handle)

    func _copy(src: int, viewport: String, into: PackedInt64Array, slot: int, w: int, h: int) -> bool:
        var rd: RenderingDevice = main.gpu_rd
        var rid = RenderingServer.texture_get_rd_texture(main.get(viewport).get_texture().get_rid())
        var format = rd.texture_get_format(rid)
        if src == 0 or src != rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_TEXTURE, rid, 0):
            error = "the source is not the texture of " + viewport
        elif format.format != RenderingDevice.DATA_FORMAT_R8G8B8A8_UNORM or format.width != w or format.height != h:
            error = "%s is not RGBA8 of the slot's size" % viewport
        else:
            FileAccess.open(_path(into[slot]), FileAccess.WRITE).store_buffer(rd.texture_get_data(rid, 0))
            return true
        return false

    func _signal(value: int, wait_value: int) -> bool:
        var file = FileAccess.open(_path(fence), FileAccess.READ_WRITE)
        if file.get_64() < wait_value:
            error = "the GPU would wait for a fence value that nobody has signalled"
            return false
        file.seek(0)
        file.store_64(value)
        return true

class Interop extends OldInterop:
    var depth_slots := PackedInt64Array()

    func get_interop_version() -> int:
        return 2

    func open_depth_ring(handles: PackedInt64Array) -> bool:
        depth_slots = PackedInt64Array()
        for handle in handles:
            _close(handle)
        if handles.size() != slots.size() or OS.get_environment("RELAY_TEST_DEPTH_PROBLEM") == "import":
            error = "open_depth_ring refused the handles"
            return false
        depth_slots = handles
        return true

    func close_ring() -> void:
        super()
        depth_slots.clear()

    func copy_frame_and_signal(
        src: int, depth: int, slot: int, w: int, h: int, write_fence: int, wait_value: int
    ) -> bool:
        if OS.get_environment("RELAY_TEST_DEPTH_PROBLEM") == "copy":
            error = "no depth copy today"
            return false
        return (
            _copy(depth, "depth_out", depth_slots, slot, w, h)
            and copy_texture_and_signal(src, slot, w, h, write_fence, wait_value)
        )

func _try_init_gpu_interop() -> void:
    var old = OS.get_environment("RELAY_TEST_DEPTH_PROBLEM") == "old_build"
    var interop = OldInterop.new() if old else Interop.new()
    interop.main = self
    _use_gpu_interop(interop, RenderingServer.get_rendering_device())
