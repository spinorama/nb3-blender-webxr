import * as THREE from "./vendor/three.module.js";
import { XRButton } from "./vendor/XRButton.js";
import {
  CUBEMAP_FACE_BASES,
  depthShellVertexShader,
  depthShellFragmentShader,
} from "./shaders.js";

const FACE_NAMES = ["nz", "px", "pz", "nx", "py", "ny"];
const VIEW_MODES = [
  { id: "track_a", short: "Parallax", label: "Track A: Multi-Layer Parallax", depthStrength: 1.0, showFg: true, useCombined: false },
  { id: "shell_only", short: "Shell Only", label: "Layer 0 Only (Inpainted Shell)", depthStrength: 1.0, showFg: false, useCombined: false },
  { id: "flat_360", short: "Flat 360°", label: "Flat 360° Sphere (Before)", depthStrength: 0.0, showFg: false, useCombined: true },
];

const isMobile = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);

const state = {
  bundleName: new URLSearchParams(window.location.search).get("bundle") || "demo_kitchen",
  manifest: null,
  activeNodeIndex: 0,
  activeVariantId: null,
  viewModeIndex: 0,
  edgeGuardMeters: 1.25,
  autoSway: isMobile, // Enable gentle parallax sway on mobile by default so 3D depth pops immediately!
  gyroEnabled: false,
  gyroBaseline: null,
  gyroOffset: { x: 0, y: 0, yaw: 0, pitch: 0 },
  swayTime: 0,
  fps: 0,
  hasLocalBackend: false,
};

// --- Three.js Scene & WebXR Setup ---
const container = document.getElementById("viewport");
const renderer = new THREE.WebGLRenderer({
  antialias: !isMobile, // Mobile screens are already 3x DPR; skipping MSAA boosts mobile framerate
  powerPreference: "high-performance",
  alpha: false,
});
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, isMobile ? 2 : 2));
renderer.setSize(window.innerWidth, window.innerHeight);
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.toneMapping = THREE.NoToneMapping;
renderer.xr.enabled = true;
renderer.xr.setReferenceSpaceType("local-floor");
renderer.domElement.style.touchAction = "none";
container.appendChild(renderer.domElement);

// Native Meta Quest 3 WebXR Enter VR button (only shown prominently when WebXR is available)
const xrBtn = XRButton.createButton(renderer, {
  optionalFeatures: ["local-floor", "bounded-floor", "hand-tracking"],
});
xrBtn.id = "quest-xr-btn";
xrBtn.style.bottom = isMobile ? "84px" : "24px";
document.body.appendChild(xrBtn);
// Hide ugly "WEBXR NOT AVAILABLE" badge on standard desktop/iOS browsers so UI stays crisp
if (!("xr" in navigator)) {
  xrBtn.style.display = "none";
} else {
  navigator.xr.isSessionSupported("immersive-vr").then((ok) => {
    if (!ok) xrBtn.style.display = "none";
  }).catch(() => {
    xrBtn.style.display = "none";
  });
}

const scene = new THREE.Scene();
scene.background = new THREE.Color(0x0b0d11);

const camera = new THREE.PerspectiveCamera(isMobile ? 76 : 72, window.innerWidth / window.innerHeight, 0.05, 100);
const playerRig = new THREE.Group();
playerRig.add(camera);
scene.add(playerRig);
camera.position.set(0, 1.6, 0);

const roomGroup = new THREE.Group();
scene.add(roomGroup);

// Tessellation: 128x128 on Quest/Desktop (~196k tris/shell), 96x96 on phones (~110k tris/shell -> 60fps mobile)
const GRID_SEGMENTS = isMobile ? 96 : 128;
const sharedPlaneGeom = new THREE.PlaneGeometry(2, 2, GRID_SEGMENTS, GRID_SEGMENTS);

const shellMeshes = {};
const fgMeshes = {};
const textureCache = new Map();
const textureLoader = new THREE.TextureLoader();

const teleportMarkers = new THREE.Group();
scene.add(teleportMarkers);

// --- In-VR Floating Status HUD ---
const vrHudCanvas = document.createElement("canvas");
vrHudCanvas.width = 768;
vrHudCanvas.height = 176;
const vrHudCtx = vrHudCanvas.getContext("2d");
const vrHudTex = new THREE.CanvasTexture(vrHudCanvas);
vrHudTex.colorSpace = THREE.SRGBColorSpace;
const vrHudMesh = new THREE.Mesh(
  new THREE.PlaneGeometry(0.95, 0.22),
  new THREE.MeshBasicMaterial({ map: vrHudTex, transparent: true, opacity: 0.9, depthTest: false })
);
vrHudMesh.renderOrder = 999;
vrHudMesh.position.set(0, 0.72, -1.65);
vrHudMesh.rotation.x = -0.22;
vrHudMesh.visible = false;
scene.add(vrHudMesh);

function redrawVrHud() {
  const mode = VIEW_MODES[state.viewModeIndex];
  const variant = getActiveVariant();
  const node = getActiveNode();

  vrHudCtx.clearRect(0, 0, vrHudCanvas.width, vrHudCanvas.height);
  vrHudCtx.fillStyle = "rgba(12, 16, 24, 0.84)";
  vrHudCtx.beginPath();
  vrHudCtx.roundRect(8, 8, 752, 160, 20);
  vrHudCtx.fill();
  vrHudCtx.strokeStyle = "rgba(116, 185, 255, 0.55)";
  vrHudCtx.lineWidth = 3;
  vrHudCtx.stroke();

  vrHudCtx.fillStyle = "#74b9ff";
  vrHudCtx.font = "bold 24px system-ui, sans-serif";
  vrHudCtx.fillText(`MODE: ${mode.label}`, 28, 50);

  vrHudCtx.fillStyle = "#ffffff";
  vrHudCtx.font = "22px system-ui, sans-serif";
  vrHudCtx.fillText(
    `DESIGN: ${variant ? variant.label : "Loading..."}   |   NODE: ${node ? node.label : "-"}`,
    28,
    92
  );

  vrHudCtx.fillStyle = "#a5b1c2";
  vrHudCtx.font = "19px system-ui, sans-serif";
  vrHudCtx.fillText(
    `Right Trigger/A: A/B Mode   •   Left Trigger/X: Variant   •   B/Grip: Node   •   ${state.fps} FPS`,
    28,
    138
  );
  vrHudTex.needsUpdate = true;
}

// --- Build Face Materials & Meshes ---
function createLayerMaterial(faceName, isForeground) {
  const basis = CUBEMAP_FACE_BASES[faceName];
  return new THREE.ShaderMaterial({
    uniforms: {
      uColorMap: { value: null },
      uDepthMap: { value: null },
      uRight: { value: new THREE.Vector3(...basis.right) },
      uUp: { value: new THREE.Vector3(...basis.up) },
      uForward: { value: new THREE.Vector3(...basis.forward) },
      uNearMeters: { value: 0.15 },
      uFarMeters: { value: 25.0 },
      uDepthStrength: { value: 1.0 },
      uFlatRadius: { value: 6.0 },
      uIsForeground: { value: isForeground ? 1.0 : 0.0 },
      uTexelStep: { value: 1.5 / GRID_SEGMENTS },
      uDepthBias: { value: isForeground ? 0.012 : 0.0 },
      uEdgeGuardMeters: { value: state.edgeGuardMeters },
      uOpacity: { value: 1.0 },
    },
    vertexShader: depthShellVertexShader,
    fragmentShader: depthShellFragmentShader,
    side: THREE.FrontSide,
    transparent: isForeground,
    depthWrite: true,
    depthTest: true,
  });
}

for (const face of FACE_NAMES) {
  const shellMesh = new THREE.Mesh(sharedPlaneGeom, createLayerMaterial(face, false));
  shellMesh.frustumCulled = false;
  shellMesh.renderOrder = 1;
  roomGroup.add(shellMesh);
  shellMeshes[face] = shellMesh;

  const fgMesh = new THREE.Mesh(sharedPlaneGeom, createLayerMaterial(face, true));
  fgMesh.frustumCulled = false;
  fgMesh.renderOrder = 2;
  roomGroup.add(fgMesh);
  fgMeshes[face] = fgMesh;
}

function loadTextureCached(url, isDepth = false, bustCache = false) {
  const key = `${url}|${isDepth ? "d" : "c"}`;
  if (!bustCache && textureCache.has(key)) {
    return Promise.resolve(textureCache.get(key));
  }
  const fetchUrl = bustCache ? `${url}?t=${Date.now()}` : url;
  return new Promise((resolve, reject) => {
    textureLoader.load(
      fetchUrl,
      (tex) => {
        if (isDepth) {
          tex.minFilter = THREE.NearestFilter;
          tex.magFilter = THREE.NearestFilter;
          tex.generateMipmaps = false;
          tex.colorSpace = THREE.NoColorSpace;
        } else {
          tex.minFilter = THREE.LinearMipmapLinearFilter;
          tex.magFilter = THREE.LinearFilter;
          tex.anisotropy = Math.min(8, renderer.capabilities.getMaxAnisotropy());
          tex.colorSpace = THREE.SRGBColorSpace;
        }
        tex.wrapS = THREE.ClampToEdgeWrapping;
        tex.wrapT = THREE.ClampToEdgeWrapping;
        tex.needsUpdate = true;
        if (textureCache.has(key)) {
          textureCache.get(key).dispose();
        }
        textureCache.set(key, tex);
        resolve(tex);
      },
      undefined,
      reject
    );
  });
}

function getActiveNode() {
  if (!state.manifest || !state.manifest.nodes.length) return null;
  return state.manifest.nodes[state.activeNodeIndex] || state.manifest.nodes[0];
}

function getActiveVariant() {
  if (!state.manifest) return null;
  return (
    state.manifest.variants.find((v) => v.id === state.activeVariantId) ||
    state.manifest.variants[0]
  );
}

function setStatus(text) {
  const el = document.getElementById("status-line");
  if (el) el.textContent = text;
}

async function applyCurrentNodeAndVariant(bustCache = false) {
  const m = state.manifest;
  const node = getActiveNode();
  const variant = getActiveVariant();
  if (!m || !node || !variant) return;

  const mode = VIEW_MODES[state.viewModeIndex];
  const colorExt = m.colorExt || "png";
  // Relative URL works on both GitHub Pages (https://user.github.io/repo/) AND local server.py!
  const baseNodeUrl = `./bundles/${m.bundleName}/nodes/${node.id}`;
  const shellRgbSubdir = mode.useCombined ? variant.combinedDir : variant.shellRgbDir;
  const hasFg = Boolean(node.hasForegroundLayer && variant.fgRgbaDir);

  setStatus(`Loading ${node.label} • ${variant.label}...`);

  const promises = [];
  for (const face of FACE_NAMES) {
    const shellUrl = `${baseNodeUrl}/${shellRgbSubdir}/${face}.${colorExt}`;
    const shellDepthUrl = `${baseNodeUrl}/shell_depth/${face}.png`;
    promises.push(
      Promise.all([
        loadTextureCached(shellUrl, false, bustCache),
        loadTextureCached(shellDepthUrl, true, false),
      ]).then(([cTex, dTex]) => {
        const u = shellMeshes[face].material.uniforms;
        u.uColorMap.value = cTex;
        u.uDepthMap.value = dTex;
        u.uNearMeters.value = m.nearMeters;
        u.uFarMeters.value = m.farMeters;
        u.uDepthStrength.value = mode.depthStrength;
      })
    );

    if (hasFg) {
      const fgUrl = `${baseNodeUrl}/${variant.fgRgbaDir}/${face}.${colorExt}`;
      const fgDepthUrl = `${baseNodeUrl}/fg_depth/${face}.png`;
      promises.push(
        Promise.all([
          loadTextureCached(fgUrl, false, bustCache),
          loadTextureCached(fgDepthUrl, true, false),
        ]).then(([cTex, dTex]) => {
          const u = fgMeshes[face].material.uniforms;
          u.uColorMap.value = cTex;
          u.uDepthMap.value = dTex;
          u.uNearMeters.value = m.nearMeters;
          u.uFarMeters.value = m.farMeters;
          u.uDepthStrength.value = mode.depthStrength;
          u.uEdgeGuardMeters.value = state.edgeGuardMeters;
          fgMeshes[face].visible = mode.showFg;
        })
      );
    } else {
      fgMeshes[face].visible = false;
    }
  }

  await Promise.all(promises);

  roomGroup.position.set(0, node.eyeHeight, 0);
  rebuildTeleportMarkers();
  syncUiControls();
  redrawVrHud();
  setStatus(`${mode.label} • ${variant.label}`);
}

function rebuildTeleportMarkers() {
  while (teleportMarkers.children.length) {
    teleportMarkers.remove(teleportMarkers.children[0]);
  }
  const m = state.manifest;
  const active = getActiveNode();
  if (!m || !active || m.nodes.length < 2) return;

  for (let i = 0; i < m.nodes.length; i++) {
    if (i === state.activeNodeIndex) continue;
    const other = m.nodes[i];
    const dx = other.positionThree[0] - active.positionThree[0];
    const dz = other.positionThree[2] - active.positionThree[2];
    const ring = new THREE.Mesh(
      new THREE.RingGeometry(0.18, 0.25, 32),
      new THREE.MeshBasicMaterial({
        color: 0x74b9ff,
        side: THREE.DoubleSide,
        transparent: true,
        opacity: 0.78,
      })
    );
    ring.rotation.x = -Math.PI / 2;
    ring.position.set(dx, 0.03, dz);
    ring.userData.nodeIndex = i;
    teleportMarkers.add(ring);
  }
}

function cycleViewMode() {
  state.viewModeIndex = (state.viewModeIndex + 1) % VIEW_MODES.length;
  applyCurrentNodeAndVariant(false);
}

function cycleVariant() {
  if (!state.manifest || state.manifest.variants.length < 2) return;
  const idx = state.manifest.variants.findIndex((v) => v.id === state.activeVariantId);
  const next = state.manifest.variants[(idx + 1) % state.manifest.variants.length];
  state.activeVariantId = next.id;
  applyCurrentNodeAndVariant(false);
}

function cycleNode() {
  if (!state.manifest || state.manifest.nodes.length < 2) return;
  state.activeNodeIndex = (state.activeNodeIndex + 1) % state.manifest.nodes.length;
  if (!renderer.xr.isPresenting) {
    camera.position.set(0, getActiveNode().eyeHeight, 0);
  }
  applyCurrentNodeAndVariant(false);
}

function recenterXr() {
  if (renderer.xr.isPresenting) {
    const xrCam = renderer.xr.getCamera();
    playerRig.position.x -= xrCam.position.x;
    playerRig.position.z -= xrCam.position.z;
  } else {
    const node = getActiveNode();
    camera.position.set(0, node ? node.eyeHeight : 1.6, 0);
    desktopState.yaw = 0;
    desktopState.pitch = 0;
    state.gyroBaseline = null;
  }
}

// --- Mobile Gyroscope Tilt-Parallax ---
function handleDeviceOrientation(ev) {
  if (!state.gyroEnabled || renderer.xr.isPresenting) return;
  if (ev.beta === null || ev.gamma === null) return;
  if (!state.gyroBaseline) {
    state.gyroBaseline = { beta: ev.beta, gamma: ev.gamma };
  }
  const dGamma = Math.max(-35, Math.min(35, ev.gamma - state.gyroBaseline.gamma));
  const dBeta = Math.max(-35, Math.min(35, ev.beta - state.gyroBaseline.beta));
  // Translate phone tilt into subtle physical head-lean parallax (+/- 0.45m) + gentle look
  state.gyroOffset.x = (dGamma / 35) * 0.45;
  state.gyroOffset.y = -(dBeta / 35) * 0.22;
  state.gyroOffset.yaw = -(dGamma * Math.PI) / 180 * 0.35;
  state.gyroOffset.pitch = (dBeta * Math.PI) / 180 * 0.25;
}

async function toggleGyro() {
  if (state.gyroEnabled) {
    state.gyroEnabled = false;
    window.removeEventListener("deviceorientation", handleDeviceOrientation);
    state.gyroOffset = { x: 0, y: 0, yaw: 0, pitch: 0 };
    syncUiControls();
    return;
  }
  try {
    if (
      typeof DeviceOrientationEvent !== "undefined" &&
      typeof DeviceOrientationEvent.requestPermission === "function"
    ) {
      const perm = await DeviceOrientationEvent.requestPermission();
      if (perm !== "granted") {
        setStatus("Gyro permission declined — use touch drag or Sway.");
        return;
      }
    }
    state.gyroEnabled = true;
    state.gyroBaseline = null;
    state.autoSway = false;
    window.addEventListener("deviceorientation", handleDeviceOrientation);
    setStatus("Gyro Tilt-Parallax active — tilt phone to peek around furniture!");
    syncUiControls();
  } catch (err) {
    setStatus("Gyro not supported on this device — use Auto Head-Sway.");
  }
}

// --- WebXR Quest 3 Controller Input ---
const controller0 = renderer.xr.getController(0);
const controller1 = renderer.xr.getController(1);
playerRig.add(controller0);
playerRig.add(controller1);

const rayGeom = new THREE.BufferGeometry().setFromPoints([
  new THREE.Vector3(0, 0, 0),
  new THREE.Vector3(0, 0, -2.5),
]);
const rayMat = new THREE.LineBasicMaterial({ color: 0x74b9ff, transparent: true, opacity: 0.45 });
controller0.add(new THREE.Line(rayGeom, rayMat));
controller1.add(new THREE.Line(rayGeom, rayMat));

controller0.addEventListener("selectstart", () => cycleViewMode());
controller1.addEventListener("selectstart", () => cycleVariant());
controller0.addEventListener("squeezestart", () => cycleNode());
controller1.addEventListener("squeezestart", () => {
  vrHudMesh.visible = !vrHudMesh.visible;
});

renderer.xr.addEventListener("sessionstart", () => {
  document.getElementById("desktop-hud").style.display = "none";
  document.getElementById("mobile-dock").style.display = "none";
  document.getElementById("bottom-bar").style.display = "none";
  vrHudMesh.visible = true;
  redrawVrHud();
});
renderer.xr.addEventListener("sessionend", () => {
  document.getElementById("desktop-hud").style.display = "";
  document.getElementById("mobile-dock").style.display = "";
  document.getElementById("bottom-bar").style.display = "";
  vrHudMesh.visible = false;
  const node = getActiveNode();
  camera.position.set(0, node ? node.eyeHeight : 1.6, 0);
});

const prevBtnState = new Map();
function pollXrGamepads() {
  const session = renderer.xr.getSession();
  if (!session) return;
  for (const src of session.inputSources) {
    if (!src.gamepad) continue;
    const hand = src.handedness || "none";
    src.gamepad.buttons.forEach((btn, idx) => {
      const key = `${hand}_${idx}`;
      const was = prevBtnState.get(key) || false;
      if (btn.pressed && !was) {
        if (hand === "right" && idx === 4) cycleViewMode();
        if (hand === "right" && idx === 5) cycleNode();
        if (hand === "left" && idx === 4) cycleVariant();
        if (hand === "left" && idx === 5) vrHudMesh.visible = !vrHudMesh.visible;
        if (idx === 3) recenterXr();
      }
      prevBtnState.set(key, btn.pressed);
    });
  }
}

// --- Desktop + Mobile Touch Pointer Controls ---
const desktopState = {
  activePointers: new Map(),
  lastX: 0,
  lastY: 0,
  yaw: 0,
  pitch: 0,
  keys: new Set(),
};

renderer.domElement.addEventListener("pointerdown", (e) => {
  renderer.domElement.setPointerCapture(e.pointerId);
  desktopState.activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
  desktopState.lastX = e.clientX;
  desktopState.lastY = e.clientY;
});

renderer.domElement.addEventListener("pointerup", (e) => {
  desktopState.activePointers.delete(e.pointerId);
});

renderer.domElement.addEventListener("pointercancel", (e) => {
  desktopState.activePointers.delete(e.pointerId);
});

renderer.domElement.addEventListener("pointermove", (e) => {
  if (renderer.xr.isPresenting || !desktopState.activePointers.has(e.pointerId)) return;
  const prev = desktopState.activePointers.get(e.pointerId);
  const dx = e.clientX - prev.x;
  const dy = e.clientY - prev.y;
  desktopState.activePointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

  if (desktopState.activePointers.size === 1) {
    // 1-finger touch / mouse drag: look around 360
    const sens = e.pointerType === "touch" ? 0.0055 : 0.0045;
    desktopState.yaw -= dx * sens;
    desktopState.pitch = Math.max(-1.42, Math.min(1.42, desktopState.pitch - dy * sens));
  } else if (desktopState.activePointers.size === 2) {
    // 2-finger touch drag: physically strafe/lean head in space!
    state.autoSway = false;
    const right = new THREE.Vector3(Math.cos(desktopState.yaw), 0, -Math.sin(desktopState.yaw));
    camera.position.addScaledVector(right, -dx * 0.003);
    camera.position.y = Math.max(1.0, Math.min(2.1, camera.position.y + dy * 0.002));
    camera.position.x = Math.max(-0.85, Math.min(0.85, camera.position.x));
    camera.position.z = Math.max(-0.85, Math.min(0.85, camera.position.z));
    syncUiControls();
  }
});

window.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
  desktopState.keys.add(e.code);
  if (e.code === "Digit1") { state.viewModeIndex = 0; applyCurrentNodeAndVariant(false); }
  if (e.code === "Digit2") { state.viewModeIndex = 1; applyCurrentNodeAndVariant(false); }
  if (e.code === "Digit3") { state.viewModeIndex = 2; applyCurrentNodeAndVariant(false); }
  if (e.code === "KeyV") cycleVariant();
  if (e.code === "KeyN") cycleNode();
  if (e.code === "KeyR") recenterXr();
});
window.addEventListener("keyup", (e) => desktopState.keys.delete(e.code));

// --- UI Sync (Desktop HUD + Mobile Compact Dock) ---
function syncUiControls() {
  const modeSel = document.getElementById("mode-select");
  const varSel = document.getElementById("variant-select");
  const nodeSel = document.getElementById("node-select");

  if (modeSel) {
    modeSel.innerHTML = VIEW_MODES.map(
      (m, i) => `<option value="${i}" ${i === state.viewModeIndex ? "selected" : ""}>${m.label}</option>`
    ).join("");
  }
  if (varSel && state.manifest) {
    varSel.innerHTML = state.manifest.variants
      .map((v) => `<option value="${v.id}" ${v.id === state.activeVariantId ? "selected" : ""}>${v.label}</option>`)
      .join("");
  }
  if (nodeSel && state.manifest) {
    nodeSel.innerHTML = state.manifest.nodes
      .map((n, i) => `<option value="${i}" ${i === state.activeNodeIndex ? "selected" : ""}>${n.label}</option>`)
      .join("");
  }

  const swayBtn = document.getElementById("sway-btn");
  if (swayBtn) {
    swayBtn.classList.toggle("active", state.autoSway);
    swayBtn.textContent = state.autoSway ? "Stop Head-Sway" : "Auto Head-Sway";
  }

  // Mobile bottom quick-dock buttons
  const mMode = document.getElementById("m-mode-btn");
  if (mMode) mMode.textContent = `A/B: ${VIEW_MODES[state.viewModeIndex].short}`;
  const mVar = document.getElementById("m-var-btn");
  const v = getActiveVariant();
  if (mVar && v) mVar.textContent = v.id.includes("dusk") ? "Dusk" : "Day";
  const mNode = document.getElementById("m-node-btn");
  if (mNode) mNode.textContent = `Node ${state.activeNodeIndex + 1}`;
  const mSway = document.getElementById("m-sway-btn");
  if (mSway) mSway.classList.toggle("active", state.autoSway);
  const mGyro = document.getElementById("m-gyro-btn");
  if (mGyro) mGyro.classList.toggle("active", state.gyroEnabled);
}

function bindUi() {
  document.getElementById("mode-select").addEventListener("change", (e) => {
    state.viewModeIndex = parseInt(e.target.value, 10);
    applyCurrentNodeAndVariant(false);
  });
  document.getElementById("variant-select").addEventListener("change", (e) => {
    state.activeVariantId = e.target.value;
    applyCurrentNodeAndVariant(false);
  });
  document.getElementById("node-select").addEventListener("change", (e) => {
    state.activeNodeIndex = parseInt(e.target.value, 10);
    applyCurrentNodeAndVariant(false);
  });
  document.getElementById("edge-slider").addEventListener("input", (e) => {
    state.edgeGuardMeters = parseFloat(e.target.value);
    document.getElementById("edge-val").textContent = `${state.edgeGuardMeters.toFixed(2)}m`;
    for (const face of FACE_NAMES) {
      fgMeshes[face].material.uniforms.uEdgeGuardMeters.value = state.edgeGuardMeters;
    }
  });
  document.getElementById("sway-btn").addEventListener("click", () => {
    state.autoSway = !state.autoSway;
    if (state.autoSway && state.gyroEnabled) toggleGyro();
    syncUiControls();
  });
  document.getElementById("recenter-btn").addEventListener("click", recenterXr);

  // Mobile dock buttons
  document.getElementById("m-mode-btn").addEventListener("click", cycleViewMode);
  document.getElementById("m-var-btn").addEventListener("click", cycleVariant);
  document.getElementById("m-node-btn").addEventListener("click", cycleNode);
  document.getElementById("m-sway-btn").addEventListener("click", () => {
    state.autoSway = !state.autoSway;
    if (state.autoSway && state.gyroEnabled) toggleGyro();
    syncUiControls();
  });
  document.getElementById("m-gyro-btn").addEventListener("click", toggleGyro);
}

// --- Optional Local Server Detection (Auto-disables cleanly on GitHub Pages static hosting!) ---
async function connectLiveEventsIfLocalServer() {
  const companionLink = document.getElementById("companion-link");
  // Skip backend probe on static hosting domains (zero 404 console noise!)
  if (window.location.hostname.endsWith(".github.io")) {
    state.hasLocalBackend = false;
    if (companionLink) companionLink.style.display = "none";
    return;
  }
  try {
    const res = await fetch("./api/status", { cache: "no-store" });
    if (!res.ok) throw new Error("static");
    const ct = res.headers.get("content-type") || "";
    if (!ct.includes("application/json")) throw new Error("static");
    state.hasLocalBackend = true;
    if (companionLink) companionLink.style.display = "inline-block";

    const es = new EventSource("./api/events");
    es.addEventListener("update", async (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        if (payload.bundle && payload.bundle !== state.bundleName) return;
        await loadManifest(true, payload.activeVariant || null);
        if (typeof payload.viewModeIndex === "number") state.viewModeIndex = payload.viewModeIndex;
        if (typeof payload.nodeIndex === "number") state.activeNodeIndex = payload.nodeIndex;
        await applyCurrentNodeAndVariant(true);
      } catch (err) {
        console.error("Live update error:", err);
      }
    });
  } catch {
    // Running as a static site (e.g. GitHub Pages) — no backend SSE needed
    state.hasLocalBackend = false;
    if (companionLink) companionLink.style.display = "none";
  }
}

async function loadManifest(bust = false, preferredVariant = null) {
  const url = `./bundles/${state.bundleName}/manifest.json${bust ? `?t=${Date.now()}` : ""}`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Failed to load ${url}: ${res.status}`);
  state.manifest = await res.json();
  state.activeVariantId =
    preferredVariant || state.activeVariantId || state.manifest.activeVariant || state.manifest.variants[0].id;
  syncUiControls();
}

// --- Render Loop ---
let lastTime = performance.now();
let frames = 0;
let fpsClock = lastTime;

renderer.setAnimationLoop(() => {
  const now = performance.now();
  const dt = Math.min(0.05, (now - lastTime) / 1000);
  lastTime = now;

  frames++;
  if (now - fpsClock >= 500) {
    state.fps = Math.round((frames * 1000) / (now - fpsClock));
    frames = 0;
    fpsClock = now;
    const fpsEl = document.getElementById("fps-pill");
    if (fpsEl) fpsEl.textContent = `${state.fps} FPS`;
    if (renderer.xr.isPresenting && vrHudMesh.visible) redrawVrHud();
  }

  if (renderer.xr.isPresenting) {
    pollXrGamepads();
  } else {
    camera.rotation.order = "YXZ";
    camera.rotation.y = desktopState.yaw + (state.gyroEnabled ? state.gyroOffset.yaw : 0);
    camera.rotation.x = Math.max(-1.42, Math.min(1.42, desktopState.pitch + (state.gyroEnabled ? state.gyroOffset.pitch : 0)));

    const node = getActiveNode();
    const baseEye = node ? node.eyeHeight : 1.6;

    if (state.autoSway) {
      state.swayTime += dt * 1.05;
      camera.position.x = Math.sin(state.swayTime) * 0.52;
      camera.position.y = baseEye + Math.sin(state.swayTime * 2.0) * 0.06;
      camera.position.z = Math.cos(state.swayTime) * 0.22;
    } else if (state.gyroEnabled) {
      camera.position.x += (state.gyroOffset.x - camera.position.x) * Math.min(1, dt * 8);
      camera.position.y += ((baseEye + state.gyroOffset.y) - camera.position.y) * Math.min(1, dt * 8);
      camera.position.z += (0 - camera.position.z) * Math.min(1, dt * 8);
    } else {
      const speed = 1.2 * dt;
      const fwd = new THREE.Vector3(-Math.sin(desktopState.yaw), 0, -Math.cos(desktopState.yaw));
      const right = new THREE.Vector3(Math.cos(desktopState.yaw), 0, -Math.sin(desktopState.yaw));
      if (desktopState.keys.has("KeyW") || desktopState.keys.has("ArrowUp")) camera.position.addScaledVector(fwd, speed);
      if (desktopState.keys.has("KeyS") || desktopState.keys.has("ArrowDown")) camera.position.addScaledVector(fwd, -speed);
      if (desktopState.keys.has("KeyD") || desktopState.keys.has("ArrowRight")) camera.position.addScaledVector(right, speed);
      if (desktopState.keys.has("KeyA") || desktopState.keys.has("ArrowLeft")) camera.position.addScaledVector(right, -speed);
      if (desktopState.keys.has("KeyE")) camera.position.y += speed * 0.7;
      if (desktopState.keys.has("KeyQ")) camera.position.y -= speed * 0.7;
      camera.position.x = Math.max(-0.9, Math.min(0.9, camera.position.x));
      camera.position.z = Math.max(-0.9, Math.min(0.9, camera.position.z));
      camera.position.y = Math.max(0.9, Math.min(2.2, camera.position.y));
    }
  }

  renderer.render(scene, camera);
});

window.addEventListener("resize", () => {
  camera.aspect = window.innerWidth / window.innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(window.innerWidth, window.innerHeight);
});

// Boot
bindUi();
loadManifest(false)
  .then(() => applyCurrentNodeAndVariant(false))
  .then(() => connectLiveEventsIfLocalServer())
  .catch((err) => {
    console.error(err);
    setStatus(`Error: ${err.message}`);
  });
