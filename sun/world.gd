extends SceneTree
var peer = StreamPeerTCP.new()
var camera = Camera3D.new()
var scene_viewport: SubViewport = null
var gems = []
var spinning = []
var score = 0
var ready_to_render = true
var buffer := ""
var serial = 0
var req_telemetry = false
var t_req_start_us = 0
var last_ipc_send_us = 0
var frames_drawn = 0
var target_width = 640
var target_height = 360
var cli_port = 0
var meta_out = ""
var v02_mode = false
var auth_token = ""
var relay_host = "127.0.0.1"
var relay_port = 0
var adapter_id = "sun"
var handshake_done = false
var req_debug_barcode = false
var rx_buf := PackedByteArray()
const MAX_CONTROL_MSG = 1048576
const ERR_HANDLE_IMPORT = 2002
const BARCODE_BITS = 16
const BARCODE_ROW_HEIGHT = 8
var gpu_interop = null
var gpu_rd: RenderingDevice = null
var gpu_capable = false
var gpu_active = false
var gpu_adapter_luid = ""
var gpu_surface_id = ""
var gpu_width = 0
var gpu_height = 0
var gpu_slot_ptrs := PackedInt64Array()
var gpu_slot_rd_rids: Array[RID] = []
var gpu_use_experimental_rd_copy = false
var gpu_release_fences := {}
var gpu_waited_fences := {}
var gpu_next_write_fence = 1
var req_surface_slot = -1
var req_surface_id = ""
var selected_transport = "cpu_rgb8_tcp"
var barcode_layer: CanvasLayer = null
var barcode_top_rects: Array[ColorRect] = []
var barcode_bot_rects: Array[ColorRect] = []
var barcode_w = 0
var barcode_h = 0
# Root viewport settings that project.godot controls; the SubViewport must render with the same ones.
const MIRRORED_VIEWPORT_PROPS = [
    "msaa_2d", "msaa_3d", "screen_space_aa", "use_taa", "use_debanding",
    "use_occlusion_culling", "mesh_lod_threshold", "scaling_3d_mode", "scaling_3d_scale",
    "fsr_sharpness", "texture_mipmap_bias", "anisotropic_filtering_level",
    "snap_2d_transforms_to_pixel", "snap_2d_vertices_to_pixel",
    "canvas_item_default_texture_filter", "canvas_item_default_texture_repeat",
    "positional_shadow_atlas_size", "positional_shadow_atlas_16_bits",
    "positional_shadow_atlas_quad_0", "positional_shadow_atlas_quad_1",
    "positional_shadow_atlas_quad_2", "positional_shadow_atlas_quad_3"
]

func box(pos, size, tint):
    var obj = MeshInstance3D.new()
    obj.mesh = BoxMesh.new()
    obj.mesh.size = size
    var mat = StandardMaterial3D.new()
    mat.albedo_color = Color(tint)
    obj.material_override = mat
    root.add_child(obj)
    obj.position = pos
    return obj

func _parse_user_args():
    var args = OS.get_cmdline_user_args()
    var positional = []
    var i = 0
    while i < args.size():
        var a = args[i]
        if a == "--width" and i + 1 < args.size():
            target_width = int(args[i + 1])
            i += 2
        elif a == "--height" and i + 1 < args.size():
            target_height = int(args[i + 1])
            i += 2
        elif a == "--port" and i + 1 < args.size():
            cli_port = int(args[i + 1])
            i += 2
        elif a == "--meta-out" and i + 1 < args.size():
            meta_out = args[i + 1]
            i += 2
        else:
            positional.append(a)
            i += 1
    return positional

func _write_metadata():
    if meta_out == "":
        return
    var adapter_name = RenderingServer.get_video_adapter_name()
    var adapter_vendor = RenderingServer.get_video_adapter_vendor()
    var api_version = RenderingServer.get_video_adapter_api_version()
    var rendering_device_available = RenderingServer.get_rendering_device() != null
    var ver = Engine.get_version_info()
    var meta = {
        "adapter_id": adapter_id,
        "engine": "godot",
        "engine_version": "%d.%d.%d" % [ver.major, ver.minor, ver.patch],
        "os": OS.get_name(),
        "rendering_method": ProjectSettings.get_setting("rendering/renderer/rendering_method", "unknown"),
        "video_adapter_name": adapter_name,
        "video_adapter_vendor": adapter_vendor,
        "video_adapter_api_version": api_version,
        "rendering_device_available": rendering_device_available,
        "width": target_width,
        "height": target_height,
        "vsync_mode": DisplayServer.window_get_vsync_mode()
    }
    var f = FileAccess.open(meta_out, FileAccess.WRITE)
    if f != null:
        f.store_string(JSON.stringify(meta, "  "))
        f.close()

func _send_all(bytes: PackedByteArray) -> bool:
    var total = bytes.size()
    var sent = 0
    var t_start_us = Time.get_ticks_usec()
    while sent < total:
        peer.poll()
        var status = peer.get_status()
        if status != StreamPeerTCP.STATUS_CONNECTED:
            return false
        var end_idx = mini(sent + 262144, total)
        var chunk = bytes.slice(sent, end_idx)
        var res = peer.put_partial_data(chunk)
        var err = res[0]
        var n = res[1]
        if err == ERR_BUSY:
            if Time.get_ticks_usec() - t_start_us > 5000000:
                return false
            OS.delay_usec(100)
            continue
        if err != OK:
            return false
        sent += n
        if sent < total and n == 0:
            if Time.get_ticks_usec() - t_start_us > 5000000:
                return false
            OS.delay_usec(100)
    return true

func _pump_rx():
    var avail = peer.get_available_bytes()
    if avail > 0:
        var res = peer.get_partial_data(avail)
        if res[0] == OK and res[1].size() > 0:
            rx_buf.append_array(res[1])

func _try_pop_v02_frame():
    if rx_buf.size() < 4:
        return null
    var payload_len = int(rx_buf.decode_u32(0))
    if payload_len <= 0 or payload_len > MAX_CONTROL_MSG:
        push_error("Invalid v0.2 frame length: %d" % payload_len)
        quit(1)
        return null
    if rx_buf.size() < 4 + payload_len:
        return null
    var json_bytes = rx_buf.slice(4, 4 + payload_len)
    if rx_buf.size() == 4 + payload_len:
        rx_buf = PackedByteArray()
    else:
        rx_buf = rx_buf.slice(4 + payload_len)
    var text = json_bytes.get_string_from_utf8()
    var parsed = JSON.parse_string(text)
    if parsed == null or not (parsed is Dictionary):
        push_error("Invalid v0.2 JSON payload")
        quit(1)
        return null
    return parsed

func _send_v02(msg: Dictionary, raw_payload: PackedByteArray = PackedByteArray()) -> bool:
    var json_bytes = JSON.stringify(msg).to_utf8_buffer()
    var frame_hdr = PackedByteArray()
    frame_hdr.resize(4)
    frame_hdr.encode_u32(0, json_bytes.size())
    frame_hdr.append_array(json_bytes)
    if not _send_all(frame_hdr):
        return false
    if raw_payload.size() > 0:
        if not _send_all(raw_payload):
            return false
    return true

func _stamp_barcode_rgb8(data: PackedByteArray, width: int, height: int, frame_id: int) -> PackedByteArray:
    if width < 128 or height < 16:
        return data
    var masked = frame_id & 0xFFFF
    var row_bytes = width * 3
    for bit_idx in range(16):
        var val = 255 if ((masked >> (15 - bit_idx)) & 1) != 0 else 0
        var x0 = int((bit_idx * width) / 16.0)
        var x1 = int(((bit_idx + 1) * width) / 16.0)
        for y in range(8):
            var top_off = y * row_bytes
            var bot_off = (height - 8 + y) * row_bytes
            for x in range(x0, x1):
                var px = x * 3
                data[top_off + px] = val
                data[top_off + px + 1] = val
                data[top_off + px + 2] = val
                data[bot_off + px] = val
                data[bot_off + px + 1] = val
                data[bot_off + px + 2] = val
    return data

func _tick_scene(cx: float, cy: float, cz: float, cyaw: float, t_sim: float, is_active: bool, cpitch: float = 0.0) -> void:
    camera.position = Vector3(cx, cy, cz)
    camera.rotation = Vector3(cpitch, -cyaw, 0.0)
    for i in range(spinning.size()):
        spinning[i].rotation.z = t_sim * 0.32 + i * 0.38
        spinning[i].position.z = 15 - i * 0.26
    for gem in gems:
        gem.rotation = Vector3(0.7, t_sim * 1.7, 0.7)
        gem.position.y = 1.15 + sin(t_sim * 2.0 + gem.position.x) * 0.13
        if is_active and gem.visible and Vector2(cx - gem.position.x, cz - gem.position.z).length() < 0.8:
            gem.visible = false
            score += 1

func _create_scene_viewport() -> void:
    # Render at exactly target size, independent of the OS window. Windows can clamp a decorated
    # window to the desktop work area, which is most likely why a 1920x1080 source was once smaller
    # than the ring slots.
    scene_viewport = SubViewport.new()
    for prop in MIRRORED_VIEWPORT_PROPS:
        scene_viewport.set(prop, root.get(prop))
    scene_viewport.use_hdr_2d = false # The wire contract is sRGB-encoded RGBA8 (LDR).
    scene_viewport.size = Vector2i(target_width, target_height)
    scene_viewport.render_target_update_mode = SubViewport.UPDATE_ONCE
    root.add_child(scene_viewport)
    scene_viewport.add_child(camera)
    # 3D nodes live in root's World3D, which the SubViewport shares; do not render it twice.
    root.disable_3d = true
    # REQUIRED for GPU transport, not just a preview: copy_texture_and_signal() assumes the source
    # was last used for sampling this frame: SHADER_RESOURCE layout (enhanced barriers) or
    # PIXEL_SHADER_RESOURCE state (legacy), whichever barrier model Godot uses on this device.
    # Without a consumer in the root viewport the SubViewport texture would end the frame as
    # RENDER_TARGET.
    var preview = TextureRect.new()
    preview.texture = scene_viewport.get_texture()
    preview.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
    preview.stretch_mode = TextureRect.STRETCH_SCALE
    preview.set_anchors_preset(Control.PRESET_FULL_RECT)
    root.add_child(preview)

func _request_frame() -> void:
    # The main loop draws at the end of this iteration, once it has applied the new transforms and
    # canvas changes. force_draw() here would come before that and show the previous tick.
    ready_to_render = false
    RenderingServer.frame_post_draw.connect(reply, CONNECT_ONE_SHOT)
    scene_viewport.render_target_update_mode = SubViewport.UPDATE_ONCE
    RenderingServer.render_loop_enabled = true

func _on_frame_drawn() -> void:
    # Draw only on request (ADR-022): other frames would compete for the GPU with the host and the
    # other worlds. The one exception is the first frame, which fills the window at startup.
    if not RenderingServer.render_loop_enabled:
        return # Forward+ also draws to free resources: no output, and the scene is not rendered.
    RenderingServer.render_loop_enabled = false
    frames_drawn += 1

func _initialize():
    var positional = _parse_user_args()
    if OS.has_environment("RELAY_AUTH_TOKEN") and OS.get_environment("RELAY_AUTH_TOKEN") != "":
        v02_mode = true
        auth_token = OS.get_environment("RELAY_AUTH_TOKEN")
        if OS.has_environment("RELAY_HOST") and OS.get_environment("RELAY_HOST") != "":
            relay_host = OS.get_environment("RELAY_HOST")
        if OS.has_environment("RELAY_ADAPTER_ID") and OS.get_environment("RELAY_ADAPTER_ID") != "":
            adapter_id = OS.get_environment("RELAY_ADAPTER_ID")
        var env_port = OS.get_environment("RELAY_PORT")
        relay_port = int(env_port) if env_port != "" else cli_port
        if meta_out == "" and OS.has_environment("RELAY_META_OUT"):
            meta_out = OS.get_environment("RELAY_META_OUT")
    _write_metadata()
    if v02_mode:
        peer.connect_to_host(relay_host, relay_port)
    else:
        peer.connect_to_host("127.0.0.1", int(positional[0]))
    RenderingServer.set_default_clear_color(Color("ffcc99"))
    camera.fov = 60
    camera.near = 0.025
    _create_scene_viewport()
    # Connected before any reply, so that it runs first.
    RenderingServer.frame_post_draw.connect(_on_frame_drawn)
    var light = DirectionalLight3D.new()
    light.rotation_degrees = Vector3(-55, -35, 0)
    light.light_energy = 1.45
    root.add_child(light)
    var env = Environment.new()
    env.background_mode = Environment.BG_COLOR
    env.background_color = Color("ffd2a0")
    env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
    env.ambient_light_color = Color("ffd8d2")
    env.ambient_light_energy = 0.59
    camera.environment = env
    box(Vector3(0,-0.15,15),Vector3(60,0.28,30),"c45743")
    for x in range(-3,4):
        for z in range(12):
            box(Vector3(x,0,z+0.5),Vector3(.974,.02,.974),"ffe2ab" if abs(x)<2 else "e29768")
    for side in [-1,1]:
        for i in range(6):
            var p = Vector3(4*side,0,1+i*2)
            box(p+Vector3.UP*1.9,Vector3(.58,3.8,.58),"ae433d")
            for h in [.22,3.6]:
                box(p+Vector3.UP*h,Vector3(.94,.42,.94),"ffb657")
            box(p+Vector3.UP*4.1,Vector3(.92,.4,2),"742d49")
            var peak = box(Vector3(side*(8+i*2),.4,6+i*3),Vector3(5,5+i,5),"da7060")
            peak.rotation.z = .7
    for i in range(4):
        var ob = box(Vector3(0,3,15),Vector3(4.0-i,4.0-i,.24),"ffb845" if i%2==0 else "9b354d")
        spinning.append(ob)
    for x in [-1.8,0,1.8]:
        var gem=box(Vector3(x,1,7+abs(x)),Vector3.ONE*.48,"00f6d8")
        gems.append(gem)
    if v02_mode:
        call_deferred("hello_v02")
    else:
        call_deferred("hello", positional[1])

func hello(token: String):
    while peer.get_status()==StreamPeerTCP.STATUS_CONNECTING:
        peer.poll()
        await process_frame
    peer.set_no_delay(true)
    if not _send_all(("sun " + token + "\n").to_utf8_buffer()):
        quit()
        return
    handshake_done = true

func _parse_handle(val) -> int:
    if val is int:
        return int(val)
    var s = str(val).strip_edges()
    if s.begins_with("0x") or s.begins_with("0X"):
        return s.hex_to_int()
    return int(s)

func _ensure_barcode_overlay() -> void:
    if barcode_layer != null and barcode_w == target_width and barcode_h == target_height:
        return
    if barcode_layer != null:
        barcode_layer.queue_free()
        barcode_top_rects.clear()
        barcode_bot_rects.clear()
    barcode_layer = CanvasLayer.new()
    barcode_layer.layer = 100
    barcode_layer.visible = false
    scene_viewport.add_child(barcode_layer)
    barcode_w = target_width
    barcode_h = target_height
    if target_width < BARCODE_BITS * 8 or target_height < BARCODE_ROW_HEIGHT * 2:
        return
    for bit_idx in range(BARCODE_BITS):
        var x0 = int((bit_idx * target_width) / BARCODE_BITS)
        var x1 = int(((bit_idx + 1) * target_width) / BARCODE_BITS)
        var cw = max(1, x1 - x0)
        var top_rect = ColorRect.new()
        top_rect.position = Vector2(x0, 0)
        top_rect.size = Vector2(cw, BARCODE_ROW_HEIGHT)
        top_rect.color = Color(0, 0, 0, 1)
        barcode_layer.add_child(top_rect)
        barcode_top_rects.append(top_rect)
        var bot_rect = ColorRect.new()
        bot_rect.position = Vector2(x0, target_height - BARCODE_ROW_HEIGHT)
        bot_rect.size = Vector2(cw, BARCODE_ROW_HEIGHT)
        bot_rect.color = Color(0, 0, 0, 1)
        barcode_layer.add_child(bot_rect)
        barcode_bot_rects.append(bot_rect)

func _update_barcode_overlay(frame_id: int, enabled: bool) -> void:
    if not enabled:
        if barcode_layer != null:
            barcode_layer.visible = false
        return
    _ensure_barcode_overlay()
    if barcode_top_rects.size() != BARCODE_BITS or barcode_bot_rects.size() != BARCODE_BITS:
        barcode_layer.visible = false
        return
    var masked = frame_id & 0xFFFF
    for bit_idx in range(BARCODE_BITS):
        var bit = (masked >> (BARCODE_BITS - 1 - bit_idx)) & 1
        var col = Color(1, 1, 1, 1) if bit != 0 else Color(0, 0, 0, 1)
        barcode_top_rects[bit_idx].color = col
        barcode_bot_rects[bit_idx].color = col
    barcode_layer.visible = true

func _try_init_gpu_interop() -> void:
    gpu_capable = false
    gpu_adapter_luid = ""
    if not v02_mode:
        return
    if OS.get_name() != "Windows":
        return
    if OS.get_environment("RELAY_FORCE_CPU") == "1":
        return
    if not ClassDB.class_exists("RelayD3D12Interop"):
        return
    var rd = RenderingServer.get_rendering_device()
    if rd == null:
        return
    if RenderingServer.get_current_rendering_driver_name().to_lower() != "d3d12":
        return
    var dev_ptr = int(rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_LOGICAL_DEVICE, RID(), 0))
    var queue_ptr = int(rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_COMMAND_QUEUE, RID(), 0))
    if dev_ptr == 0 or queue_ptr == 0:
        return
    var interop = ClassDB.instantiate("RelayD3D12Interop")
    if interop == null:
        return
    if not bool(interop.call("init_from_device", dev_ptr, queue_ptr)):
        push_warning("RelayD3D12Interop init_from_device failed: " + str(interop.call("get_last_error")))
        return
    var luid = str(interop.call("get_adapter_luid"))
    if luid == "":
        return
    gpu_interop = interop
    gpu_rd = rd
    gpu_adapter_luid = luid
    gpu_capable = true

func _cleanup_gpu_ring() -> void:
    if gpu_rd != null:
        for rid in gpu_slot_rd_rids:
            if rid.is_valid():
                gpu_rd.free_rid(rid)
    gpu_slot_rd_rids.clear()
    gpu_slot_ptrs = PackedInt64Array()
    if gpu_interop != null:
        gpu_interop.call("close_ring")
    gpu_active = false
    gpu_surface_id = ""
    gpu_width = 0
    gpu_height = 0
    gpu_use_experimental_rd_copy = false
    gpu_release_fences.clear()
    gpu_waited_fences.clear()
    gpu_next_write_fence = 1
    req_surface_slot = -1
    req_surface_id = ""
    if barcode_layer != null:
        barcode_layer.visible = false

func _handle_surface_init(msg: Dictionary) -> void:
    var sid = str(msg.get("surface_id", ""))
    _cleanup_gpu_ring()
    if not gpu_capable or gpu_interop == null or gpu_rd == null:
        _send_v02({
            "type": "surface_ack",
            "surface_id": sid,
            "ok": false,
            "error": "RelayD3D12Interop not initialized"
        })
        return
    var w = int(msg.get("width", 0))
    var h = int(msg.get("height", 0))
    var raw_slots = msg.get("slots", [])
    var sync_obj = msg.get("sync", {})
    if w <= 0 or h <= 0 or not (raw_slots is Array) or raw_slots.is_empty() or not (sync_obj is Dictionary):
        _send_v02({
            "type": "surface_ack",
            "surface_id": sid,
            "ok": false,
            "error": "Invalid surface_init descriptor"
        })
        return
    var slot_handles := PackedInt64Array()
    slot_handles.resize(raw_slots.size())
    for i in range(raw_slots.size()):
        var entry = raw_slots[i]
        if not (entry is Dictionary) or not entry.has("handle"):
            _send_v02({
                "type": "surface_ack",
                "surface_id": sid,
                "ok": false,
                "error": "Missing handle in surface_init slot %d" % i
            })
            return
        slot_handles[i] = _parse_handle(entry["handle"])
    var fence_handle = _parse_handle(sync_obj.get("fence_handle", 0))
    var ptrs: PackedInt64Array = gpu_interop.call("open_shared_ring", slot_handles, fence_handle)
    if ptrs.size() != slot_handles.size() or ptrs.size() == 0:
        _send_v02({
            "type": "surface_ack",
            "surface_id": sid,
            "ok": false,
            "error": str(gpu_interop.call("get_last_error"))
        })
        return

    gpu_slot_ptrs = ptrs
    # Primary path uses direct copy_texture_and_signal() on ID3D12CommandQueue to guarantee
    # strict submit-before-commit ordering (Section 4.4.1). Optional rd.texture_copy() is
    # gated behind RELAY_GODOT_EXPERIMENTAL_RD_COPY=1 because global RenderingDevice defers
    # render-graph copies until the next submission.
    gpu_use_experimental_rd_copy = (OS.get_environment("RELAY_GODOT_EXPERIMENTAL_RD_COPY") == "1")
    if gpu_use_experimental_rd_copy:
        var usage = RenderingDevice.TEXTURE_USAGE_CAN_COPY_TO_BIT | RenderingDevice.TEXTURE_USAGE_CAN_COPY_FROM_BIT
        var created_rids: Array[RID] = []
        var wrap_ok = true
        for i in range(ptrs.size()):
            var rid: RID = gpu_rd.texture_create_from_extension(
                RenderingDevice.TEXTURE_TYPE_2D,
                RenderingDevice.DATA_FORMAT_R8G8B8A8_UNORM,
                RenderingDevice.TEXTURE_SAMPLES_1,
                usage,
                ptrs[i],
                w,
                h,
                1,
                1
            )
            if not rid.is_valid():
                wrap_ok = false
                break
            created_rids.append(rid)
        if wrap_ok:
            gpu_slot_rd_rids = created_rids
        else:
            for r in created_rids:
                if r.is_valid():
                    gpu_rd.free_rid(r)
            gpu_slot_rd_rids.clear()
            gpu_use_experimental_rd_copy = false

    gpu_surface_id = sid
    gpu_width = w
    gpu_height = h
    gpu_release_fences = {}
    gpu_waited_fences = {}
    gpu_next_write_fence = 1
    gpu_active = true
    _send_v02({"type": "surface_ack", "surface_id": sid, "ok": true})

func _handle_slot_release(msg: Dictionary) -> void:
    if not gpu_active:
        return
    if msg.has("surface_id") and str(msg["surface_id"]) != gpu_surface_id:
        return
    var slot = int(msg.get("slot", -1))
    if slot < 0:
        return
    var rel_val = int(msg.get("release_fence_value", msg.get("fence_value", 0)))
    if rel_val > int(gpu_release_fences.get(slot, 0)):
        gpu_release_fences[slot] = rel_val

func _handle_surface_teardown(msg: Dictionary) -> void:
    if msg.has("surface_id") and gpu_surface_id != "" and str(msg["surface_id"]) != gpu_surface_id:
        return
    _cleanup_gpu_ring()

func _finalize() -> void:
    _cleanup_gpu_ring()
    gpu_interop = null
    gpu_rd = null

func hello_v02():
    var t_connect_start = Time.get_ticks_msec()
    while peer.get_status() == StreamPeerTCP.STATUS_CONNECTING:
        peer.poll()
        if Time.get_ticks_msec() - t_connect_start > 10000:
            quit(1)
            return
        await process_frame
    if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
        quit(1)
        return
    peer.set_no_delay(true)
    _try_init_gpu_interop()
    var ver = Engine.get_version_info()
    var transports = ["gpu_win32_nt", "cpu_rgb8_tcp"] if gpu_capable else ["cpu_rgb8_tcp"]
    var sync_kinds = ["d3d12_fence"] if gpu_capable else []
    var hello_msg = {
        "type": "hello",
        "protocol_version": "0.2.0",
        "adapter_id": adapter_id,
        "token": auth_token,
        "pid": int(OS.get_process_id()),
        "engine": {
            "name": "godot",
            "version": "%d.%d.%d" % [ver.major, ver.minor, ver.patch]
        },
        "capabilities": {
            "transports": transports,
            "sync_kinds": sync_kinds,
            "origin": "top_left",
            "colorspace": "srgb_encoded_unorm",
            "depth_plane": false,
            "depth_formats": [],
            "oblique_clip": [],
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
            "max_resolution": [1920, 1080]
        },
        "theme": {"title": "SOL   /   GODOT"}
    }
    if gpu_capable and gpu_adapter_luid != "":
        hello_msg["adapter_luid"] = gpu_adapter_luid
    if not _send_v02(hello_msg):
        quit(1)
        return
    var t_ack_start = Time.get_ticks_msec()
    var ack = null
    while ack == null:
        peer.poll()
        if peer.get_status() != StreamPeerTCP.STATUS_CONNECTED:
            quit(1)
            return
        _pump_rx()
        ack = _try_pop_v02_frame()
        if ack != null:
            break
        if Time.get_ticks_msec() - t_ack_start > 5000:
            quit(1)
            return
        await process_frame
    if not bool(ack.get("accepted", false)):
        quit(1)
        return
    selected_transport = str(ack.get("selected_transport", "cpu_rgb8_tcp"))
    if selected_transport != "gpu_win32_nt":
        gpu_active = false
    handshake_done = true

func _process(_dt):
    peer.poll()
    if peer.get_status() in [StreamPeerTCP.STATUS_NONE, StreamPeerTCP.STATUS_ERROR]:
        _cleanup_gpu_ring()
        quit()
        return false
    if not handshake_done or not ready_to_render:
        return false
    if v02_mode:
        _pump_rx()
        while ready_to_render:
            var msg = _try_pop_v02_frame()
            if msg == null:
                return false
            var mtype = str(msg.get("type", ""))
            if mtype == "heartbeat":
                var hb_ack = {
                    "type": "heartbeat_ack",
                    "seq": int(msg.get("seq", 0)),
                    "monotonic_ms": int(Time.get_ticks_msec())
                }
                if not _send_v02(hb_ack):
                    _cleanup_gpu_ring()
                    quit()
                    return false
                continue
            if mtype == "surface_init":
                _handle_surface_init(msg)
                continue
            if mtype == "slot_release":
                _handle_slot_release(msg)
                continue
            if mtype == "surface_teardown":
                _handle_surface_teardown(msg)
                continue
            if mtype == "shutdown":
                _cleanup_gpu_ring()
                quit()
                return false
            if mtype != "frame_req":
                continue
            t_req_start_us = Time.get_ticks_usec()
            serial = int(msg.get("frame_id", 0))
            req_telemetry = bool(msg.get("telemetry", false))
            req_debug_barcode = bool(msg.get("debug_barcode", false))
            req_surface_slot = int(msg["surface_slot"]) if msg.has("surface_slot") else -1
            req_surface_id = str(msg.get("surface_id", ""))
            var cam = msg.get("camera", {})
            var cx = float(cam.get("x", 0.0))
            var cy = float(cam.get("y", 1.6))
            var cz = float(cam.get("z", 0.0))
            var cyaw = float(cam.get("yaw", 0.0))
            var cpitch = float(cam.get("pitch", 0.0))
            var t_sim = float(msg.get("sim_time_s", 0.0))
            var is_active = bool(msg.get("active", false))
            var skip_render = bool(msg.get("skip_render", false))
            _tick_scene(cx, cy, cz, cyaw, t_sim, is_active, cpitch)
            if skip_render:
                req_surface_slot = -1
                if barcode_layer != null:
                    barcode_layer.visible = false
                var skip_resp = {
                    "type": "frame_resp",
                    "frame_id": serial,
                    "status": "ok",
                    "hud_kv": {"score": int(score)},
                    "events": [],
                    "inline_planes": []
                }
                if not _send_v02(skip_resp):
                    _cleanup_gpu_ring()
                    quit()
                    return false
                continue
            if gpu_active and req_surface_slot >= 0:
                _update_barcode_overlay(serial, req_debug_barcode)
            elif barcode_layer != null:
                barcode_layer.visible = false
            _request_frame()
            return false
        return false

    var avail = peer.get_available_bytes()
    if avail > 0:
        buffer += peer.get_utf8_string(avail)
    var nl = buffer.find("\n")
    if nl == -1:
        return false
    var line = buffer.substr(0, nl)
    buffer = buffer.substr(nl + 1)
    t_req_start_us = Time.get_ticks_usec()
    var req = JSON.parse_string(line)
    if req == null or not (req is Dictionary):
        quit()
        return false
    serial=int(req.id)
    req_telemetry = bool(req.get("telemetry", false))
    req_debug_barcode = false
    req_surface_slot = -1
    _tick_scene(float(req.x), 1.6, float(req.z), float(req.yaw), float(req.t), bool(req.active), float(req.get("pitch", 0.0)))
    _request_frame()
    return false

func reply():
    var t_post_draw_us = Time.get_ticks_usec()
    var t_render_us = t_post_draw_us - t_req_start_us
    if v02_mode and gpu_active and req_surface_slot >= 0 and gpu_interop != null and gpu_rd != null:
        var t_copy_start_us = Time.get_ticks_usec()
        var slot_idx = req_surface_slot
        req_surface_slot = -1
        var pending_rel = int(gpu_release_fences.get(slot_idx, 0))
        var wait_val = pending_rel if pending_rel > int(gpu_waited_fences.get(slot_idx, 0)) else 0
        if gpu_next_write_fence <= pending_rel:
            var next_odd = pending_rel + 1
            if next_odd % 2 == 0:
                next_odd += 1
            gpu_next_write_fence = next_odd
        var write_fence = gpu_next_write_fence
        gpu_next_write_fence += 2

        var rd_tex_rid: RID = RenderingServer.texture_get_rd_texture(scene_viewport.get_texture().get_rid())
        var ok_gpu = false
        var used_rd_copy = false
        if gpu_use_experimental_rd_copy and slot_idx < gpu_slot_rd_rids.size() and gpu_slot_rd_rids[slot_idx].is_valid() and rd_tex_rid.is_valid():
            var src_fmt = gpu_rd.texture_get_format(rd_tex_rid)
            var fmt_ok = (
                src_fmt != null
                and (
                    src_fmt.format == RenderingDevice.DATA_FORMAT_R8G8B8A8_UNORM
                    or src_fmt.format == RenderingDevice.DATA_FORMAT_R8G8B8A8_SRGB
                )
                and int(src_fmt.width) == gpu_width
                and int(src_fmt.height) == gpu_height
            )
            if fmt_ok:
                if wait_val > 0:
                    if not bool(gpu_interop.call("wait_fence", wait_val)):
                        _send_v02({
                            "type": "error",
                            "code": ERR_HANDLE_IMPORT,
                            "fatal": false,
                            "detail": str(gpu_interop.call("get_last_error")),
                            "frame_id": int(serial)
                        })
                        ready_to_render = true
                        return
                    gpu_waited_fences[slot_idx] = wait_val
                    wait_val = 0
                var copy_err = gpu_rd.texture_copy(
                    rd_tex_rid,
                    gpu_slot_rd_rids[slot_idx],
                    Vector3.ZERO,
                    Vector3.ZERO,
                    Vector3(gpu_width, gpu_height, 1),
                    0,
                    0,
                    0,
                    0
                )
                if copy_err == OK:
                    used_rd_copy = true
                    ok_gpu = bool(gpu_interop.call("signal_fence", write_fence))

        if not used_rd_copy:
            var src_res_ptr = int(gpu_rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_TEXTURE, rd_tex_rid, 0))
            ok_gpu = bool(gpu_interop.call(
                "copy_texture_and_signal",
                src_res_ptr,
                slot_idx,
                gpu_width,
                gpu_height,
                write_fence,
                wait_val
            ))
            if ok_gpu and wait_val > 0:
                gpu_waited_fences[slot_idx] = wait_val

        if not ok_gpu:
            _send_v02({
                "type": "error",
                "code": ERR_HANDLE_IMPORT,
                "fatal": false,
                "detail": str(gpu_interop.call("get_last_error")),
                "frame_id": int(serial)
            })
            ready_to_render = true
            return

        var t_copy_us = Time.get_ticks_usec() - t_copy_start_us
        var gpu_resp = {
            "type": "frame_resp",
            "frame_id": int(serial),
            "status": "ok",
            "transport": "gpu_win32_nt",
            "surface_id": gpu_surface_id,
            "surface_slot": int(slot_idx),
            "fence_value": int(write_fence),
            "hud_kv": {"score": int(score)},
            "events": [],
        }
        if req_telemetry:
            gpu_resp["telemetry"] = {
                "render_us": int(t_render_us),
                "readback_us": 0,
                "convert_us": int(t_copy_us),
                "ipc_send_us": int(last_ipc_send_us),
                "frames_drawn": int(frames_drawn)
            }
        # GPU submit + Queue::Signal(shared_fence, write_fence) executed strictly above.
        var t_gpu_send_start_us = Time.get_ticks_usec()
        var ok_gpu_send = _send_v02(gpu_resp)
        last_ipc_send_us = Time.get_ticks_usec() - t_gpu_send_start_us
        if not ok_gpu_send:
            _cleanup_gpu_ring()
            quit()
            return
        ready_to_render = true
        return

    var im=scene_viewport.get_texture().get_image()
    var t_after_readback_us = Time.get_ticks_usec()
    var t_readback_us = t_after_readback_us - t_post_draw_us
    im.convert(Image.FORMAT_RGB8)
    var data=im.get_data()
    if v02_mode and req_debug_barcode:
        data = _stamp_barcode_rgb8(data, target_width, target_height, serial)
    var t_after_convert_us = Time.get_ticks_usec()
    var t_convert_us = t_after_convert_us - t_after_readback_us
    if v02_mode:
        var resp = {
            "type": "frame_resp",
            "frame_id": int(serial),
            "status": "ok",
            "hud_kv": {"score": int(score)},
            "events": [],
            "inline_planes": [{"plane": "color", "format": "RGB8", "byte_len": int(data.size())}]
        }
        if req_telemetry:
            resp["telemetry"] = {
                "render_us": int(t_render_us),
                "readback_us": int(t_readback_us),
                "convert_us": int(t_convert_us),
                "ipc_send_us": int(last_ipc_send_us),
                "frames_drawn": int(frames_drawn)
            }
        var t_send_start_us = Time.get_ticks_usec()
        var ok_v02 = _send_v02(resp, data)
        last_ipc_send_us = Time.get_ticks_usec() - t_send_start_us
        if not ok_v02:
            quit()
            return
        ready_to_render = true
        return
    var header = ""
    if req_telemetry:
        header = "%d %d %d %d %d %d %d\n" % [serial, score, data.size(), t_render_us, t_readback_us, t_convert_us, last_ipc_send_us]
    else:
        header = "%d %d %d\n" % [serial, score, data.size()]
    var t_send_start_us = Time.get_ticks_usec()
    var ok_h = _send_all(header.to_utf8_buffer())
    var ok_d = _send_all(data) if ok_h else false
    last_ipc_send_us = Time.get_ticks_usec() - t_send_start_us
    if not ok_d:
        quit()
        return
    ready_to_render=true
