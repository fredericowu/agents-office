// Cinematic GFX tier for the Office viewer. ONE module, loaded by a dynamic import the first time "Cinematic" is picked.
// Look target: UX-Proto project game-graphics-poc-cinematic-realistic ("Cinematic (Unreal-like)"): PBR on a half float HDR pipeline,
// ACES filmic tone mapping, image based light from the sky (PMREM), exponential fog, additive light shafts + dust,
// Unreal bloom, then a grade pass (grain, vignette, saturation, contrast, warm tint).
//
// Contract
//   supported(renderer)  -> boolean
//   enter(ctx)           -> { render(dt), resize(w, h, pixelRatio), exit() }
//   ctx = { THREE, renderer, scene, camera, sun, hemi, fill, skyTex, center }   center() -> [x, y, z] of the focused tower (shafts and dust gather there)
//
// Nothing here edits the app's materials, lights or fog for good. The PBR look is done with TWIN materials (a cached MeshStandardMaterial per
// Lambert/Phong/Toon original) that are put on the meshes just before the composer renders and taken off straight after; tone mapping,
// exposure, fog, scene.environment and the light intensities are swapped the same way (try/finally, every frame). Only the sun's shadow map
// size/bias persist while the tier is on, and exit() puts them back and disposes the map.
import { EffectComposer } from './vendor/EffectComposer.js';
import { RenderPass } from './vendor/RenderPass.js';
import { UnrealBloomPass } from './vendor/UnrealBloomPass.js';
import { ShaderPass } from './vendor/ShaderPass.js';
import { OutputPass } from './vendor/OutputPass.js';
import { FXAAShader } from './vendor/FXAAShader.js';

// Every tuned number lives here (the prototype exposes it as window.__cinTune for live tuning).
export const TUNE = {
  exposure: 0.9,
  bloom: { strength: 0.55, radius: 0.85, threshold: 1.0 },
  grade: { grain: 0.045, vignette: 0.65, saturation: 1.05, contrast: 1.14, tint: [1.07, 1.0, 0.88] },
  fogWarm: { color: '#9b8272', mix: 0.55 },   // the POC's brown haze, mixed into the palette's fog colour
  fogDensity: 0.0024,       // FogExp2; the Office is ~600 units across, so this is far lower than the POC's 0.03 (a 15 unit courtyard)
  envIntensity: 0.5,        // envMapIntensity of every twin
  sunScale: 2.8, hemiScale: 0.15, fillScale: 0.45,
  basicBoost: 3.2,          // unlit bright MeshBasic (the sun disc) is lifted into HDR range for the frame so it blooms instead of reading grey
  shadow: { size: 4096, bias: -0.0005, normalBias: 0.12 },
  aa: 'fxaa',               // 'fxaa' | 'none'. Composer MSAA was tried and rejected, see the report: black frames on Safari / Apple GPU (WebGL2)
  shafts: { count: 8, opacity: 0.12, length: 170, wMin: 5, wMax: 13, spread: 55, y: 45 },
  dust: { count: 220, size: 0.28, opacity: 0.35, box: [110, 60, 110] },
  rough: { lambertBase: 0.62, lambertLum: 0.25, glassy: 0.18, emissive: 0.4, phongMin: 0.08, phongMax: 0.6 },
  metal: { phongShiny: 0.2 },  // Phong with shininess >= 80 (car paint, glass, water): a little metal so the sky reflects
  envEvery: 1.0,            // seconds between PMREM rebuilds (the sky drifts slowly)
  center: [0, 0, 0],        // fallback only: ctx.center() (the focused tower) wins every frame
};

const SOFT_GL = /swiftshader|llvmpipe|software/i;

export function supported(renderer) {
  try {
    if (!renderer || !renderer.capabilities || !renderer.capabilities.isWebGL2) return false;
    const gl = renderer.getContext();
    if (!(gl.getExtension('EXT_color_buffer_float') || gl.getExtension('EXT_color_buffer_half_float'))) return false;
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    const name = String((dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER)) || '');
    if (SOFT_GL.test(name)) return false;   // software GL falls back to High
    return true;
  } catch (e) { return false; }
}

const GRADE = {
  uniforms: { tDiffuse: { value: null }, time: { value: 0 }, grain: { value: 0.05 }, vignette: { value: 0.5 }, saturation: { value: 1 }, contrast: { value: 1 }, tint: { value: null } },
  vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }',
  fragmentShader: `
    varying vec2 vUv; uniform sampler2D tDiffuse; uniform float time, grain, vignette, saturation, contrast; uniform vec3 tint;
    float hash(vec2 p){ p = fract(p * vec2(443.897, 441.423)); p += dot(p, p.yx + 19.19); return fract((p.x + p.y) * p.x); }
    void main(){
      vec3 c = texture2D(tDiffuse, vUv).rgb;
      float l = dot(c, vec3(0.2126, 0.7152, 0.0722));
      c = mix(vec3(l), c, saturation);
      c = (c - 0.5) * contrast + 0.5;
      c *= tint;
      vec2 d = vUv - 0.5; d.x *= 1.15;
      float v = smoothstep(0.85, 0.2, length(d) * 1.35);
      c *= mix(1.0 - vignette, 1.0, v);
      float n = hash(vUv * 1000.0 + fract(time) * 37.0) - 0.5;
      c += n * grain * (1.0 - l * 0.6);
      gl_FragColor = vec4(max(c, 0.0), 1.0);
    }`,
};

const SHAFT_FS = `
  varying vec2 vUv; uniform float time, opacity, seed; uniform vec3 color;
  void main(){
    float across = 1.0 - abs(vUv.x - 0.5) * 2.0;
    float along = smoothstep(0.0, 0.18, vUv.y) * (1.0 - smoothstep(0.55, 1.0, vUv.y));
    float flick = 0.75 + 0.25 * sin(time * 0.6 + seed * 6.28 + vUv.y * 4.0);
    float a = pow(across, 1.6) * along * flick * opacity;
    gl_FragColor = vec4(color * a, a);
  }`;
const SHAFT_VS = 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }';

export function enter(ctx) {
  const undo = [];   // a throw anywhere below runs these in reverse: the caller has no handle to exit() yet
  try { return build(ctx, undo); } catch (e) { while (undo.length) { try { undo.pop()(); } catch (e2) { /* keep unwinding */ } } throw e; }
}

function build(ctx, undo) {
  const { THREE, renderer, scene, camera, sun, hemi, fill, skyTex } = ctx;
  const getCenter = typeof ctx.center === 'function' ? ctx.center : () => T.center;
  const T = TUNE;

  // ---- composer: HDR half float target, bloom, ACES output, grade
  // The composer renders several passes per frame; renderer.info would only keep the last one. Count the whole frame, reset once per frame, restore on exit.
  const infoAuto = renderer.info.autoReset;
  const size = renderer.getSize(new THREE.Vector2());
  const pr = renderer.getPixelRatio();
  const rt = new THREE.WebGLRenderTarget(size.x * pr, size.y * pr, { type: THREE.HalfFloatType, colorSpace: THREE.LinearSRGBColorSpace });
  const composer = new EffectComposer(renderer, rt);
  undo.push(() => { composer.dispose(); rt.dispose(); });
  composer.setPixelRatio(pr); composer.setSize(size.x, size.y);
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(size.x, size.y), T.bloom.strength, T.bloom.radius, T.bloom.threshold);
  composer.addPass(bloom);
  composer.addPass(new OutputPass());
  // Anti-aliasing: the canvas's own MSAA does not reach the composer's target, and a multisampled composer target came out black on Safari
  // (see the note at TUNE.aa). FXAA runs on the tone mapped sRGB image, before the grade so the grain stays crisp.
  const fxaa = new ShaderPass(FXAAShader); fxaa.enabled = T.aa === 'fxaa';
  composer.addPass(fxaa);
  const setFxaaRes = (w, h, p) => fxaa.material.uniforms.resolution.value.set(1 / (w * p), 1 / (h * p));
  setFxaaRes(size.x, size.y, pr);
  const grade = new ShaderPass({ ...GRADE, uniforms: THREE.UniformsUtils.clone(GRADE.uniforms) });
  grade.uniforms.tint.value = new THREE.Vector3(1, 1, 1);
  composer.addPass(grade);

  // ---- sky -> PMREM environment
  const pmrem = new THREE.PMREMGenerator(renderer);
  undo.push(() => pmrem.dispose());
  const envScene = new THREE.Scene();
  const skyU = { tSky: { value: skyTex }, ground: { value: new THREE.Color() }, sunDir: { value: new THREE.Vector3(0, 1, 0) }, sunColor: { value: new THREE.Color() } };
  const skyMat = new THREE.ShaderMaterial({
    side: THREE.BackSide, depthWrite: false, uniforms: skyU,
    vertexShader: 'varying vec3 vDir; void main(){ vDir = normalize(position); gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }',
    fragmentShader: `varying vec3 vDir; uniform sampler2D tSky; uniform vec3 ground, sunDir, sunColor;
      void main(){
        float y = vDir.y;
        vec3 c = texture2D(tSky, vec2(0.5, clamp(pow(max(y, 0.0), 0.55), 0.0, 1.0))).rgb;
        c = mix(c, ground, smoothstep(0.0, -0.25, y));
        float s = max(dot(normalize(vDir), normalize(sunDir)), 0.0);
        c += sunColor * (pow(s, 220.0) * 9.0 + pow(s, 14.0) * 0.4);
        gl_FragColor = vec4(c, 1.0);
      }`,
  });
  const skyGeo = new THREE.SphereGeometry(50, 32, 16);
  envScene.add(new THREE.Mesh(skyGeo, skyMat));
  let envRT = null, envT = 0;
  const tmpDir = new THREE.Vector3();
  function refreshEnv() {
    skyU.ground.value.copy(hemi.groundColor);
    skyU.sunColor.value.copy(sun.color);
    skyU.sunDir.value.copy(tmpDir.copy(sun.position).sub(sun.target.position)).normalize();
    const old = envRT;
    envRT = pmrem.fromScene(envScene, 0.04, 0.1, 1000);
    if (old) old.dispose();
  }

  // ---- shadow: persists while the tier is on, restored in exit()
  const sh = sun.shadow, was = { w: sh.mapSize.x, h: sh.mapSize.y, bias: sh.bias, nb: sh.normalBias };
  undo.push(() => { sh.mapSize.set(was.w, was.h); sh.bias = was.bias; sh.normalBias = was.nb; if (sh.map) { sh.map.dispose(); sh.map = null; } });
  sh.mapSize.set(T.shadow.size, T.shadow.size); sh.bias = T.shadow.bias; sh.normalBias = T.shadow.normalBias;
  if (sh.map) { sh.map.dispose(); sh.map = null; }

  // ---- shafts + dust (one group, added here, removed in exit)
  const fx = new THREE.Group(); fx.name = 'cinematic-fx'; scene.add(fx); undo.push(() => scene.remove(fx));
  const shaftMats = [], shafts = [];
  for (let i = 0; i < T.shafts.count; i++) {
    const w = T.shafts.wMin + Math.random() * (T.shafts.wMax - T.shafts.wMin);
    const mat = new THREE.ShaderMaterial({
      vertexShader: SHAFT_VS, fragmentShader: SHAFT_FS, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide, fog: false,
      uniforms: { time: { value: 0 }, opacity: { value: T.shafts.opacity }, seed: { value: Math.random() }, color: { value: new THREE.Color('#ffffff') } },
    });
    const m = new THREE.Mesh(new THREE.PlaneGeometry(w, T.shafts.length), mat);
    m.renderOrder = 5; m.frustumCulled = false; m.userData.i = i; fx.add(m); shaftMats.push(mat); shafts.push(m);
  }
  const dn = T.dust.count, dpos = new Float32Array(dn * 3), [bx, by, bz] = T.dust.box;
  for (let i = 0; i < dn; i++) { dpos[i * 3] = (Math.random() - 0.5) * bx; dpos[i * 3 + 1] = Math.random() * by; dpos[i * 3 + 2] = (Math.random() - 0.5) * bz; }
  const dgeo = new THREE.BufferGeometry(); dgeo.setAttribute('position', new THREE.BufferAttribute(dpos, 3));
  const dust = new THREE.Points(dgeo, new THREE.PointsMaterial({ size: T.dust.size, color: '#ffe8c8', transparent: true, opacity: T.dust.opacity, depthWrite: false, blending: THREE.AdditiveBlending, sizeAttenuation: true, fog: false }));
  dust.frustumCulled = false; dust.renderOrder = 6; fx.add(dust);
  const shaftQ = new THREE.Quaternion(), UP = new THREE.Vector3(0, 1, 0), lightDir = new THREE.Vector3(), shaftPos = new THREE.Vector3();
  let ctr = T.center;
  function layoutShafts(t) {
    lightDir.copy(sun.target.position).sub(sun.position).normalize();   // light travels from the sun towards its target
    shaftQ.setFromUnitVectors(UP, lightDir);
    const [cx, cy, cz] = ctr, n = shafts.length;
    for (let i = 0; i < n; i++) {
      const m = shafts[i], a = (i / n) * Math.PI * 2 + 0.6, r = T.shafts.spread * (0.35 + 0.65 * ((i * 0.618) % 1));
      shaftPos.set(cx + Math.cos(a) * r, cy + T.shafts.y, cz + Math.sin(a) * r).addScaledVector(lightDir, T.shafts.length * 0.32);
      m.position.copy(shaftPos); m.quaternion.copy(shaftQ); m.rotateY(i * 0.7);
      const u = shaftMats[i].uniforms; u.color.value.copy(sun.color); u.time.value = t; u.opacity.value = T.shafts.opacity * (0.8 + (i % 3) * 0.2);
    }
  }
  fx.position.set(0, 0, 0);

  // ---- PBR twins
  const twins = new Map();   // original material -> { twin, stamp, sig }; pruned every 240 frames so a disposed tower leaves no twins behind
  let stamp = 0;
  function boost(m) {
    if (!m || !(m.isSpriteMaterial || (m.isMeshBasicMaterial && !m.transparent)) || m.userData.__cinB === stamp) return;
    if (m.color.r * 0.2126 + m.color.g * 0.7152 + m.color.b * 0.0722 < 0.8) return;
    m.userData.__cinB = stamp; boosted.push(m, m.color.clone()); m.color.multiplyScalar(T.basicBoost);
  }
  function eligible(m) { return m && (m.isMeshLambertMaterial || m.isMeshPhongMaterial || m.isMeshToonMaterial); }
  function twinFor(m) {
    if (!eligible(m)) return null;
    let e = twins.get(m);
    if (!e) { e = { twin: new THREE.MeshStandardMaterial(), stamp: -1, sig: -1 }; twins.set(m, e); }
    if (e.stamp === stamp) return e.twin;
    e.stamp = stamp;
    const t = e.twin, R = T.rough;
    t.color.copy(m.color); t.emissive.copy(m.emissive); t.emissiveIntensity = m.emissiveIntensity;
    t.opacity = m.opacity; t.transparent = m.transparent; t.map = m.map || null; t.emissiveMap = m.emissiveMap || null; t.alphaMap = m.alphaMap || null;
    t.vertexColors = m.vertexColors; t.flatShading = m.flatShading; t.alphaTest = m.alphaTest; t.side = m.side; t.shadowSide = m.shadowSide;
    t.depthWrite = m.depthWrite; t.depthTest = m.depthTest; t.blending = m.blending; t.colorWrite = m.colorWrite;
    t.polygonOffset = m.polygonOffset; t.polygonOffsetFactor = m.polygonOffsetFactor; t.polygonOffsetUnits = m.polygonOffsetUnits;
    t.fog = m.fog; t.visible = m.visible; t.envMapIntensity = T.envIntensity;
    // roughness/metalness by material kind
    const lum = m.color.r * 0.2126 + m.color.g * 0.7152 + m.color.b * 0.0722;
    let r, mt = 0;
    if (m.isMeshPhongMaterial) {
      r = Math.min(R.phongMax, Math.max(R.phongMin, Math.sqrt(2 / (m.shininess + 2))));
      if (m.shininess >= 80) mt = T.metal.phongShiny;
    } else r = R.lambertBase + R.lambertLum * lum;
    if (m.transparent && m.opacity < 1) r = Math.min(r, R.glassy);
    if (m.emissiveMap) r = Math.min(r, R.emissive);
    t.roughness = r; t.metalness = mt;
    const sig = (t.map ? 1 : 0) | (t.emissiveMap ? 2 : 0) | (t.alphaMap ? 4 : 0) | (t.vertexColors ? 8 : 0) | (t.transparent ? 16 : 0) | (t.flatShading ? 32 : 0) | (t.alphaTest > 0 ? 64 : 0) | (t.side << 7);
    if (sig !== e.sig) { e.sig = sig; t.needsUpdate = true; }
    return t;
  }
  const swapped = [], boosted = [];   // swapped: [mesh, original material or array]; boosted: [material, original colour]
  function swapIn() {
    stamp++; swapped.length = 0;
    if (stamp % 240 === 0) for (const [k, e] of twins) if (e.stamp < stamp - 240) { e.twin.dispose(); twins.delete(k); }
    scene.traverseVisible((o) => {
      if (o.isSprite) { boost(o.material); return; }
      if (!o.isMesh) return;
      const m = o.material;
      if (Array.isArray(m)) m.forEach(boost); else boost(m);
      if (Array.isArray(m)) {
        let any = false; const arr = m.map((x) => { const t = twinFor(x); if (t) any = true; return t || x; });
        if (any) { swapped.push(o, m); o.material = arr; }
      } else { const t = twinFor(m); if (t) { swapped.push(o, m); o.material = t; } }
    });
  }
  function swapOut() {
    for (let i = 0; i < swapped.length; i += 2) swapped[i].material = swapped[i + 1]; swapped.length = 0;
    for (let i = 0; i < boosted.length; i += 2) boosted[i].color.copy(boosted[i + 1]); boosted.length = 0;
  }

  // ---- per-frame swap of the global state
  const fog = new THREE.FogExp2('#ffffff', T.fogDensity), warmC = new THREE.Color();
  let time = 0;
  function render(dt) {
    time += dt;
    renderer.info.reset();
    envT -= dt; if (envT <= 0 || !envRT) { refreshEnv(); envT = T.envEvery; }
    ctr = getCenter() || T.center;
    dust.position.set(ctr[0] - bx / 2, ctr[1], ctr[2] - bz / 2);
    layoutShafts(time);
    const dp = dust.geometry.attributes.position, by0 = T.dust.box[1];
    for (let i = 0; i < dp.count; i++) { let y = dp.getY(i) + dt * 0.6; if (y > by0) y = 0; dp.setY(i, y); dp.setX(i, dp.getX(i) + Math.sin(time * 0.3 + i) * dt * 0.4); }
    dp.needsUpdate = true;
    // live-tunable values
    bloom.strength = T.bloom.strength; bloom.radius = T.bloom.radius; bloom.threshold = T.bloom.threshold;
    const g = grade.uniforms, G = T.grade;
    g.grain.value = G.grain; g.vignette.value = G.vignette; g.saturation.value = G.saturation; g.contrast.value = G.contrast; g.tint.value.set(G.tint[0], G.tint[1], G.tint[2]); g.time.value = time;
    // swap in
    const sv = { tm: renderer.toneMapping, ex: renderer.toneMappingExposure, fog: scene.fog, env: scene.environment, sun: sun.intensity, hemi: hemi.intensity, fill: fill.intensity };
    const baseFogColor = scene.fog && scene.fog.color ? scene.fog.color : null;
    try {
      if (baseFogColor) { fog.color.copy(baseFogColor); if (T.fogWarm.mix > 0) fog.color.lerp(warmC.set(T.fogWarm.color), T.fogWarm.mix); }
      fog.density = T.fogDensity;
      scene.fog = baseFogColor ? fog : null;
      scene.environment = envRT ? envRT.texture : null;
      renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = T.exposure;
      sun.intensity *= T.sunScale; hemi.intensity *= T.hemiScale; fill.intensity *= T.fillScale;
      swapIn();
      composer.render(dt);
    } finally {
      swapOut();
      renderer.setRenderTarget(null);   // a throw between composer passes leaves an offscreen target bound; the High fallback draws next
      sun.intensity = sv.sun; hemi.intensity = sv.hemi; fill.intensity = sv.fill;
      renderer.toneMapping = sv.tm; renderer.toneMappingExposure = sv.ex;
      scene.fog = sv.fog; scene.environment = sv.env;
    }
  }
  function resize(w, h, pixelRatio) { composer.setPixelRatio(pixelRatio); composer.setSize(w, h); setFxaaRes(w, h, pixelRatio); }
  function exit() {
    swapOut();
    scene.remove(fx);
    fx.traverse((o) => { if (o.geometry) o.geometry.dispose(); if (o.material) o.material.dispose(); });
    for (const e of twins.values()) e.twin.dispose();
    twins.clear();
    composer.passes.forEach((p) => { if (p.dispose) p.dispose(); });
    composer.dispose(); rt.dispose();
    if (envRT) envRT.dispose(); pmrem.dispose(); skyMat.dispose(); skyGeo.dispose();
    renderer.info.autoReset = infoAuto;
    sh.mapSize.set(was.w, was.h); sh.bias = was.bias; sh.normalBias = was.nb;
    if (sh.map) { sh.map.dispose(); sh.map = null; }
  }
  renderer.info.autoReset = false;   // last step of enter(): a throw above leaves the HUD counters alone
  return { render, resize, exit };
}
