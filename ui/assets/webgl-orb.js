/* Live orb. Raw WebGL, no dependencies. Falls back to a still image. */
(function () {
  var VERT = [
    'attribute vec2 p;',
    'void main(){ gl_Position = vec4(p, 0.0, 1.0); }'
  ].join('\n');

  var FRAG = [
    'precision highp float;',
    'uniform vec2 uRes;',
    'uniform float uTime;',
    'uniform float uSeed;',
    'uniform float uK;',
    'uniform float uZoom;',
    '',
    'float hash(vec3 p){',
    '  p = fract(p * 0.3183099 + vec3(0.71, 0.113, 0.419));',
    '  p *= 17.0;',
    '  return fract(p.x * p.y * p.z * (p.x + p.y + p.z));',
    '}',
    'float vnoise(vec3 x){',
    '  vec3 i = floor(x), f = fract(x);',
    '  f = f * f * (3.0 - 2.0 * f);',
    '  float a = mix(mix(mix(hash(i), hash(i + vec3(1,0,0)), f.x),',
    '                    mix(hash(i + vec3(0,1,0)), hash(i + vec3(1,1,0)), f.x), f.y),',
    '                mix(mix(hash(i + vec3(0,0,1)), hash(i + vec3(1,0,1)), f.x),',
    '                    mix(hash(i + vec3(0,1,1)), hash(i + vec3(1,1,1)), f.x), f.y), f.z);',
    '  return a;',
    '}',
    'float fbm3(vec3 p){ return vnoise(p) * 0.55 + vnoise(p * 2.13 + 7.3) * 0.30 + vnoise(p * 4.37 - 3.1) * 0.15; }',
    'float fbm2(vec3 p){ return vnoise(p) * 0.62 + vnoise(p * 2.13 + 7.3) * 0.38; }',
    '',
    'vec3 pal(float t){',
    '  t = clamp(t, 0.0, 1.0);',
    '  vec3 c = mix(vec3(0.30,0.04,0.60), vec3(0.62,0.06,0.78), smoothstep(0.00,0.26,t));',
    '  c = mix(c, vec3(0.92,0.16,0.74), smoothstep(0.26,0.46,t));',
    '  c = mix(c, vec3(0.95,0.38,0.55), smoothstep(0.46,0.62,t));',
    '  c = mix(c, vec3(0.93,0.58,0.28), smoothstep(0.62,0.78,t));',
    '  c = mix(c, vec3(0.72,0.45,0.80), smoothstep(0.78,0.88,t));',
    '  c = mix(c, vec3(0.92,0.90,1.00), smoothstep(0.88,1.00,t));',
    '  return c;',
    '}',
    '',
    'void main(){',
    '  vec2 uv = (gl_FragCoord.xy - 0.5 * uRes) / (0.5 * min(uRes.x, uRes.y)) * uZoom;',
    '  float r = length(uv);',
    '  float a = atan(uv.y, uv.x);',
    '  float t = uTime;',
    '',
    '  float edge = 1.0 + 0.006 * sin(a * 3.0 + 0.7 + t * 0.10) + 0.004 * sin(a * 5.0 - 1.9 - t * 0.07);',
    '  float rr = r / edge;',
    '  if (rr > 1.0) { gl_FragColor = vec4(0.0); return; }',
    '',
    '  float z = sqrt(max(0.0, 1.0 - rr * rr));',
    '  vec3 n = vec3(uv / edge, z);',
    '  float rot = t * 0.035 + uSeed;',
    '  mat2 R = mat2(cos(rot), -sin(rot), sin(rot), cos(rot));',
    '  n.xy = R * n.xy;',
    '',
    '  vec3 col = vec3(0.032, 0.012, 0.072);',
    '',
    '  vec2 gp = vec2(uv.x / edge, (uv.y / edge) + 0.42);',
    '  float glow = exp(-dot(gp, gp) / 0.30);',
    '  col += glow * mix(vec3(0.62, 0.20, 0.98), vec3(0.95, 0.34, 0.52), smoothstep(0.0, 0.75, rr)) * 0.70;',
    '',
    '  float ang = t * 0.13;',
    '  mat2 Rg = mat2(cos(ang), -sin(ang), sin(ang), cos(ang));',
    '  vec2 u2 = Rg * (uv / edge);',
    '  vec2 gp2 = u2 - vec2(0.34, 0.10);',
    '  float lobe = exp(-dot(gp2, gp2) / 0.16);',
    '  col += lobe * vec3(0.72, 0.26, 0.86) * 0.26;',
    '  vec2 gp3 = u2 + vec2(0.30, 0.42);',
    '  float lobe2 = exp(-dot(gp3, gp3) / 0.12);',
    '  col += lobe2 * vec3(0.34, 0.14, 0.80) * 0.20;',
    '',
'  float band = 0.5 + 0.5 * sin(a * 1.0 + 1.15 + t * 0.09);',
    '  col *= 1.0 + 0.10 * band * smoothstep(0.20, 1.0, rr);',
    '',
    '  float sheen = pow(clamp(dot(n, normalize(vec3(-0.46, 0.58, 0.67))), 0.0, 1.0), 4.0);',
    '  col += sheen * vec3(0.26, 0.14, 0.46) * 0.50;',
    '',
    '  float warm = smoothstep(0.35, -0.90, n.y);',
    '  vec3 rimc = mix(vec3(0.58, 0.30, 1.00), vec3(1.00, 0.50, 0.40), warm);',
    '  float fresSoft = pow(1.0 - z, 2.2);',
    '  float fresHard = pow(1.0 - z, 7.0);',
    '  col += fresSoft * rimc * 0.55;',
    '  col += fresHard * mix(rimc, vec3(1.0), 0.35) * 1.35;',
    '',
    '  float spec = pow(clamp(dot(n, normalize(vec3(-0.36, 0.52, 0.78))), 0.0, 1.0), 150.0);',
    '  col += spec * vec3(1.0, 0.96, 1.0) * 0.55;',
    '  float spec2 = pow(clamp(dot(n, normalize(vec3(-0.30, 0.46, 0.83))), 0.0, 1.0), 14.0);',
    '  col += spec2 * vec3(0.42, 0.30, 0.62) * 0.22;',
    '  col += smoothstep(-0.2, 1.0, n.y) * vec3(0.09, 0.05, 0.20) * 0.45;',
    '',
    '  col = clamp(col, 0.0, 1.0);',
    '  float alpha = clamp((edge - r) / 0.004, 0.0, 1.0);',
'  gl_FragColor = vec4(col * alpha, alpha);',
    '}'
  ].join('\n');

  function compile(gl, type, src) {
    var s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
      var log = gl.getShaderInfoLog(s);
      gl.deleteShader(s);
      throw new Error('shader: ' + log);
    }
    return s;
  }

  function mount(canvas, opts) {
    opts = opts || {};
    var seed = opts.seed == null ? 0 : opts.seed;
    var maxFps = opts.maxFps == null ? 30 : opts.maxFps;
    var gl = canvas.getContext('webgl', { alpha: true, antialias: false, premultipliedAlpha: true, depth: false, powerPreference: 'low-power' })
          || canvas.getContext('experimental-webgl', { alpha: true, premultipliedAlpha: true });
    if (!gl) return null;

    var prog, uRes, uTime, uSeed, uK, uZoom;
    try {
      prog = gl.createProgram();
      gl.attachShader(prog, compile(gl, gl.VERTEX_SHADER, VERT));
      gl.attachShader(prog, compile(gl, gl.FRAGMENT_SHADER, FRAG));
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error('link: ' + gl.getProgramInfoLog(prog));
      gl.useProgram(prog);
      var buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      var loc = gl.getAttribLocation(prog, 'p');
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
      uRes = gl.getUniformLocation(prog, 'uRes');
      uTime = gl.getUniformLocation(prog, 'uTime');
      uSeed = gl.getUniformLocation(prog, 'uSeed');
      uK = gl.getUniformLocation(prog, 'uK');
      uZoom = gl.getUniformLocation(prog, 'uZoom');
      gl.uniform1f(uZoom, opts.zoom == null ? 1.0 : opts.zoom);
      gl.uniform1f(uK, opts.k == null ? 0.052 : opts.k);
      gl.uniform1f(uSeed, seed);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      gl.clearColor(0, 0, 0, 0);
    } catch (e) {
      return null;
    }

    var dprCap = opts.dprCap == null ? 1.5 : opts.dprCap;
    var w = 0, h = 0;
    function size() {
      var rect = canvas.getBoundingClientRect();
      var dpr = Math.min(window.devicePixelRatio || 1, dprCap);
      var nw = Math.max(1, Math.round(rect.width * dpr));
      var nh = Math.max(1, Math.round(rect.height * dpr));
      if (nw !== w || nh !== h) {
        w = nw; h = nh;
        canvas.width = w; canvas.height = h;
        gl.viewport(0, 0, w, h);
      }
    }

    var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)');
    var still = reduce && reduce.matches;
    var t0 = performance.now();
    var frame = 0, raf = 0, visible = true, last = 0, minGap = 1000 / maxFps;

    function draw(now) {
      size();
      gl.uniform2f(uRes, w, h);
      gl.uniform1f(uTime, still ? 0 : (now - t0) / 1000);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }

    function loop(now) {
      raf = requestAnimationFrame(loop);
      if (!visible) return;
      if (now - last < minGap) return;
      last = now;
      draw(now);
    }

    function start() { if (!raf && !still) raf = requestAnimationFrame(loop); }
    function stop() { if (raf) { cancelAnimationFrame(raf); raf = 0; } }

    size();
    draw(performance.now());

    if (!still) {
      if ('IntersectionObserver' in window) {
        new IntersectionObserver(function (es) {
          visible = es[0].isIntersecting;
        }, { threshold: 0 }).observe(canvas);
      }
      document.addEventListener('visibilitychange', function () {
        if (document.hidden) { visible = false; } else { visible = true; }
      });
      start();
    }

    if (reduce && reduce.addEventListener) {
      reduce.addEventListener('change', function (e) {
        still = e.matches;
        if (still) { stop(); draw(performance.now()); } else { t0 = performance.now() - 0; start(); }
      });
    }

    canvas.addEventListener('webglcontextlost', function (e) { e.preventDefault(); stop(); });

    return {
      renderAt: function (sec) { size(); gl.uniform2f(uRes, w, h); gl.uniform1f(uTime, sec); gl.clear(gl.COLOR_BUFFER_BIT); gl.drawArrays(gl.TRIANGLES, 0, 3); },
      stop: stop,
      start: start,
      destroy: function () { stop(); var ext = gl.getExtension('WEBGL_lose_context'); if (ext) ext.loseContext(); },
      isStatic: function () { return still; }
    };
  }

  window.WebglOrb = { mount: mount };
})();
