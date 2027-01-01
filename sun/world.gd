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
const SEND_CHUNK = 1048576
const SEND_SPIN_US = 2000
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
# The optional depth plane of the ring. Its methods came with version 2 of the extension, which the user
# builds: an older build still shares the colour, and the depth then goes inline.
const MIN_DEPTH_INTEROP_VERSION = 2
var gpu_depth_problem = "the GPU transport is not available"
var gpu_depth_surface_id = ""
var req_depth_surface_id = ""
var depth_preview: TextureRect = null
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
# Test variants of the scene, defined in docs/SYSTEM_DESIGN_AGENTS.md Sections 5.3 and 5.4.
const FOREGROUND_PILLAR = "foreground_pillar"
const AXIS_MARKERS = "axis_markers"
const EXIT_WALL = "exit_wall"
const CLEAR_DOORWAY = "clear_doorway"
var scene_variant = ""
# RenderingServer call that gives a camera its own projection matrix. Camera3D has no such property.
const SET_PROJECTIONS = "camera_set_xr_projections"
var clip_active = false
# Depth pass, created only in sessions that use depth. depth_view renders the scene again and
# writes linear depth; depth_out packs it into bytes. Godot cannot read a depth buffer back directly.
const DEPTH_QUAD_LAYER = 1 << 19
var req_depth = false
var depth_out: SubViewport = null
var depth_view: SubViewport = null
var depth_camera: Camera3D = null
var depth_quad_material: ShaderMaterial = null
var depth_pack_material: ShaderMaterial = null
# An RGBA16F channel holds only 11 bits, so the depth is stored as a 24-bit fraction of far_m in three
# base-256 digits. Digits lie in [1, 2), where they are 4 float16 steps apart, so rounding on the way
# through the renderer cannot change them.
const DEPTH_QUAD_SHADER = """
shader_type spatial;
render_mode unshaded, fog_disabled, shadows_disabled, cull_disabled, depth_draw_never, depth_test_disabled;
uniform sampler2D depth_tex : hint_depth_texture, repeat_disable, filter_nearest;
uniform float near_m;
uniform float far_m;
void vertex() {
    POSITION = vec4(VERTEX.xy, 1.0, 1.0);
}
void fragment() {
    // Reversed Z in [0, 1] with a finite far plane, in every renderer since Godot 4.3.
    float d = textureLod(depth_tex, SCREEN_UV, 0.0).r;
    float z = (near_m * far_m) / (near_m + d * (far_m - near_m));
    uint n = uint(round(clamp(z / far_m, 0.0, 1.0) * 16777215.0));
    vec3 digits = 1.0 + vec3(uvec3(n >> 16u, n >> 8u, n) & uvec3(255u)) / 256.0;
#if CURRENT_RENDERER == RENDERER_COMPATIBILITY
    // This renderer converts albedo to linear and the result back to sRGB, with two approximations that
    // do not cancel. Undo them: invert its linear_to_srgb(), then its cubic srgb_to_linear() (Newton).
    vec3 linear = pow((digits + 0.055) / 1.055, vec3(2.4));
    vec3 x = digits;
    for (int i = 0; i < 4; i++) {
        vec3 f = x * (x * (x * 0.305306011 + 0.682171111) + 0.012522878) - linear;
        x -= f / (x * (x * 0.915918033 + 1.364342222) + 0.012522878);
    }
    digits = x;
#endif
    ALBEDO = digits;
}
"""
# Writes the float32 bits of the depth into RGBA8, so the viewport image already is an R32_SFLOAT plane.
const DEPTH_PACK_SHADER = """
shader_type canvas_item;
render_mode unshaded, blend_disabled;
uniform sampler2D encoded : repeat_disable, filter_nearest;
uniform float far_m;
void fragment() {
    uvec3 digits = uvec3((textureLod(encoded, UV, 0.0).rgb - 1.0) * 256.0 + 0.5);
    uint n = (digits.r << 16u) | (digits.g << 8u) | digits.b;
    uint bits = floatBitsToUint(float(n) / 16777215.0 * far_m);
    COLOR = vec4(uvec4(bits, bits >> 8u, bits >> 16u, bits >> 24u) & uvec4(255u)) / 255.0;
}
"""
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

func box(pos, size, tint, parent: Node = root):
    var obj = MeshInstance3D.new()
    obj.mesh = BoxMesh.new()
    obj.mesh.size = size
    var mat = StandardMaterial3D.new()
    mat.albedo_color = Color(tint)
    obj.material_override = mat
    parent.add_child(obj)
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
        "rendering_method": RenderingServer.get_current_rendering_method(),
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
    var t_progress_us = t_start_us
    while sent < total:
        peer.poll()
        var status = peer.get_status()
        if status != StreamPeerTCP.STATUS_CONNECTED:
            return false
        var chunk = bytes if sent == 0 and total <= SEND_CHUNK else bytes.slice(sent, mini(sent + SEND_CHUNK, total))
        var n = 0
        while n == 0:
            var res = peer.put_partial_data(chunk)
            if res[0] != OK and res[0] != ERR_BUSY:
                return false
            n = res[1] if res[0] == OK else 0
            var now_us = Time.get_ticks_usec()
            if n > 0:
                t_progress_us = now_us
            elif now_us - t_start_us > 5000000:
                return false
            elif now_us - t_progress_us > SEND_SPIN_US:
                # On Windows no sleep is shorter than about 1 ms, and a large plane fills the socket many
                # times over. So give the host, which is reading, a moment before sleeping at all.
                OS.delay_usec(100)
        sent += n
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

func _tick_scene(cx: float, cy: float, cz: float, cyaw: float, t_sim: float, is_active: bool, cpitch: float = 0.0, fov_v_deg: float = 60.0) -> void:
    if camera.fov != fov_v_deg:
        camera.fov = fov_v_deg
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

func _unlit(tint: Color) -> StandardMaterial3D:
    var mat = StandardMaterial3D.new()
    mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
    mat.albedo_color = tint
    return mat

func _clear_doorway(door: Transform3D, ground: Node3D) -> void:
    # Makes room around a doorway that does not stand at the edge of this scene: floor on both sides of
    # it, and none of the scene's own objects behind it.
    for obj in root.get_children():
        if obj is MeshInstance3D and obj != ground and obj not in gems and (door.affine_inverse() * obj.position).z < -0.01:
            obj.visible = false # Not freed: the world still animates some of them.
    ground.mesh.size.z = 60
    ground.position.z = 0

func _add_scene_variants(env: Environment, ground: Node3D) -> void:
    # The objects of the variants are described from the doorway, whose pose the host sends.
    var door = Node3D.new()
    if OS.has_environment("RELAY_SCENE_DOORWAY"):
        var pose = JSON.parse_string(OS.get_environment("RELAY_SCENE_DOORWAY"))
        door.position = Vector3(pose[0], pose[1], pose[2])
        door.rotation.y = -pose[3]
    root.add_child(door)
    var has = []
    for variant in OS.get_environment("RELAY_SCENE_VARIANT").split("+", false):
        if variant == FOREGROUND_PILLAR:
            box(Vector3(0.7, 1.3, 2.0), Vector3(0.4, 2.6, 0.4), "2f9e8f", door)
        elif variant == EXIT_WALL:
            box(Vector3(0, 1.8, -0.8), Vector3(6, 3.6, 0.1), "ff00ff", door).material_override = _unlit(Color.MAGENTA)
            box(Vector3(-0.9, 1.0, 0.06), Vector3(1, 1, 0.1), "ffff00", door).material_override = _unlit(Color.YELLOW)
            box(Vector3(0, 16, 35), Vector3(12, 10, 1), "00ffff", door).material_override = _unlit(Color.CYAN)
            # A real sky, which the engine draws apart from the scene's objects. It stays black if the
            # material gets its shader after it was assigned to the sky.
            var sky_material = ShaderMaterial.new()
            sky_material.shader = Shader.new()
            sky_material.shader.code = "shader_type sky; void sky() { COLOR = vec3(0.0, 0.0, 1.0); }"
            env.sky = Sky.new()
            env.sky.sky_material = sky_material
            env.background_mode = Environment.BG_SKY
            env.reflected_light_source = Environment.REFLECTION_SOURCE_DISABLED # Keeps the lighting as it is.
        elif variant == AXIS_MARKERS:
            box(Vector3(1.2, 1.6, 2.0), Vector3(0.5, 0.5, 0.5), "ff0000", door).material_override = _unlit(Color(1, 0, 0))
            box(Vector3(0, 2.5, 2.0), Vector3(0.5, 0.5, 0.5), "00ff00", door).material_override = _unlit(Color(0, 1, 0))
            box(Vector3(0, 1.6, 1.5), Vector3(0.5, 0.7, 0.5), "0000ff", door).material_override = _unlit(Color(0, 0, 1))
        elif variant == CLEAR_DOORWAY:
            _clear_doorway(door.transform, ground)
        else:
            continue
        has.append(variant)
    scene_variant = "+".join(has)

func _apply_oblique_clip(plane) -> void:
    # Oblique near-plane clipping (docs/SYSTEM_DESIGN_AGENTS.md Section 5.2). The hardware clips every
    # object, whatever its material, and the engine culls what lies behind the plane. The sky and the
    # background are drawn without depth, so they stay. Relay's view space is Godot's, and Projection
    # follows the OpenGL convention in every renderer.
    #
    # Godot also derives near and far distances from this matrix, for clustered omni and spot lights,
    # shadow splits, fog and screen-space effects. This world has none of them. One that does must check
    # them, or discard in its shaders instead ("shader_discard").
    var rid = camera.get_camera_rid()
    if plane == null:
        if clip_active:
            # Back to the projection that the Camera3D itself had set.
            RenderingServer.camera_set_perspective(rid, camera.fov, camera.near, camera.far)
            clip_active = false
        return
    var c = Vector4(plane[0], plane[1], plane[2], plane[3])
    var m: Projection = camera.get_camera_projection()
    var far_corner = m.inverse() * Vector4(signf(c.x), signf(c.y), 1.0, 1.0)
    var row = c * (2.0 / c.dot(far_corner)) - Vector4(0.0, 0.0, -1.0, 0.0)
    for i in range(4):
        var column = m[i]
        column.z = row[i]
        m[i] = column
    RenderingServer.call(SET_PROJECTIONS, rid, [m])
    clip_active = true

func _projection() -> Dictionary:
    # What the camera really uses; the host compares it with what it asked for.
    return {"near_m": camera.near, "far_m": camera.far}

func _create_depth_pass() -> void:
    depth_out = SubViewport.new()
    depth_out.disable_3d = true
    depth_out.transparent_bg = true # Keeps the alpha channel, which holds the top byte.
    depth_out.use_hdr_2d = false
    depth_out.size = Vector2i(target_width, target_height)
    depth_out.render_target_update_mode = SubViewport.UPDATE_DISABLED
    # A child viewport is drawn before its parent, so depth_out always packs this frame's depth.
    depth_view = SubViewport.new()
    depth_view.use_hdr_2d = true # Linear RGBA16F, without the sRGB conversion.
    depth_view.debug_draw = Viewport.DEBUG_DRAW_UNSHADED # Only the depth matters, so skip the lighting.
    depth_view.size = depth_out.size
    depth_view.render_target_update_mode = SubViewport.UPDATE_DISABLED
    depth_out.add_child(depth_view)
    depth_camera = Camera3D.new()
    var env = Environment.new()
    env.background_mode = Environment.BG_COLOR
    env.background_color = Color.BLACK
    depth_camera.environment = env
    depth_view.add_child(depth_camera)
    var quad = MeshInstance3D.new()
    quad.mesh = QuadMesh.new()
    quad.mesh.size = Vector2(2, 2)
    quad.custom_aabb = AABB(Vector3.ONE * -1e4, Vector3.ONE * 2e4)
    quad.layers = DEPTH_QUAD_LAYER
    quad.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
    depth_quad_material = ShaderMaterial.new()
    depth_quad_material.shader = Shader.new()
    depth_quad_material.shader.code = DEPTH_QUAD_SHADER
    depth_quad_material.render_priority = Material.RENDER_PRIORITY_MAX
    quad.material_override = depth_quad_material
    depth_camera.add_child(quad)
    camera.cull_mask &= ~DEPTH_QUAD_LAYER
    var pack = ColorRect.new()
    pack.size = Vector2(target_width, target_height)
    depth_pack_material = ShaderMaterial.new()
    depth_pack_material.shader = Shader.new()
    depth_pack_material.shader.code = DEPTH_PACK_SHADER
    depth_pack_material.set_shader_parameter("encoded", depth_view.get_texture())
    pack.material = depth_pack_material
    depth_out.add_child(pack)
    root.add_child(depth_out)

func _request_depth_pass() -> void:
    if depth_out == null:
        _create_depth_pass()
    depth_camera.global_transform = camera.global_transform
    depth_camera.fov = camera.fov
    depth_camera.near = camera.near
    depth_camera.far = camera.far
    depth_quad_material.set_shader_parameter("near_m", camera.near)
    depth_quad_material.set_shader_parameter("far_m", camera.far)
    depth_pack_material.set_shader_parameter("far_m", camera.far)
    depth_view.render_target_update_mode = SubViewport.UPDATE_ONCE
    depth_out.render_target_update_mode = SubViewport.UPDATE_ONCE

func _read_depth_r32f() -> PackedByteArray:
    var im = depth_out.get_texture().get_image()
    if im == null or im.get_format() != Image.FORMAT_RGBA8:
        push_error("Unexpected depth readback format")
        return PackedByteArray()
    return im.get_data()

func _request_frame() -> void:
    # The main loop draws at the end of this iteration, once it has applied the new transforms and
    # canvas changes. force_draw() here would come before that and show the previous tick.
    ready_to_render = false
    RenderingServer.frame_post_draw.connect(reply, CONNECT_ONE_SHOT)
    scene_viewport.render_target_update_mode = SubViewport.UPDATE_ONCE
    RenderingServer.render_loop_enabled = true

func _on_frame_drawn() -> void:
    # Draw only on request (ADR-022): other frames would compete for the GPU with the host and the
    # other worlds. The exceptions come before the first request: the first frame, which fills the
    # window at startup, and the warm-up of the depth pass.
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
    var ground = box(Vector3(0,-0.15,15),Vector3(60,0.28,30),"c45743")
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
        _add_scene_variants(env, ground)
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
    _use_gpu_interop(interop, rd)

func _use_gpu_interop(interop, rd: RenderingDevice) -> void:
    var luid = str(interop.call("get_adapter_luid"))
    if luid == "":
        return
    gpu_interop = interop
    gpu_rd = rd
    gpu_adapter_luid = luid
    gpu_capable = true
    var version = int(interop.call("get_interop_version")) if interop.has_method("get_interop_version") else 1
    if version < MIN_DEPTH_INTEROP_VERSION:
        gpu_depth_problem = (
            "sun/bin/relay_godot_interop.dll is version %d, shared depth needs version %d: "
            + "rebuild it with run-local-windows.bat -BuildGdext"
        ) % [version, MIN_DEPTH_INTEROP_VERSION]
        push_warning(gpu_depth_problem)
    elif OS.get_environment("RELAY_GODOT_EXPERIMENTAL_RD_COPY") == "1":
        gpu_depth_problem = "RELAY_GODOT_EXPERIMENTAL_RD_COPY=1 copies only the colour"
    else:
        gpu_depth_problem = ""

func _cleanup_gpu_ring() -> void:
    if gpu_rd != null:
        for rid in gpu_slot_rd_rids:
            if rid.is_valid():
                gpu_rd.free_rid(rid)
    gpu_slot_rd_rids.clear()
    gpu_slot_ptrs = PackedInt64Array()
    if gpu_interop != null:
        gpu_interop.call("close_ring") # Also closes the depth plane.
    gpu_depth_surface_id = ""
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

func _open_depth_surface(msg: Dictionary) -> String:
    # Returns what is wrong, or "". Every handle is closed in any case, by the extension once it has them.
    var handles := PackedInt64Array()
    for entry in msg.get("slots", []):
        handles.append(_parse_handle(entry.get("handle", 0)))
    if gpu_interop == null or gpu_depth_problem != "":
        return gpu_depth_problem # The host does not ask then.
    var problem = ""
    if not bool(gpu_interop.call("open_depth_ring", handles)):
        problem = str(gpu_interop.call("get_last_error"))
    elif str(msg.get("color_surface_id", "")) != gpu_surface_id:
        problem = "color_surface_id does not name the open colour surface"
    elif str(msg.get("format", "")) != "R32_SFLOAT" or str(msg.get("origin", "")) != "top_left":
        problem = "expected an R32_SFLOAT depth surface with its origin at the top left"
    elif int(msg.get("width", 0)) != target_width or int(msg.get("height", 0)) != target_height:
        problem = "the depth surface does not have the size of the depth pass"
    if problem != "":
        _close_depth_surface()
    return problem

func _close_depth_surface() -> void:
    gpu_depth_surface_id = ""
    if gpu_interop != null and gpu_depth_problem == "":
        gpu_interop.call("open_depth_ring", PackedInt64Array()) # Closes the plane, and fails to open none.

func _handle_depth_surface_init(msg: Dictionary) -> void:
    var sid = str(msg.get("surface_id", ""))
    var ack = {"type": "surface_ack", "surface_id": sid, "ok": true}
    var problem = _open_depth_surface(msg)
    if problem != "":
        ack["ok"] = false
        ack["error"] = problem
    else:
        gpu_depth_surface_id = sid
        _keep_depth_output_sampled()
    _send_v02(ack)

func _keep_depth_output_sampled() -> void:
    # The copy assumes the same of the depth pass's output as of the colour: that sampling it was the
    # last thing the frame did. The window draws one pixel of it, behind the preview.
    if depth_out == null:
        _create_depth_pass()
    if depth_preview != null:
        return
    depth_preview = TextureRect.new()
    depth_preview.texture = depth_out.get_texture()
    depth_preview.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
    depth_preview.size = Vector2.ONE
    depth_preview.z_index = -1
    root.add_child(depth_preview)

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
    if gpu_depth_surface_id != "" and str(msg.get("surface_id", "")) == gpu_depth_surface_id:
        _close_depth_surface()
        return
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
            "depth_plane": true,
            "depth_formats": ["R32_SFLOAT"],
            "depth_shared": gpu_capable and gpu_depth_problem == "",
            "oblique_clip": ["matrix"] if RenderingServer.has_method(SET_PROJECTIONS) else [],
            "control_mode": "host_locomotion",
            "platforms": ["windows", "linux"],
            "max_resolution": [1920, 1080]
        },
        "theme": {"title": "SOL   /   GODOT"}
    }
    if gpu_capable and gpu_depth_problem != "":
        hello_msg["capabilities"]["depth_shared_reason"] = gpu_depth_problem
    if gpu_capable and gpu_adapter_luid != "":
        hello_msg["adapter_luid"] = gpu_adapter_luid
    if scene_variant != "":
        hello_msg["scene_variant"] = scene_variant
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
        # Long, because the host may be waiting for another world's GPU import first.
        if Time.get_ticks_msec() - t_ack_start > 60000:
            quit(1)
            return
        await process_frame
    if not bool(ack.get("accepted", false)):
        quit(1)
        return
    var projection = ack.get("projection")
    if projection is Dictionary:
        camera.near = float(projection["near_m"])
        camera.far = float(projection["far_m"])
        # The host sends the planes when it may use depth (or when they were set explicitly, in which
        # case the pass can go unused). Build and draw the depth pass now,
        # so that the first crossing into this world does not wait for its shaders.
        if bool(ack.get("selected_features", {}).get("depth_plane", false)):
            _request_depth_pass()
            # The loop is off once the startup frame is drawn; without it the pass would wait for the
            # first request. This frame comes before any request, like the startup frame (ADR-022).
            RenderingServer.render_loop_enabled = true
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
                if str(msg.get("plane", "color")) == "depth":
                    _handle_depth_surface_init(msg)
                else:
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
            req_depth_surface_id = str(msg.get("depth_surface_id", ""))
            var cam = msg.get("camera", {})
            var cx = float(cam.get("x", 0.0))
            var cy = float(cam.get("y", 1.6))
            var cz = float(cam.get("z", 0.0))
            var cyaw = float(cam.get("yaw", 0.0))
            var cpitch = float(cam.get("pitch", 0.0))
            var t_sim = float(msg.get("sim_time_s", 0.0))
            var is_active = bool(msg.get("active", false))
            var skip_render = bool(msg.get("skip_render", false))
            _tick_scene(cx, cy, cz, cyaw, t_sim, is_active, cpitch, float(cam.get("fov_v_deg", 60.0)))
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
            _apply_oblique_clip(msg.get("oblique_clip_plane"))
            req_depth = bool(msg.get("request_depth", false))
            if req_depth:
                _request_depth_pass()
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
        # The depth of this frame goes into the same slot, if the host asked for that in this request.
        var shared_depth_id = gpu_depth_surface_id if req_depth and req_depth_surface_id == gpu_depth_surface_id else ""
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
            if shared_depth_id != "":
                var depth_rid: RID = RenderingServer.texture_get_rd_texture(depth_out.get_texture().get_rid())
                ok_gpu = bool(gpu_interop.call(
                    "copy_frame_and_signal",
                    src_res_ptr,
                    int(gpu_rd.get_driver_resource(RenderingDevice.DRIVER_RESOURCE_TEXTURE, depth_rid, 0)),
                    slot_idx,
                    gpu_width,
                    gpu_height,
                    write_fence,
                    wait_val
                ))
                if not ok_gpu:
                    # Go on with the colour. The host reports that the depth comes inline from now on.
                    push_warning("Shared depth copy failed: " + str(gpu_interop.call("get_last_error")))
                    _close_depth_surface()
                    shared_depth_id = ""
            if shared_depth_id == "":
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
        var depth_data := PackedByteArray()
        var t_depth_start_us = Time.get_ticks_usec()
        if shared_depth_id != "":
            gpu_resp["depth_surface_id"] = shared_depth_id
            gpu_resp["projection"] = _projection()
        elif req_depth:
            # Without a shared depth plane it is read back and sent inline, which stalls the GPU.
            depth_data = _read_depth_r32f()
        if not depth_data.is_empty():
            gpu_resp["inline_planes"] = [{"plane": "depth", "format": "R32_SFLOAT", "byte_len": depth_data.size()}]
            gpu_resp["projection"] = _projection()
        if req_telemetry:
            gpu_resp["telemetry"] = {
                "render_us": int(t_render_us),
                "readback_us": int(Time.get_ticks_usec() - t_depth_start_us) if not depth_data.is_empty() else 0,
                "convert_us": int(t_copy_us),
                "ipc_send_us": int(last_ipc_send_us),
                "frames_drawn": int(frames_drawn)
            }
        # GPU submit + Queue::Signal(shared_fence, write_fence) executed strictly above.
        var t_gpu_send_start_us = Time.get_ticks_usec()
        var ok_gpu_send = _send_v02(gpu_resp, depth_data)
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
        if req_depth:
            var t_depth_start_us = Time.get_ticks_usec()
            var depth_data = _read_depth_r32f()
            t_readback_us += Time.get_ticks_usec() - t_depth_start_us
            if not depth_data.is_empty():
                resp["inline_planes"].append({"plane": "depth", "format": "R32_SFLOAT", "byte_len": depth_data.size()})
                resp["projection"] = _projection()
                data.append_array(depth_data)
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
