"use client";

import { useEffect, useRef } from "react";

const VERT_SRC = `
attribute vec2 a_pos;
void main() {
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

// Silky low-power WebGL aurora + gentle mouse parallax + micro film grain.
const FRAG_SRC = `
precision mediump float;
uniform vec2 u_res;
uniform vec2 u_mouse;
uniform float u_time;

float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123);
}

float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x),
    f.y
  );
}

void main() {
  vec2 uv = gl_FragCoord.xy / max(u_res, vec2(1.0));
  vec2 p = uv - 0.5;
  p.x *= u_res.x / max(u_res.y, 1.0);

  vec2 m = (u_mouse - 0.5) * vec2(0.24, 0.16);
  float t = u_time * 0.13;

  // Domain warp for organic liquid aurora flow (2 cheap octaves).
  float warp = noise(p * 1.6 + vec2(t * 0.35, -t * 0.25)) * 0.35;
  vec2 wp = p + vec2(warp, -warp * 0.7);

  vec2 c1 = vec2(sin(t * 0.85) * 0.48, cos(t * 0.65) * 0.28) + m;
  vec2 c2 = vec2(cos(t * 0.60) * 0.52, sin(t * 0.80) * 0.34) - m * 0.7;
  vec2 c3 = vec2(sin(t * 0.45 + 2.1) * 0.40, cos(t * 0.50 + 1.1) * 0.38) + m * 0.4;
  vec2 c4 = vec2(cos(t * 0.72 + 0.9) * 0.32, sin(t * 0.42 + 2.5) * 0.26);

  float d1 = exp(-3.1 * dot(wp - c1, wp - c1));
  float d2 = exp(-3.5 * dot(wp - c2, wp - c2));
  float d3 = exp(-4.0 * dot(wp - c3, wp - c3));
  float d4 = exp(-5.0 * dot(p - c4, p - c4));

  vec3 base     = vec3(0.035, 0.043, 0.063); // #090B10 obsidian
  vec3 cerulean = vec3(0.220, 0.741, 0.973); // #38BDF8 Stitch primary
  vec3 indigo   = vec3(0.435, 0.415, 0.955); // soft violet-indigo
  vec3 emerald  = vec3(0.063, 0.725, 0.506); // #10B981 Stitch emerald
  vec3 cyan     = vec3(0.133, 0.827, 0.933); // delicate specular mist

  vec3 col = base;
  col += cerulean * d1 * 0.115;
  col += indigo   * d2 * 0.090;
  col += emerald  * d3 * 0.050;
  col += cyan     * d4 * 0.045;

  // Soft horizon sheen keeping reading contrast calm.
  float vig = smoothstep(1.32, 0.20, length(p));
  col = mix(base * 0.88, col, vig);

  // Subtle grain prevents 8-bit gradient banding.
  float grain = (hash(gl_FragCoord.xy + fract(u_time)) - 0.5) * 0.012;
  gl_FragColor = vec4(col + grain, 1.0);
}
`;

export function AmbientShader() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

    const gl = canvas.getContext("webgl", {
      alpha: false,
      antialias: false,
      depth: false,
      stencil: false,
      powerPreference: "low-power",
      preserveDrawingBuffer: false,
    });
    if (!gl) return;

    function compile(type: number, src: string) {
      const s = gl!.createShader(type);
      if (!s) return null;
      gl!.shaderSource(s, src);
      gl!.compileShader(s);
      if (!gl!.getShaderParameter(s, gl!.COMPILE_STATUS)) {
        gl!.deleteShader(s);
        return null;
      }
      return s;
    }

    const vs = compile(gl.VERTEX_SHADER, VERT_SRC);
    const fs = compile(gl.FRAGMENT_SHADER, FRAG_SRC);
    if (!vs || !fs) return;

    const prog = gl.createProgram();
    if (!prog) return;
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return;

    gl.useProgram(prog);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(
      gl.ARRAY_BUFFER,
      new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]),
      gl.STATIC_DRAW
    );
    const posLoc = gl.getAttribLocation(prog, "a_pos");
    gl.enableVertexAttribArray(posLoc);
    gl.vertexAttribPointer(posLoc, 2, gl.FLOAT, false, 0, 0);

    const resLoc = gl.getUniformLocation(prog, "u_res");
    const mouseLoc = gl.getUniformLocation(prog, "u_mouse");
    const timeLoc = gl.getUniformLocation(prog, "u_time");

    const SCALE = 0.4; // Low fill-rate (<16% native pixels).
    const resize = () => {
      const w = Math.max(240, Math.floor(window.innerWidth * SCALE));
      const h = Math.max(160, Math.floor(window.innerHeight * SCALE));
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
        gl.viewport(0, 0, w, h);
      }
    };
    resize();

    let targetX = 0.5;
    let targetY = 0.5;
    let curX = 0.5;
    let curY = 0.5;
    const onMove = (e: PointerEvent) => {
      targetX = e.clientX / Math.max(1, window.innerWidth);
      targetY = 1.0 - e.clientY / Math.max(1, window.innerHeight);
    };

    window.addEventListener("resize", resize, { passive: true });
    window.addEventListener("pointermove", onMove, { passive: true });

    let rafId = 0;
    let lastDraw = 0;
    let paused = document.hidden;
    const start = performance.now();
    const onVis = () => {
      paused = document.hidden;
    };
    document.addEventListener("visibilitychange", onVis);

    const frame = (now: number) => {
      rafId = requestAnimationFrame(frame);
      if (paused || now - lastDraw < 33) return; // ~30fps cap
      lastDraw = now;
      curX += (targetX - curX) * 0.04;
      curY += (targetY - curY) * 0.04;
      gl.uniform2f(resLoc, canvas.width, canvas.height);
      gl.uniform2f(mouseLoc, curX, curY);
      gl.uniform1f(timeLoc, (now - start) / 1000);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    };
    rafId = requestAnimationFrame(frame);

    return () => {
      cancelAnimationFrame(rafId);
      window.removeEventListener("resize", resize);
      window.removeEventListener("pointermove", onMove);
      document.removeEventListener("visibilitychange", onVis);
      gl.deleteBuffer(buf);
      gl.deleteProgram(prog);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
    };
  }, []);

  return (
    <div
      aria-hidden="true"
      className="pointer-events-none fixed inset-0 z-0 overflow-hidden"
      style={{
        background:
          "radial-gradient(60% 45% at 20% 15%, rgba(56,189,248,0.10), transparent 65%), " +
          "radial-gradient(50% 45% at 85% 25%, rgba(99,102,241,0.08), transparent 65%), " +
          "radial-gradient(45% 40% at 55% 90%, rgba(16,185,129,0.05), transparent 65%), #090B10",
      }}
    >
      <canvas ref={canvasRef} className="h-full w-full opacity-95" />
    </div>
  );
}
