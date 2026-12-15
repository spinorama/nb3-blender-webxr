# Blender + Nano Banana 3 → Meta Quest 3 WebXR (Track A Phase 1 Spike)

**Live Demo (VR Quest 3 / Desktop / Mobile):** https://spinorama.github.io/nb3-blender-webxr/

A complete end-to-end Phase 1 validation kit for **photorealistic architectural interiors with true stereoscopic depth, motion parallax, and live client-driven design swaps** inside the standalone **Meta Quest 3 Browser**, desktop browsers, and mobile browsers (HTML + WebXR, zero app store install, zero Unreal light baking).

## How It Works (Track A Hybrid Architecture)
1. **Blender (`blender/export_cubemap_node.py`)** exports any interior `.blend` file into a 6-face 90° cubemap spatial bundle:
   - **Layer 0 (`00_Shell`)**: Unoccluded walls, floors, ceiling, window mullions, and exterior courtyard + **16-bit RG-packed exact planar metric depth** (`0.38 mm` precision across `25 m`).
   - **Layer 1 (`01_Foreground`)**: Transparent RGBA cutouts of high-parallax pieces (kitchen island, barstools, hanging pendants, seating, plants) + exact foreground metric depth.
   - **Combined Baseline**: Matched full render used both for the in-VR **Flat 360° "Before" toggle** and as conditioning input for Nano Banana 3.
2. **Nano Banana 3 (`pipeline/nb3_pipeline.py`)** paints photorealistic architectural photography, finishes, exact HEX paint colors, and Morning/Daylight/Dusk/Night lighting locked to Blender's exact geometry — plus supports single-layer AI **Layer Decomposition** and **Steerable Through-Glass Metric Depth** calibrated to Blender's ground-truth meters.
3. **Standalone Quest 3 WebXR Viewer (`web/index.html` + `web/viewer.js` + `web/shaders.js`)** unprojects Layer 0 + Layer 1 into exact real-world meters (`local-floor` locked at `1.60 m` standing eye height) with silhouette-skirt dilation and depth-edge guarding so leaning left/right reveals clean background behind foreground furniture with **zero rubber-sheet tearing**.
4. **Designer Companion Panel (`web/companion.html`)** lets you drive your client's live Quest 3 session from your PC/tablet and push live Nano Banana 3 finish/lighting swaps directly into the headset via Server-Sent Events (SSE).

---

## Quick Start (Test on Quest 3 in 2 Minutes)

### 1. Start the Local HTTPS WebXR Server
Meta Quest Browser requires HTTPS over LAN Wi-Fi to enable WebXR. `server.py` automatically generates a self-signed certificate for `localhost` and your PC's LAN IP:

```powershell
cd C:\Users\paque\.gemini\antigravity\scratch\nb3-blender-webxr
.venv\Scripts\python.exe server.py
```

*(If Quest 3 on the same Wi-Fi cannot connect to port `8443`, allow inbound TCP `8443` once in Windows Firewall from an elevated PowerShell:)*
```powershell
New-NetFirewallRule -DisplayName "NB3 WebXR Server 8443" -Direction Inbound -Protocol TCP -LocalPort 8443 -Action Allow
```

### 2. Test on Desktop & Meta Quest 3
- **Desktop Preview:** Open `https://localhost:8443/` (click *Advanced → Proceed*). Drag to look, press **`WASD`** or click **Auto Head-Sway**, and press **`1` / `2` / `3`** to A/B compare **Multi-Layer Parallax** vs **Flat 360°**.
- **Meta Quest 3:** Open the printed `https://<your-lan-ip>:8443/` URL in **Meta Quest Browser**, accept the local dev cert, and tap **START XR**.
  - **Right Trigger / A Button:** Cycle A/B View Mode (**Track A Multi-Layer Parallax** ↔ **Layer 0 Inpainted Shell** ↔ **Flat 360° Before**).
  - **Left Trigger / X Button:** Cycle Design Variants (**Blender Base** ↔ **Golden Dusk** ↔ **Nano Banana 3 Edits**).
  - **B Button / Right Grip:** Teleport between Room Viewpoint Nodes (`XR_Node_01` ↔ `XR_Node_02`).
  - **Thumbstick Click:** Recenter position.

### 3. Enable Live Nano Banana 3 Photoreal Styling & Client Edits
Set your Gemini API key before running `server.py` or `nb3_pipeline.py`:

```powershell
$env:GEMINI_API_KEY = "your-gemini-api-key"
.venv\Scripts\python.exe server.py
```

Then open **`https://localhost:8443/companion.html`** on your PC while wearing (or handing a client) the Quest 3, type any finish/lighting change (with HEX color codes!), and click **Run Nano Banana 3 & Push to Quest**.

Or run from CLI:
```powershell
.venv\Scripts\python.exe pipeline\nb3_pipeline.py stylize `
  --bundle demo_kitchen `
  --variant editorial_day `
  --prompt "Architectural Digest daylight photography, warm limewash plaster, smoked oak cabinets, honed Calacatta marble island, sunlit courtyard"
```

### 4. Export Your Own Blender Interior
In any `.blend` interior project:
1. Put walls, floors, ceilings, windows, and exterior context in a collection named **`00_Shell`**.
2. Put high-parallax furniture, islands, barstools, and hanging lights in a collection named **`01_Foreground`**.
3. Place one or more Empty objects named **`XR_Node_01`**, **`XR_Node_02`**, etc. at standing eye height (`Z = 1.60 m`).
4. Open `blender/export_cubemap_node.py` in Blender's Scripting workspace (or run headless via `blender --background your_room.blend --python blender/export_cubemap_node.py`) and change `bundle_name` as desired!
