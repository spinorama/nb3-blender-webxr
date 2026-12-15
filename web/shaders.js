/**
 * Track A Multi-Layer Cubemap Depth-Displacement Shaders (WebGL2 / Quest 3 WebXR)
 * -------------------------------------------------------------------------------
 * - Decodes lossless 16-bit RG-packed planar Z-depth (0.38 mm precision across 25 m)
 * - Unprojects 90-degree square cubemap faces into exact real-world Three.js meters
 * - Foreground silhouette dilation prevents stretched spiderweb triangles while high-res
 *   RGBA alpha cutouts clip cleanly against the solid Layer 0 inpainted background shell
 * - Supports live A/B switching between Multi-Layer Parallax, Single-Layer Depth, and Flat 360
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
  uniform float uTexelStep;        // Sampling step for foreground dilation & stretch guard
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

    // Measure local depth discontinuity across grid step to detect inter-object jumps
    float s = uTexelStep;
    vec2 dvL = sampleDepthAndValid(uv + vec2(-s, 0.0));
    vec2 dvR = sampleDepthAndValid(uv + vec2( s, 0.0));
    vec2 dvD = sampleDepthAndValid(uv + vec2(0.0, -s));
    vec2 dvU = sampleDepthAndValid(uv + vec2(0.0,  s));

    if (uIsForeground > 0.5) {
      // Foreground silhouette skirt dilation: if this vertex lands just outside an RGBA cutout,
      // borrow the nearest valid neighbor's depth so boundary triangles stay crisp and flat
      // instead of snapping back to uFarMeters! High-res RGBA alpha cleanly clips the edge.
      if (valid < 0.5) {
        float bestZ = uFarMeters;
        float found = 0.0;
        vec2 offsets[8];
        offsets[0] = vec2(-s, 0.0);
        offsets[1] = vec2( s, 0.0);
        offsets[2] = vec2(0.0, -s);
        offsets[3] = vec2(0.0,  s);
        offsets[4] = vec2(-s, -s);
        offsets[5] = vec2( s, -s);
        offsets[6] = vec2(-s,  s);
        offsets[7] = vec2( s,  s);
        for (int i = 0; i < 8; i++) {
          vec2 ndv = sampleDepthAndValid(uv + offsets[i]);
          if (ndv.y > 0.5 && ndv.x < bestZ) {
            bestZ = ndv.x;
            found = 1.0;
          }
        }
        if (found > 0.5) {
          z = bestZ;
          valid = 1.0;
        }
      }

      // Compute max jump among valid neighbors to clip stretched webs between separate objects
      float minN = z;
      float maxN = z;
      if (dvL.y > 0.5) { minN = min(minN, dvL.x); maxN = max(maxN, dvL.x); }
      if (dvR.y > 0.5) { minN = min(minN, dvR.x); maxN = max(maxN, dvR.x); }
      if (dvD.y > 0.5) { minN = min(minN, dvD.x); maxN = max(maxN, dvD.x); }
      if (dvU.y > 0.5) { minN = min(minN, dvU.x); maxN = max(maxN, dvU.x); }
      vStretch = maxN - minN;
      z = max(uNearMeters, z - uDepthBias);
    } else {
      // Layer 0 architectural shell stays watertight (no background cracks)
      float minN = min(min(dvL.x, dvR.x), min(dvD.x, dvU.x));
      float maxN = max(max(dvL.x, dvR.x), max(dvD.x, dvU.x));
      vStretch = maxN - minN;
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
      // Discard transparent pixels cleanly so Layer 0 background shines through
      if (color.a < 0.08 || vValid < 0.25) {
        discard;
      }
      // Guard against stretched triangles jumping between distinct foreground objects
      // (e.g., front barstool at 1.8m bridging to island countertop at 2.6m)
      if (uDepthStrength > 0.1) {
        float slope = fwidth(vLinearZ);
        if (vStretch > uEdgeGuardMeters || slope > uEdgeGuardMeters * 0.65) {
          discard;
        }
      }
      gl_FragColor = vec4(color.rgb, color.a * uOpacity);
    } else {
      gl_FragColor = vec4(color.rgb, uOpacity);
    }

    #include <tonemapping_fragment>
    #include <colorspace_fragment>
  }
`;
