// A small adapter in another language than the host, written from docs/protocol-v1.0.md alone. It shares no
// code with Relay, so it shows that the document is enough. Node.js only, no packages.
'use strict';

const net = require('net');
const { capabilities } = require('./adapter.json');

const env = process.env;
const option = (name) => Number(process.argv[process.argv.indexOf(name) + 1]);
const WIDTH = option('--width');
const HEIGHT = option('--height');

// Boxes: centre, full size, colour. +X is right, +Y up, and a visitor looks along -Z.
const SCENE = [
  [-1.5, 0.5, 4, 0.6, 1, 0.6, 200, 80, 40], [1.9, 0.8, 6, 0.5, 1.6, 0.5, 60, 160, 90],
  [0, 2, -9, 3, 4, 1, 120, 90, 170], [-5, 1.5, 1, 1, 3, 2, 190, 170, 60], [6, 2, -3, 1, 4, 2, 70, 130, 190],
  [3, 1, 12, 2, 2, 1, 170, 90, 140], [-4, 2, 14, 1, 4, 1, 90, 170, 170],
];
// The test scenes of sdk/adapter_template/README.md. They are added to the normal one.
const VARIANTS = {
  axis_markers: [
    [1.2, 1.6, 2, 0.5, 0.5, 0.5, 255, 0, 0], [0, 2.5, 2, 0.5, 0.5, 0.5, 0, 255, 0],
    [0, 1.6, 1.5, 0.5, 0.7, 0.5, 0, 0, 255],
  ],
  foreground_pillar: [[0.7, 1.3, 2, 0.4, 2.6, 0.4, 210, 210, 60]],
  exit_wall: [
    [0, 1.8, -0.8, 6, 3.6, 0.1, 255, 0, 255], [-0.9, 1, 0.06, 1, 1, 0.1, 255, 255, 0],
    [0, 16, 35, 12, 10, 1, 0, 255, 255],
  ],
};
const variants = (env.RELAY_SCENE_VARIANT || '').split('+').filter((name) => name in VARIANTS);
const boxes = SCENE.concat(...variants.map((name) => VARIANTS[name]));
const sky = variants.includes('exit_wall') ? [0, 0, 255] : [130, 170, 210];

let near = 0.05;
let far = 100;
let framesDrawn = 0;
// Reused for every frame: the next request comes only after the host has read the last picture.
const color = Buffer.alloc(WIDTH * HEIGHT * 3);
const depth = new Float32Array(WIDTH * HEIGHT); // little endian on every platform that Node runs on
const depthBytes = Buffer.from(depth.buffer);

// Distance to the box along the ray, or Infinity.
function hit(box, origin, ray) {
  let enter = -Infinity;
  let leave = Infinity;
  for (let axis = 0; axis < 3; axis++) {
    const a = (box[axis] - box[axis + 3] / 2 - origin[axis]) / ray[axis];
    const b = (box[axis] + box[axis + 3] / 2 - origin[axis]) / ray[axis];
    enter = Math.max(enter, Math.min(a, b));
    leave = Math.min(leave, Math.max(a, b));
  }
  return enter < leave ? enter : Infinity;
}

function render(request) {
  const { x, y, z, yaw, pitch, fov_v_deg: fov = 60 } = request.camera;
  const plane = request.oblique_clip_plane;
  const [sy, cy, sp, cp] = [Math.sin(yaw), Math.cos(yaw), Math.sin(pitch), Math.cos(pitch)];
  const forward = [sy * cp, sp, -cy * cp];
  const right = [cy, 0, sy];
  const up = [-sy * sp, cp, cy * sp];
  const scale = (2 * Math.tan((fov * Math.PI) / 360)) / HEIGHT;
  for (let i = 0; i < depth.length; i++) {
    const u = ((i % WIDTH) + 0.5 - WIDTH / 2) * scale;
    const v = (Math.floor(i / WIDTH) + 0.5 - HEIGHT / 2) * scale; // row 0 is the lowest: origin bottom_left
    // The ray advances 1 m along `forward` per unit, so the distance along it is the planar depth.
    const ray = forward.map((f, axis) => f + right[axis] * u + up[axis] * v);
    let best = far;
    let shade = sky;
    const visible = (t) => t >= near && t < best
      && (!plane || plane[0] * u * t + plane[1] * v * t - plane[2] * t + plane[3] >= 0);
    const ground = -y / ray[1];
    if (ray[1] < 0 && visible(ground)) {
      best = ground;
      shade = (Math.floor(x + ray[0] * ground) + Math.floor(z + ray[2] * ground)) & 1 ? [90, 110, 80] : [70, 85, 65];
    }
    for (const box of boxes) {
      const t = hit(box, [x, y, z], ray);
      if (visible(t)) {
        best = t;
        shade = box.slice(6);
      }
    }
    color.set(shade, i * 3);
    depth[i] = best;
  }
  framesDrawn++;
}

const socket = net.connect(Number(env.RELAY_PORT), env.RELAY_HOST);
socket.setNoDelay(true);

function send(message, planes = []) {
  const json = Buffer.from(JSON.stringify(message));
  const length = Buffer.alloc(4);
  length.writeUInt32LE(json.length);
  socket.cork();
  for (const part of [length, json, ...planes]) socket.write(part);
  socket.uncork();
}

function answerFrame(request) {
  const reply = { type: 'frame_resp', frame_id: request.frame_id, status: 'ok', hud_kv: {}, events: [] };
  if (request.skip_render) {
    send(reply);
    return;
  }
  render(request);
  reply.telemetry = { frames_drawn: framesDrawn };
  reply.inline_planes = [{ plane: 'color', format: 'RGB8', byte_len: color.length }];
  if (request.request_depth) {
    reply.projection = { near_m: near, far_m: far };
    reply.inline_planes.push({ plane: 'depth', format: 'R32_SFLOAT', byte_len: depthBytes.length });
  }
  send(reply, request.request_depth ? [color, depthBytes] : [color]);
}

// Messages of other types can come from a later version and are ignored.
const answers = {
  hello_ack(ack) {
    if (!ack.accepted) {
      console.error(`refused: ${ack.error_code} ${ack.detail}`);
      process.exit(3);
    }
    if (ack.projection) ({ near_m: near, far_m: far } = ack.projection);
  },
  heartbeat: ({ seq }) => send({ type: 'heartbeat_ack', seq, monotonic_ms: Math.round(performance.now()) }),
  frame_req: answerFrame,
  error: ({ code, detail }) => console.error(`the host reports: ${code} ${detail}`),
  shutdown: () => process.exit(0),
};

let received = Buffer.alloc(0);
socket.on('data', (data) => {
  received = Buffer.concat([received, data]);
  while (received.length >= 4 && received.length >= 4 + received.readUInt32LE(0)) {
    const end = 4 + received.readUInt32LE(0);
    const message = JSON.parse(received.toString('utf8', 4, end));
    received = received.subarray(end);
    if (Object.hasOwn(answers, message.type)) answers[message.type](message);
  }
});
socket.on('error', (error) => {
  console.error(error.message);
  process.exit(1);
});
socket.on('close', () => process.exit(1)); // the host has gone without a shutdown message
socket.on('connect', () => {
  send({
    type: 'hello', protocol_version: '1.0.0', adapter_id: env.RELAY_ADAPTER_ID, token: env.RELAY_AUTH_TOKEN,
    pid: process.pid, engine: { name: 'node', version: process.versions.node }, capabilities,
    ...(variants.length ? { scene_variant: variants.join('+') } : {}),
  });
});
