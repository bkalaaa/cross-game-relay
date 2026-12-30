extends SceneTree
var peer = StreamPeerTCP.new()
var camera = Camera3D.new()
var gems = []
var spinning = []
var score = 0
var ready_to_render = true
var buffer := ""
var serial = 0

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

func _initialize():
    var args = OS.get_cmdline_user_args()
    peer.connect_to_host("127.0.0.1", int(args[0]))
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
    call_deferred("hello")

func hello():
    while peer.get_status()==StreamPeerTCP.STATUS_CONNECTING:
        peer.poll()
        await process_frame
    peer.set_no_delay(true)
    peer.put_data(("sun "+OS.get_cmdline_user_args()[1]+"\n").to_utf8_buffer())

func _process(_dt):
    peer.poll()
    if peer.get_status() in [StreamPeerTCP.STATUS_NONE,StreamPeerTCP.STATUS_ERROR]:
        quit()
        return false
    if not ready_to_render or peer.get_available_bytes()==0:
        return false
    buffer+=peer.get_utf8_string(peer.get_available_bytes())
    if not buffer.ends_with("\n"):
        return false
    var req=JSON.parse_string(buffer)
    buffer=""
    serial=int(req.id)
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
    var im=root.get_texture().get_image()
    im.convert(Image.FORMAT_RGB8)
    var data=im.get_data()
    peer.put_data(("%d %d %d\n"%[serial,score,data.size()]).to_utf8_buffer())
    peer.put_data(data)
    ready_to_render=true
