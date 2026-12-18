import { dot, type Frame } from './iso';
import type { LineKind, Solid } from './build';
import { edgeKind } from './build';
import { FILLS, FILL_ORDER, hexToRgb } from './palette';
import { faceTone, HATCH } from './svg';

const VS_FACE = `#version 300 es
in vec3 aPos;
in vec3 aInfo;
uniform mat4 uM;
out vec3 vInfo;
void main() {
  vInfo = aInfo;
  gl_Position = uM * vec4(aPos, 1.0);
}`;

const FS_FACE = `#version 300 es
precision highp float;
in vec3 vInfo;
uniform vec3 uBase[9];
uniform vec3 uTop[9];
uniform vec3 uHatch[9];
uniform float uDpr;
uniform float uS;
out vec4 o;
float cov(float u, float s) {
  float d = abs(u - s * floor(u / s + 0.5));
  return 1.0 - smoothstep(0.15, 0.95, d);
}
void main() {
  int i = int(vInfo.x + 0.5);
  float tone = vInfo.y;
  vec3 c;
  if (vInfo.z > 1.5) {
    c = tone < 0.5 ? vec3(0.957, 0.961, 0.941) : tone < 1.5 ? vec3(0.925, 0.933, 0.910) : vec3(0.890, 0.902, 0.875);
  } else if (tone > 2.5) {
    float t = tone - 3.0;
    c = t < 0.5 ? uTop[i] : mix(uBase[i], vec3(0.082, 0.102, 0.094), t < 1.5 ? 0.06 : 0.15);
  } else if (tone < 0.5) {
    c = uTop[i];
  } else {
    vec2 p = gl_FragCoord.xy / uDpr;
    float a = cov((p.x - p.y) * 0.70710678, uS);
    if (tone > 1.5) a = max(a, cov((p.x + p.y) * 0.70710678, uS));
    c = mix(uBase[i], uHatch[i], a * 0.5);
  }
  o = vec4(c, 1.0);
}`;

const VS_LINE = `#version 300 es
in vec3 aA;
in vec3 aB;
in vec3 aS;
uniform mat4 uM;
uniform vec2 uView;
uniform float uW[8];
out float vAcross;
out float vAlong;
out float vKind;
out float vHalf;
void main() {
  vec4 ca = uM * vec4(aA, 1.0);
  vec4 cb = uM * vec4(aB, 1.0);
  vec2 pa = (ca.xy * 0.5 + 0.5) * uView;
  vec2 pb = (cb.xy * 0.5 + 0.5) * uView;
  vec2 d = pb - pa;
  float len = length(d);
  vec2 dir = len > 1e-4 ? d / len : vec2(1.0, 0.0);
  vec2 nrm = vec2(-dir.y, dir.x);
  int k = int(aS.z + 0.5);
  float hw = uW[k] * 0.5;
  float ext = hw + 1.0;
  vec2 pos = mix(pa, pb, aS.y) + nrm * aS.x * ext + dir * (aS.y * 2.0 - 1.0) * hw;
  vAcross = aS.x * ext;
  vAlong = aS.y * len;
  vKind = aS.z;
  vHalf = hw;
  float z = mix(ca.z, cb.z, aS.y) - 0.0009;
  gl_Position = vec4(pos / uView * 2.0 - 1.0, z, 1.0);
}`;

const FS_LINE = `#version 300 es
precision highp float;
in float vAcross;
in float vAlong;
in float vKind;
in float vHalf;
uniform vec4 uC[8];
uniform float uDash[8];
out vec4 o;
void main() {
  int k = int(vKind + 0.5);
  float a = clamp(vHalf + 0.5 - abs(vAcross), 0.0, 1.0);
  float dl = uDash[k];
  if (dl > 0.0 && mod(vAlong, dl * 1.85) > dl) discard;
  vec4 c = uC[k];
  o = vec4(c.rgb, c.a * a);
}`;

const KINDS: LineKind[] = ['ink', 'ghost', 'faint', 'stop', 'pulse', 'roller', 'okpulse'];
const KIND_INDEX = Object.fromEntries(KINDS.map((k, i) => [k, i])) as Record<LineKind, number>;
const FILL_INDEX = Object.fromEntries(FILL_ORDER.map((f, i) => [f, i])) as Record<string, number>;

const LINE_W = [1.3, 1.15, 1.0, 1.8, 3.4, 0.8, 3.4, 1.0];
const LINE_DASH = [0, 4.5, 0, 0, 0, 0, 0, 0];
const LINE_C: [number, number, number, number][] = [
  [0.082, 0.102, 0.094, 1],
  [0.082, 0.102, 0.094, 0.8],
  [0.64, 0.675, 0.647, 1],
  [0.788, 0.165, 0.11, 1],
  [0.788, 0.165, 0.11, 1],
  [0.082, 0.102, 0.094, 0.42],
  [0.184, 0.604, 0.373, 1],
  [0, 0, 0, 0],
];

function compile(gl: WebGL2RenderingContext, type: number, src: string): WebGLShader {
  const s = gl.createShader(type)!;
  gl.shaderSource(s, src);
  gl.compileShader(s);
  return s;
}

function link(gl: WebGL2RenderingContext, vs: string, fs: string): { prog: WebGLProgram; shaders: WebGLShader[] } {
  const v = compile(gl, gl.VERTEX_SHADER, vs);
  const f = compile(gl, gl.FRAGMENT_SHADER, fs);
  const prog = gl.createProgram()!;
  gl.attachShader(prog, v);
  gl.attachShader(prog, f);
  gl.linkProgram(prog);
  return { prog, shaders: [v, f] };
}

type F32 = Float32Array<ArrayBuffer>;

function grow(buf: F32, need: number): F32 {
  if (buf.length >= need) return buf;
  let n = buf.length || 4096;
  while (n < need) n *= 2;
  return new Float32Array(n);
}

export class GLRenderer {
  private gl: WebGL2RenderingContext;
  private face!: WebGLProgram;
  private line!: WebGLProgram;
  private faceVao!: WebGLVertexArrayObject;
  private lineVao!: WebGLVertexArrayObject;
  private faceBuf!: WebGLBuffer;
  private lineBuf!: WebGLBuffer;
  private fData: F32 = new Float32Array(0);
  private lData: F32 = new Float32Array(0);
  private u: Record<string, WebGLUniformLocation | null> = {};
  lost = false;

  static create(canvas: HTMLCanvasElement): GLRenderer | null {
    const gl = canvas.getContext('webgl2', { antialias: true, alpha: true, premultipliedAlpha: false, powerPreference: 'low-power' });
    if (!gl) return null;
    return new GLRenderer(canvas, gl);
  }

  private constructor(canvas: HTMLCanvasElement, gl: WebGL2RenderingContext) {
    this.gl = gl;
    canvas.addEventListener('webglcontextlost', (e) => {
      e.preventDefault();
      this.lost = true;
    });
  }

  /** Compiles without blocking where the browser supports parallel compilation. */
  async init(): Promise<boolean> {
    const gl = this.gl;
    const par = gl.getExtension('KHR_parallel_shader_compile');
    const a = link(gl, VS_FACE, FS_FACE);
    const b = link(gl, VS_LINE, FS_LINE);
    if (par) {
      const done = () =>
        gl.getProgramParameter(a.prog, par.COMPLETION_STATUS_KHR) && gl.getProgramParameter(b.prog, par.COMPLETION_STATUS_KHR);
      for (let i = 0; i < 600 && !done(); i++) await new Promise((r) => requestAnimationFrame(() => r(null)));
    }
    if (!gl.getProgramParameter(a.prog, gl.LINK_STATUS) || !gl.getProgramParameter(b.prog, gl.LINK_STATUS)) return false;
    for (const s of [...a.shaders, ...b.shaders]) gl.deleteShader(s);
    this.face = a.prog;
    this.line = b.prog;
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    this.setup();
    return true;
  }

  private setup() {
    const gl = this.gl;
    this.faceBuf = gl.createBuffer()!;
    this.lineBuf = gl.createBuffer()!;

    this.faceVao = gl.createVertexArray()!;
    gl.bindVertexArray(this.faceVao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.faceBuf);
    const fp = gl.getAttribLocation(this.face, 'aPos');
    const fi = gl.getAttribLocation(this.face, 'aInfo');
    gl.enableVertexAttribArray(fp);
    gl.vertexAttribPointer(fp, 3, gl.FLOAT, false, 24, 0);
    gl.enableVertexAttribArray(fi);
    gl.vertexAttribPointer(fi, 3, gl.FLOAT, false, 24, 12);

    this.lineVao = gl.createVertexArray()!;
    gl.bindVertexArray(this.lineVao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.lineBuf);
    const la = gl.getAttribLocation(this.line, 'aA');
    const lb = gl.getAttribLocation(this.line, 'aB');
    const ls = gl.getAttribLocation(this.line, 'aS');
    gl.enableVertexAttribArray(la);
    gl.vertexAttribPointer(la, 3, gl.FLOAT, false, 36, 0);
    gl.enableVertexAttribArray(lb);
    gl.vertexAttribPointer(lb, 3, gl.FLOAT, false, 36, 12);
    gl.enableVertexAttribArray(ls);
    gl.vertexAttribPointer(ls, 3, gl.FLOAT, false, 36, 24);
    gl.bindVertexArray(null);

    for (const n of ['uM', 'uBase', 'uTop', 'uHatch', 'uDpr', 'uS']) this.u['f' + n] = gl.getUniformLocation(this.face, n);
    for (const n of ['uM', 'uView', 'uW', 'uC', 'uDash']) this.u['l' + n] = gl.getUniformLocation(this.line, n);

    gl.useProgram(this.face);
    const base: number[] = [], top: number[] = [], hatch: number[] = [];
    for (const f of FILL_ORDER) {
      base.push(...hexToRgb(FILLS[f].base));
      top.push(...hexToRgb(FILLS[f].top));
      hatch.push(...hexToRgb(FILLS[f].hatch));
    }
    gl.uniform3fv(this.u.fuBase, base);
    gl.uniform3fv(this.u.fuTop, top);
    gl.uniform3fv(this.u.fuHatch, hatch);
    gl.uniform1f(this.u.fuS, HATCH);
    gl.useProgram(this.line);
    gl.uniform1fv(this.u.luW, LINE_W);
    gl.uniform1fv(this.u.luDash, LINE_DASH);
    gl.uniform4fv(this.u.luC, LINE_C.flat());
  }

  draw(solids: Solid[], f: Frame, dpr: number) {
    const gl = this.gl;
    if (this.lost) return;
    const canvas = gl.canvas as HTMLCanvasElement;
    const W = Math.max(1, Math.round(f.w * dpr));
    const H = Math.max(1, Math.round(f.h * dpr));
    if (canvas.width !== W || canvas.height !== H) {
      canvas.width = W;
      canvas.height = H;
    }

    // faces
    let fn = 0;
    let ln = 0;
    let gn = 0;
    const ghostLines: number[] = [];
    let fd = this.fData;
    let ld = this.lData;
    const pushLine = (a: number[], b: number[], k: number, ghost: boolean) => {
      if (ghost) {
        ghostLines.push(a[0], a[1], a[2], b[0], b[1], b[2], k);
        gn++;
        return;
      }
      ld = grow(ld, (ln + 1) * 54);
      const sides = [-1, 0, 1, 0, -1, 1, 1, 0, 1, 1, -1, 1];
      for (let v = 0; v < 6; v++) {
        const o = (ln * 6 + v) * 9;
        ld[o] = a[0]; ld[o + 1] = a[1]; ld[o + 2] = a[2];
        ld[o + 3] = b[0]; ld[o + 4] = b[1]; ld[o + 5] = b[2];
        ld[o + 6] = sides[v * 2]; ld[o + 7] = sides[v * 2 + 1]; ld[o + 8] = k;
      }
      ln++;
    };

    for (const s of solids) {
      const edge = edgeKind(s);
      for (const face of s.faces) {
        const vis = dot(face.n, f.view.rd) > 1e-6;
        const ghost = face.style === 1;
        if (ghost) {
          for (let i = 0; i < face.pts.length; i++) pushLine(face.pts[i], face.pts[(i + 1) % face.pts.length], 1, true);
          continue;
        }
        if (!vis) continue;
        const tone = faceTone(f, face.n);
        const info = [FILL_INDEX[face.fill], face.hatch ? tone : tone + 3, face.style];
        const n = face.pts.length;
        fd = grow(fd, (fn + (n - 2) * 3) * 6);
        for (let i = 1; i + 1 < n; i++) {
          for (const p of [face.pts[0], face.pts[i], face.pts[i + 1]]) {
            const o = fn * 6;
            fd[o] = p[0]; fd[o + 1] = p[1]; fd[o + 2] = p[2];
            fd[o + 3] = info[0]; fd[o + 4] = info[1]; fd[o + 5] = info[2];
            fn++;
          }
        }
        const k = face.style === 2 ? 2 : edge === 'stop' ? 3 : 0;
        for (let i = 0; i < n; i++) pushLine(face.pts[i], face.pts[(i + 1) % n], k, false);
      }
      for (const l of s.lines) pushLine(l.a, l.b, KIND_INDEX[l.kind], l.kind === 'ghost');
    }
    this.fData = fd;
    const lineCount = ln;
    for (let i = 0; i < gn; i++) {
      const g = ghostLines.slice(i * 7, i * 7 + 7);
      pushLine([g[0], g[1], g[2]], [g[3], g[4], g[5]], g[6], false);
    }
    this.lData = ld;

    gl.viewport(0, 0, W, H);
    gl.clearColor(0, 0, 0, 0);
    gl.clearDepth(1);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    const m = matrix(f);

    gl.enable(gl.DEPTH_TEST);
    gl.depthFunc(gl.LESS);
    gl.depthMask(true);
    gl.disable(gl.BLEND);
    gl.enable(gl.POLYGON_OFFSET_FILL);
    gl.polygonOffset(1, 2);
    gl.useProgram(this.face);
    gl.uniformMatrix4fv(this.u.fuM, false, m);
    gl.uniform1f(this.u.fuDpr, dpr);
    gl.bindVertexArray(this.faceVao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.faceBuf);
    gl.bufferData(gl.ARRAY_BUFFER, fd.subarray(0, fn * 6), gl.DYNAMIC_DRAW);
    gl.drawArrays(gl.TRIANGLES, 0, fn);
    gl.disable(gl.POLYGON_OFFSET_FILL);

    gl.enable(gl.BLEND);
    gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    gl.depthMask(false);
    gl.depthFunc(gl.LEQUAL);
    gl.useProgram(this.line);
    gl.uniformMatrix4fv(this.u.luM, false, m);
    gl.uniform2f(this.u.luView, f.w, f.h);
    gl.bindVertexArray(this.lineVao);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.lineBuf);
    gl.bufferData(gl.ARRAY_BUFFER, ld.subarray(0, ln * 54), gl.DYNAMIC_DRAW);
    gl.drawArrays(gl.TRIANGLES, 0, lineCount * 6);
    if (ln > lineCount) {
      gl.disable(gl.DEPTH_TEST);
      gl.drawArrays(gl.TRIANGLES, lineCount * 6, (ln - lineCount) * 6);
    }
    gl.depthMask(true);
    gl.bindVertexArray(null);
  }

  dispose() {
    const gl = this.gl;
    gl.getExtension('WEBGL_lose_context')?.loseContext();
  }
}

function matrix(f: Frame): Float32Array {
  const { rx, ry, rd } = f.view;
  const ax = (2 * f.s) / f.w;
  const by = (-2 * f.s) / f.h;
  const k = -1 / 40;
  return new Float32Array([
    ax * rx[0], by * ry[0], k * rd[0], 0,
    ax * rx[1], by * ry[1], k * rd[1], 0,
    ax * rx[2], by * ry[2], k * rd[2], 0,
    (2 * f.cx) / f.w - 1, 1 - (2 * f.cy) / f.h, 0, 1,
  ]);
}
