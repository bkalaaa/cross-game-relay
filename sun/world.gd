extends SceneTree
var peer = StreamPeerTCP.new()
var camera = Camera3D.new()
var gems = []
var spinning = []
var score = 0
var ready_to_render = true
var buffer := ""
var serial = 0
var req_telemetry = false
var t_req_start_us = 0
var last_ipc_send_us = 0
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
    if target_width != 640 or target_height != 360:
        DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_RESIZE_DISABLED, false)
        DisplayServer.window_set_size(Vector2i(target_width, target_height))
        root.size = Vector2i(target_width, target_height)
    _write_metadata()
    if v02_mode:
        peer.connect_to_host(relay_host, relay_port)
    else:
        peer.connect_to_host("127.0.0.1", int(positional[0]))
    RenderingServer.set_default_clear_color(Color("ffcc99"))
    camera.fov = 60
    camera.near = 0.025
    root.add_child(camera)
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
    var ver = Engine.get_version_info()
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
            "transports": ["cpu_rgb8_tcp"],
            "sync_kinds": [],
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
    handshake_done = true

func _process(_dt):
    peer.poll()
    if peer.get_status() in [StreamPeerTCP.STATUS_NONE, StreamPeerTCP.STATUS_ERROR]:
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
                    quit()
                    return false
                continue
            if mtype == "shutdown":
                quit()
                return false
            if mtype != "frame_req":
                continue
            t_req_start_us = Time.get_ticks_usec()
            serial = int(msg.get("frame_id", 0))
            req_telemetry = bool(msg.get("telemetry", false))
            req_debug_barcode = bool(msg.get("debug_barcode", false))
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
                var skip_resp = {
                    "type": "frame_resp",
                    "frame_id": serial,
                    "status": "ok",
                    "hud_kv": {"score": int(score)},
                    "events": [],
                    "inline_planes": []
                }
                if not _send_v02(skip_resp):
                    quit()
                    return false
                continue
            ready_to_render = false
            RenderingServer.frame_post_draw.connect(reply, CONNECT_ONE_SHOT)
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
    _tick_scene(float(req.x), 1.6, float(req.z), float(req.yaw), float(req.t), bool(req.active), float(req.get("pitch", 0.0)))
    ready_to_render=false
    RenderingServer.frame_post_draw.connect(reply,CONNECT_ONE_SHOT)
    return false

func reply():
    var t_post_draw_us = Time.get_ticks_usec()
    var t_render_us = t_post_draw_us - t_req_start_us
    var im=root.get_texture().get_image()
    var t_after_readback_us = Time.get_ticks_usec()
    var t_readback_us = t_after_readback_us - t_post_draw_us
    if im.get_width() != target_width or im.get_height() != target_height:
        im.resize(target_width, target_height, Image.INTERPOLATE_NEAREST)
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
                "ipc_send_us": int(last_ipc_send_us)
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
