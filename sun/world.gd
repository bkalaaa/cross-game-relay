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
var meta_out = ""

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
        "adapter_id": "sun",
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

func _initialize():
    var positional = _parse_user_args()
    if target_width != 640 or target_height != 360:
        DisplayServer.window_set_flag(DisplayServer.WINDOW_FLAG_RESIZE_DISABLED, false)
        DisplayServer.window_set_size(Vector2i(target_width, target_height))
        root.size = Vector2i(target_width, target_height)
    _write_metadata()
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
    call_deferred("hello", positional[1])

func hello(token: String):
    while peer.get_status()==StreamPeerTCP.STATUS_CONNECTING:
        peer.poll()
        await process_frame
    peer.set_no_delay(true)
    if not _send_all(("sun " + token + "\n").to_utf8_buffer()):
        quit()

func _process(_dt):
    peer.poll()
    if peer.get_status() in [StreamPeerTCP.STATUS_NONE,StreamPeerTCP.STATUS_ERROR]:
        quit()
        return false
    if not ready_to_render:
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
    camera.position=Vector3(req.x,1.6,req.z)
    camera.rotation.y=-req.yaw
    for i in range(spinning.size()):
        spinning[i].rotation.z=req.t*.32 + i*.38
        spinning[i].position.z=15-i*.26
    for gem in gems:
        gem.rotation=Vector3(.7,req.t*1.7,.7)
        gem.position.y=1.15+sin(req.t*2+gem.position.x)*.13
        if req.active and gem.visible and Vector2(req.x-gem.position.x,req.z-gem.position.z).length()<.8:
            gem.visible=false
            score+=1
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
    var t_after_convert_us = Time.get_ticks_usec()
    var t_convert_us = t_after_convert_us - t_after_readback_us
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
