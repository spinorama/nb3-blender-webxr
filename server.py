"""
Local HTTPS WebXR Server + Live Quest 3 Hot-Swap Hub
----------------------------------------------------
Why HTTPS?
  Meta Quest 3 Browser strictly requires HTTPS (Secure Context) to enable WebXR
  over a LAN Wi-Fi IP address (https://<your-pc-ip>:8443).

Run:
  .venv\\Scripts\\python.exe server.py
"""

import datetime
import ipaddress
import json
import mimetypes
import os
import queue
import socket
import ssl
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(REPO_ROOT, "web")
BUNDLES_DIR = os.path.join(REPO_ROOT, "bundles")
CERTS_DIR = os.path.join(REPO_ROOT, "certs")

sys.path.insert(0, REPO_ROOT)
from pipeline.nb3_pipeline import slugify, stylize_bundle_with_nb3  # noqa: E402

# Explicitly fix Windows MIME registry edge cases for ES modules
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("application/javascript", ".mjs")
mimetypes.add_type("application/json", ".json")
mimetypes.add_type("image/png", ".png")

# SSE subscriber queues for pushing live updates to connected Quest 3 browsers
sse_clients = set()
sse_lock = threading.Lock()


def detect_lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def ensure_self_signed_cert(lan_ip):
    os.makedirs(CERTS_DIR, exist_ok=True)
    cert_path = os.path.join(CERTS_DIR, "server.crt")
    key_path = os.path.join(CERTS_DIR, "server.key")
    ip_marker = os.path.join(CERTS_DIR, "lan_ip.txt")

    if (
        os.path.exists(cert_path)
        and os.path.exists(key_path)
        and os.path.exists(ip_marker)
        and open(ip_marker, "r", encoding="utf-8").read().strip() == lan_ip
    ):
        return cert_path, key_path

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, f"nb3-webxr-{lan_ip}"),
    ])

    sans = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
    ]
    if lan_ip != "127.0.0.1":
        sans.append(x509.IPAddress(ipaddress.IPv4Address(lan_ip)))

    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .sign(key, hashes.SHA256())
    )

    with open(key_path, "wb") as f:
        f.write(
            key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.TraditionalOpenSSL,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
    with open(cert_path, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(ip_marker, "w", encoding="utf-8") as f:
        f.write(lan_ip)

    print(f"[TLS] Generated self-signed cert for localhost + {lan_ip}")
    return cert_path, key_path


def broadcast_sse(event_name, payload_dict):
    data = f"event: {event_name}\ndata: {json.dumps(payload_dict)}\n\n".encode("utf-8")
    with sse_lock:
        dead = []
        for q in sse_clients:
            try:
                q.put_nowait(data)
            except Exception:
                dead.append(q)
        for q in dead:
            sse_clients.discard(q)


class TrackARequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Keep console clean while showing API & page traffic
        path = getattr(self, "path", "")
        if path.startswith("/api/") or path in ("/", "/index.html", "/companion.html"):
            super().log_message(fmt, *args)

    def send_json(self, code, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def translate_path(self, path):
        parsed = urlparse(path).path
        if parsed.startswith("/bundles/"):
            rel = parsed[len("/bundles/"):].lstrip("/")
            return os.path.normpath(os.path.join(BUNDLES_DIR, rel))
        rel = parsed.lstrip("/") or "index.html"
        return os.path.normpath(os.path.join(WEB_DIR, rel))

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        if self.path.endswith("manifest.json") or ".json" in self.path:
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        parsed = urlparse(self.path).path
        if parsed == "/api/status":
            lan_ip = self.server.lan_ip
            port = self.server.server_port
            self.send_json(200, {
                "hasGeminiApiKey": bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")),
                "lanUrl": f"https://{lan_ip}:{port}/",
                "companionUrl": f"https://localhost:{port}/companion.html",
            })
            return

        if parsed == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = queue.Queue(maxsize=32)
            with sse_lock:
                sse_clients.add(q)
            try:
                self.wfile.write(b": connected\n\n")
                self.wfile.flush()
                while True:
                    try:
                        chunk = q.get(timeout=15.0)
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except queue.Empty:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with sse_lock:
                    sse_clients.discard(q)
            return

        super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            self.send_json(400, {"error": "Invalid JSON body"})
            return

        if parsed == "/api/push":
            broadcast_sse("update", body)
            self.send_json(200, {"ok": True})
            return

        if parsed == "/api/nb3-edit":
            bundle = body.get("bundle", "demo_kitchen")
            source_variant = body.get("sourceVariant", "blender_base")
            prompt = (body.get("prompt") or "").strip()
            size_tier = body.get("size", "1K")
            if not prompt:
                self.send_json(400, {"error": "Prompt is required"})
                return

            bundle_dir = os.path.join(BUNDLES_DIR, bundle)
            variant_id = slugify(f"nb3_{prompt[:26]}")
            try:
                stylize_bundle_with_nb3(
                    bundle_dir=bundle_dir,
                    variant_id=variant_id,
                    label=f"NB3: {prompt[:34]}",
                    style_prompt=prompt,
                    source_variant=source_variant,
                    node_ids=body.get("nodeIds") or None,
                    size_tier=size_tier,
                )
                broadcast_sse("update", {"bundle": bundle, "activeVariant": variant_id})
                self.send_json(200, {"ok": True, "variantId": variant_id})
            except Exception as exc:
                self.send_json(500, {"error": str(exc)})
            return

        self.send_json(404, {"error": "Unknown API route"})


def main():
    port = int(os.environ.get("PORT", "8443"))
    lan_ip = detect_lan_ip()
    cert_path, key_path = ensure_self_signed_cert(lan_ip)

    httpd = ThreadingHTTPServer(("0.0.0.0", port), TrackARequestHandler)
    httpd.lan_ip = lan_ip

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

    print("=" * 72)
    print("  Track A • Blender + Nano Banana 3 WebXR Server (Meta Quest 3 Ready)")
    print("=" * 72)
    print(f"  Desktop Preview : https://localhost:{port}/")
    print(f"  Designer Panel  : https://localhost:{port}/companion.html")
    print(f"  Quest 3 Wi-Fi   : https://{lan_ip}:{port}/")
    print("-" * 72)
    print("  NOTE: First time opening HTTPS, click 'Advanced -> Proceed' to accept")
    print("        the local self-signed dev certificate.")
    print("  Press Ctrl+C to stop.")
    print("=" * 72)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
