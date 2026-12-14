// WebGL port of the Godot shader supplied by the user.
// Source: https://post.tuclink.com/zh/post/shader/shader-2
// Preserve the source equations/default shape parameters; adapt engine bindings.
const vertexSource = `
attribute vec2 a_position;
void main() { gl_Position = vec4(a_position, 0.0, 1.0); }
`;
export const SOURCE_PARAMETERS = Object.freeze({
  contrast: 5, gradual: 2.0, width1: 0.04, width2: 0.1,
  scale1: 10.0, scale2: 1.0, offset: Object.freeze([0.0, 0.0]),
  intensity: 0.2, spin_speed: 0.2, spin_amount: 1.5,
});
export const SITE_COLOURS = Object.freeze({
  colour1: Object.freeze([0.075, 0.32, 0.28]),
  colour2: Object.freeze([0.46, 0.19, 0.115]),
  colour3: Object.freeze([0.025, 0.105, 0.112]),
  colour4: Object.freeze([0.96, 0.91, 0.80]),
});
const fragmentSource = `
#ifdef GL_FRAGMENT_PRECISION_HIGH
precision highp float;
#else
precision mediump float;
#endif
uniform vec2 u_resolution;
uniform float u_time;
uniform vec3 colour1;
uniform vec3 colour2;
uniform vec3 colour3;
uniform vec3 colour4;
uniform int contrast;
uniform float gradual;
uniform float width1;
uniform float width2;
uniform float scale1;
uniform float scale2;
uniform vec2 offset;
uniform float intensity;
uniform float spin_speed;
uniform float spin_amount;

void main() {
  float speed = u_time * spin_speed;
  vec2 screen_pixel_size = 1.0 / u_resolution;
  vec2 uv = gl_FragCoord.xy * screen_pixel_size.y;
  float center = screen_pixel_size.y / screen_pixel_size.x;
  uv.y -= 0.5;
  uv.x -= 0.5 * center;
  uv *= 2.0;
  uv += offset;
  float uv_len = length(uv);
  float angle = atan(uv.y, uv.x);
  angle -= spin_amount * uv_len;
  angle += speed;
  uv = vec2(uv_len * cos(angle), uv_len * sin(angle)) * scale2;
  uv *= scale1;
  vec2 uv2 = vec2(uv.x + uv.y);
  // WebGL1 requires a compile-time loop ceiling. The uniform still determines
  // the same number of iterations as the source (5, allowed range 0..10).
  for (int i = 0; i < 10; i++) {
    if (i >= contrast) break;
    uv2 += sin(uv);
    uv += vec2(cos(intensity * uv2.y + speed), sin(intensity * uv2.x - speed));
    uv -= cos(uv.x + uv.y) - sin(uv.x - uv.y);
  }
  float paint_res = smoothstep(0.0, gradual, length(uv) / scale1);
  float c3p = 1.0 - min(width2, abs(paint_res - 0.5)) * (1.0 / width2);
  float c_out = max(0.0, paint_res - (1.0 - width1)) * (1.0 / width1);
  float c_in = max(0.0, -(paint_res - width1)) * (1.0 / width1);
  float c4p = c_out + c_in;
  vec3 ret_col = mix(colour1, colour2, paint_res);
  ret_col = mix(ret_col, colour3, c3p);
  ret_col = mix(ret_col, colour4, c4p);
  gl_FragColor = vec4(ret_col, 1.0);
}
`;

export class SwirlBackground {
  constructor(canvas) {
    this.canvas = canvas;
    this.time = 0.0;
    this.lastFrame = null;
    this.frame = null;
    this.disposed = false;
    this.media = matchMedia('(prefers-reduced-motion: reduce)');
    this.resize = () => { this.setSize(); this.draw(); };
    this.sync = () => this.syncMotion();
    this.lost = event => {
      event.preventDefault();
      this.stop();
      canvas.hidden = true;
      canvas.dataset.renderer = 'lost';
    };
    this.restored = () => {
      try {
        if (!this.init()) throw new Error('WebGL unavailable after restore');
        canvas.hidden = false; this.setSize(); this.draw(); this.syncMotion();
      } catch {
        this.stop(); canvas.hidden = true; canvas.dataset.renderer = 'fallback';
      }
    };
    canvas.addEventListener('webglcontextlost', this.lost);
    canvas.addEventListener('webglcontextrestored', this.restored);
    try {
      if (!this.init()) { canvas.hidden = true; canvas.dataset.renderer = 'fallback'; return; }
      this.setSize();
      this.draw();
      this.observer = new MutationObserver(this.sync);
      this.observer.observe(document.documentElement, {attributes: true, attributeFilter: ['class']});
      addEventListener('resize', this.resize);
      document.addEventListener('visibilitychange', this.sync);
      this.media.addEventListener('change', this.sync);
      this.syncMotion();
    } catch {
      this.destroy();
      canvas.hidden = true;
      canvas.dataset.renderer = 'fallback';
    }
  }
  init() {
    const gl = this.canvas.getContext('webgl', {alpha: false, antialias: false, depth: false,
      stencil: false, powerPreference: 'low-power', preserveDrawingBuffer: false});
    if (!gl) return false;
    this.gl = gl;
    const shaders = [];
    let program;
    try {
      for (const [type, source] of [[gl.VERTEX_SHADER, vertexSource], [gl.FRAGMENT_SHADER, fragmentSource]]) {
        const shader = gl.createShader(type);
        shaders.push(shader);
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error('Shader compilation failed');
      }
      program = gl.createProgram();
      shaders.forEach(shader => gl.attachShader(program, shader));
      gl.linkProgram(program);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error('Shader linking failed');
    } catch (error) {
      if (program) gl.deleteProgram(program);
      throw error;
    } finally {
      shaders.forEach(shader => gl.deleteShader(shader));
    }
    this.program = program;
    this.buffer = gl.createBuffer();
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.buffer);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const position = gl.getAttribLocation(program, 'a_position');
    gl.enableVertexAttribArray(position);
    gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
    this.resolution = gl.getUniformLocation(program, 'u_resolution');
    this.clock = gl.getUniformLocation(program, 'u_time');
    for (const [name, value] of Object.entries(SOURCE_PARAMETERS)) {
      const location = gl.getUniformLocation(program, name);
      if (name === 'contrast') gl.uniform1i(location, value);
      else if (name === 'offset') gl.uniform2fv(location, value);
      else gl.uniform1f(location, value);
    }
    for (const [name, value] of Object.entries(SITE_COLOURS)) {
      gl.uniform3fv(gl.getUniformLocation(program, name), value);
    }
    this.canvas.dataset.renderer = 'webgl';
    return true;
  }
  setSize() {
    // Rendering cost follows capped pixel count, independent of a 3x phone DPR.
    const scale = Math.min(0.75, 1100 / Math.max(innerWidth, innerHeight));
    this.canvas.width = Math.max(1, Math.round(innerWidth * scale));
    this.canvas.height = Math.max(1, Math.round(innerHeight * scale));
    this.gl?.viewport(0, 0, this.gl.drawingBufferWidth, this.gl.drawingBufferHeight);
  }
  draw() {
    const gl = this.gl;
    if (!gl || gl.isContextLost() || this.disposed) return;
    gl.useProgram(this.program);
    gl.uniform2f(this.resolution, gl.drawingBufferWidth, gl.drawingBufferHeight);
    gl.uniform1f(this.clock, this.time);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  reduced() {
    const preference = localStorage.getItem('pixel-quiz-motion');
    return document.documentElement.classList.contains('reduced-motion') ||
      (preference !== 'full' && preference !== 'reduce' && this.media.matches) || preference === 'reduce';
  }
  stop() {
    if (this.frame !== null) cancelAnimationFrame(this.frame);
    this.frame = null;
    this.lastFrame = null;
  }
  syncMotion() {
    this.stop();
    if (this.disposed || !this.gl || this.gl.isContextLost()) return;
    const paused = document.hidden || this.reduced();
    this.canvas.dataset.motion = paused ? 'paused' : 'running';
    if (paused) { this.draw(); return; }
    const render = now => {
      if (this.lastFrame === null || now - this.lastFrame >= 1000 / 30) {
        if (this.lastFrame !== null) this.time += Math.min((now - this.lastFrame) / 1000, 0.1);
        this.lastFrame = now;
        this.draw();
      }
      this.frame = requestAnimationFrame(render);
    };
    this.frame = requestAnimationFrame(render);
  }
  destroy() {
    this.stop();
    this.disposed = true;
    this.observer?.disconnect();
    removeEventListener('resize', this.resize);
    document.removeEventListener('visibilitychange', this.sync);
    this.media.removeEventListener('change', this.sync);
    this.canvas.removeEventListener('webglcontextlost', this.lost);
    this.canvas.removeEventListener('webglcontextrestored', this.restored);
    if (this.gl && !this.gl.isContextLost()) {
      this.gl.deleteBuffer(this.buffer);
      this.gl.deleteProgram(this.program);
    }
  }
}
