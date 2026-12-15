/**
 * Track A Multi-Layer Cubemap Depth-Displacement Shaders (WebGL2 / Quest 3 WebXR)
 * -------------------------------------------------------------------------------
 * - Decodes lossless 16-bit RG-packed planar Z-depth (0.38 mm precision across 25 m)
 * - Unprojects 90-degree square cubemap faces into exact real-world Three.js meters
 * - Foreground 3x3 nearest-valid depth filtering eliminates antialiased holdout Z-spikes
 *   and creates a watertight skirt cleanly clipped by high-res RGBA WebP/PNG alpha
 * - Supports live A/B switching between Multi-Layer Parallax, Layer 0 Shell, and Flat 360
 */

export const CUBEMAP_FACE_BASES = {
  nz: { right: [1, 0, 0],  up: [0, 1, 0],  forward: [0, 0, -1] }, // Front  (Blender +Y)
  px: { right: [0, 0, 1],  up: [0, 1, 0],  forward: [1, 0, 0]  }, // Right  (Blender +X)
  pz: { right: [-1, 0, 0], up: [0, 1, 0],  forward: [0, 0, 1]  }, // Back   (Blender -Y)
  nx: { right: [0, 0, -1], up: [0, 1, 0],  forward: [-1, 0, 0] }, // Left   (Blender -X)
  py: { right: [1, 0, 0],  up: [0, 0, 1],  forward: [0, 1, 0]  }, // Ceiling(Blender +Z)
  ny: { right: [1, 0, 0],  up: [0, 0, -1], forward: [0, -1, 0] }, // Floor  (Blender -Z)
};

export const depthShellVertexShader = /* glsl */ `
  uniform sampler2D uDepthMap;
  uniform vec3 uRight;
  uniform vec3 uUp;
  uniform vec3 uForward;
  uniform float uNearMeters;
  uniform float uFarMeters;
  uniform float uDepthStrength;    // 1.0 = True Metric Parallax, 0.0 = Flat 360 Sphere
  uniform float uFlatRadius;       // Sphere radius when uDepthStrength == 0.0
  uniform float uIsForeground;     // 0.0 = Layer 0 Shell, 1.0 = Layer 1 Foreground RGBA
  uniform float uTexelStep;        // Grid step for foreground nearest-valid filtering
  uniform float uDepthBias;        // Tiny depth offset so foreground cleanly sorts ahead of shell

  varying vec2 vUv;
  varying float vLinearZ;
  varying float vValid;
  varying float vStretch;
  varying vec3 vWorldPos;

  vec2 sampleDepthAndValid(vec2 uv) {
    vec4 texel = texture2D(uDepthMap, clamp(uv, vec2(0.0005), vec2(0.9995)));
    float raw16 = floor(texel.r * 255.0 + 0.5) * 256.0 + floor(texel.g * 255.0 + 0.5);
    float meters = mix(uNearMeters, uFarMeters, raw16 / 65535.0);
    float valid = step(0.5, texel.b);
    return vec2(meters, valid);
  }

  void main() {
    vUv = uv;

    // Normalized [-1, 1] image plane coordinates (90 deg FOV => tan(45 deg) = 1.0)
    float nx = uv.x * 2.0 - 1.0;
    float ny = uv.y * 2.0 - 1.0;

    vec2 centerDV = sampleDepthAndValid(uv);
    float z = centerDV.x;
    float valid = centerDV.y;
    vStretch = 0.0;

    if (uIsForeground > 0.5) {
      // Sample a 3x3 grid-cell footprint + tighter inner ring around this vertex and pick
      // the NEAREST valid foreground depth. This simultaneously:
      //   1. Rejects any antialiased silhouette pixel that picked up holdout background Z
      //   2. Builds a smooth, watertight skirt around thin geometry (pendant rods, chair legs)
      //      so high-res RGBA alpha clips cleanly without punching notches in curved edges!
      float s = uTexelStep;
      float sHalf = s * 0.5;
      float bestZ = uFarMeters;
      float farValidZ = 0.0;
      float found = 0.0;

      if (centerDV.y > 0.5) {
        bestZ = min(bestZ, centerDV.x);
        farValidZ = max(farValidZ, centerDV.x);
        found = 1.0;
      }

      vec2 ring[12];
      ring[0]  = vec2(-sHalf, 0.0);
      ring[1]  = vec2( sHalf, 0.0);
      ring[2]  = vec2(0.0, -sHalf);
      ring[3]  = vec2(0.0,  sHalf);
      ring[4]  = vec2(-s, 0.0);
      ring[5]  = vec2( s, 0.0);
      ring[6]  = vec2(0.0, -s);
      ring[7]  = vec2(0.0,  s);
      ring[8]  = vec2(-s, -s);
      ring[9]  = vec2( s, -s);
      ring[10] = vec2(-s,  s);
      ring[11] = vec2( s,  s);

      for (int i = 0; i < 12; i++) {
        vec2 ndv = sampleDepthAndValid(uv + ring[i]);
        if (ndv.y > 0.5) {
          bestZ = min(bestZ, ndv.x);
          farValidZ = max(farValidZ, ndv.x);
          found = 1.0;
        }
      }

      if (found > 0.5) {
        z = max(uNearMeters, bestZ - uDepthBias);
        valid = 1.0;
        // Measure depth spread strictly inside the tighter half-step kernel for clean object separation
        float innerMin = uFarMeters;
        float innerMax = 0.0;
        for (int i = 0; i < 4; i++) {
          vec2 idv = sampleDepthAndValid(uv + ring[i]);
          if (idv.y > 0.5 && idv.x < bestZ + 1.8) {
            innerMin = min(innerMin, idv.x);
            innerMax = max(innerMax, idv.x);
          }
        }
        vStretch = (innerMax > innerMin) ? (innerMax - innerMin) : 0.0;
      } else {
        z = uFarMeters;
        valid = 0.0;
      }
    }

    // True metric planar Z-unprojection vs Flat 360 sphere unprojection
    vec3 rayDir = normalize(uRight * nx + uUp * ny + uForward);
    vec3 metricPos = (uRight * (nx * z)) + (uUp * (ny * z)) + (uForward * z);
    vec3 flatPos = rayDir * uFlatRadius;

    vec3 localPos = mix(flatPos, metricPos, uDepthStrength);

    vLinearZ = z;
    vValid = valid;

    vec4 worldPos = modelMatrix * vec4(localPos, 1.0);
    vWorldPos = worldPos.xyz;
    gl_Position = projectionMatrix * viewMatrix * worldPos;
  }
`;

export const depthShellFragmentShader = /* glsl */ `
  uniform sampler2D uColorMap;
  uniform float uIsForeground;
  uniform float uEdgeGuardMeters;
  uniform float uOpacity;
  uniform float uDepthStrength;

  varying vec2 vUv;
  varying float vLinearZ;
  varying float vValid;
  varying float vStretch;
  varying vec3 vWorldPos;

  void main() {
    vec4 color = texture2D(uColorMap, vUv);

    if (uIsForeground > 0.5) {
      // Crisp high-res RGBA cutout so Layer 0 inpainted background shows cleanly behind
      if (color.a < 0.12 || vValid < 0.25) {
        discard;
      }
      // Only clip large inter-object depth jumps (e.g. near stool jumping to distant object)
      if (uDepthStrength > 0.1 && vStretch > uEdgeGuardMeters) {
        discard;
      }
      gl_FragColor = vec4(color.rgb, color.a * uOpacity);
    } else {
      gl_FragColor = vec4(color.rgb, uOpacity);
    }

    #include <tonemapping_fragment>
    #include <colorspace_fragment>
  }
`;
