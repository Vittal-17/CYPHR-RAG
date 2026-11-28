"""Full M-02V cross-site HTTPS E2E matrix across sandboxed Chromium and Firefox."""

import hashlib
import hmac
import http.server
import json
import os
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from pymongo import MongoClient

REPO_ROOT = Path(__file__).resolve().parents[3]
CROSS_SITE_SERVER = Path(__file__).resolve().parent / "cross_site_stub_server.py"
VITE_BIN = REPO_ROOT / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"

FRONTEND_HOST = "app.cyphr-site-a.test"
BACKEND_HOST = "api.cyphr-site-b.test"
IDP_HOST = "idp.cyphr-idp.test"

_MINIMAL_INHERITED_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "TEMP", "TMP")


def _build_minimal_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Construct a minimal allowlisted environment for child processes."""
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
    for key in _MINIMAL_INHERITED_ENV_KEYS:
        if key in os.environ and os.environ[key]:
            env[key] = os.environ[key]
    if extra:
        env.update(extra)
    return env


def is_allowed_cross_site_url(
    url: str,
    *,
    frontend_port: int,
    backend_port: int,
    idp_port: int,
) -> bool:
    """Allow only owned exact HTTPS host:port origins, chrome://sandbox, or inline data/blob URLs."""
    if not url or not isinstance(url, str):
        return False
    if url == "chrome://sandbox" or url.startswith(("data:", "blob:")):
        return True
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if not parsed.hostname or parsed.port is None:
        return False
    return (parsed.hostname, parsed.port) in {
        (FRONTEND_HOST, frontend_port),
        (BACKEND_HOST, backend_port),
        (IDP_HOST, idp_port),
    }


def _provision_temp_pki(pki_dir: Path) -> tuple[str, str, str]:
    pki_dir.mkdir(parents=True, exist_ok=True)
    ca_cnf = pki_dir / "ca.cnf"
    ca_key = pki_dir / "ca.key"
    ca_crt = pki_dir / "ca.crt"
    leaf_cnf = pki_dir / "leaf.cnf"
    leaf_key = pki_dir / "leaf.key"
    leaf_csr = pki_dir / "leaf.csr"
    leaf_crt = pki_dir / "leaf.crt"

    ca_cnf.write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=v3_ca\nprompt=no\n"
        "[dn]\nCN=CYPHR-M02V-Ephemeral-CA\n"
        "[v3_ca]\nbasicConstraints=critical,CA:TRUE\n"
        "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n",
        encoding="utf-8",
    )
    leaf_cnf.write_text(
        "[req]\ndistinguished_name=dn\nprompt=no\n"
        "[dn]\nCN=cyphr-m02v-test\n"
        "[v3_req]\nbasicConstraints=CA:FALSE\n"
        "keyUsage=critical,digitalSignature,keyEncipherment\n"
        "authorityKeyIdentifier=keyid:always\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=@alt_names\n"
        "[alt_names]\n"
        f"DNS.1={FRONTEND_HOST}\n"
        f"DNS.2={BACKEND_HOST}\n"
        f"DNS.3={IDP_HOST}\n"
        "IP.1=127.0.0.1\n",
        encoding="utf-8",
    )

    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(ca_key)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "openssl", "req", "-x509", "-new", "-nodes",
            "-key", str(ca_key), "-sha256", "-days", "2",
            "-out", str(ca_crt), "-config", str(ca_cnf),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(leaf_key)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        ["openssl", "req", "-new", "-key", str(leaf_key), "-out", str(leaf_csr), "-config", str(leaf_cnf)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.run(
        [
            "openssl", "x509", "-req", "-in", str(leaf_csr),
            "-CA", str(ca_crt), "-CAkey", str(ca_key), "-CAcreateserial",
            "-out", str(leaf_crt), "-days", "2", "-sha256",
            "-extensions", "v3_req", "-extfile", str(leaf_cnf),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return str(ca_crt), str(leaf_crt), str(leaf_key)


def _allocate_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _terminate_pg(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.kill()
                proc.wait(timeout=2)
    except Exception:
        pass


class _StubIdpHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        state = qs.get("state", [""])[0]
        redirect_uri = qs.get("redirect_uri", [""])[0]

        if parsed.path == "/google/auth":
            self.send_response(302)
            self.send_header("Location", f"{redirect_uri}?{urlencode({'code': 'stub-google-code', 'state': state})}")
            self.end_headers()
            return
        if parsed.path == "/github/auth":
            self.send_response(302)
            self.send_header("Location", f"{redirect_uri}?{urlencode({'code': 'stub-github-code', 'state': state})}")
            self.end_headers()
            return
        if parsed.path == "/github/user":
            body = json.dumps({"id": 88002, "login": "gh-m02v", "name": "GitHub M02V"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/github/user/emails":
            body = json.dumps([{"email": "gh-m02v@example.com", "primary": True, "verified": True}]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length) if length else b""
        if parsed.path == "/google/token":
            body = json.dumps({"id_token": "m02v-stub-google-id-token"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        if parsed.path == "/github/token":
            body = json.dumps({"access_token": "m02v-stub-github-access-token"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, *args):
        pass


def _write_vite_https_config(temp_dir: str, frontend_token: str, leaf_key: str, leaf_cert: str) -> str:
    base_cfg_path = (REPO_ROOT / "frontend" / "vite.config.js").resolve().as_posix()
    cfg_path = Path(temp_dir) / "vite.m02v.config.mjs"
    out_dir = (Path(temp_dir) / "dist").resolve().as_posix()
    token_json = json.dumps(frontend_token)
    cfg_path.write_text(
        f"""import fs from 'node:fs';
import baseConfig from '{base_cfg_path}';

const httpsCfg = {{
  key: fs.readFileSync({json.dumps(leaf_key)}),
  cert: fs.readFileSync({json.dumps(leaf_cert)}),
}};

function healthMiddleware(_req, res) {{
  res.setHeader('Content-Type', 'application/json');
  res.end(JSON.stringify({{
    status: 'ok',
    pid: process.pid,
    ppid: process.ppid,
    instance_token: {token_json},
  }}));
}}

export default {{
  ...baseConfig,
  envDir: false,
  build: {{
    ...(baseConfig.build || {{}}),
    outDir: {json.dumps(out_dir)},
    emptyOutDir: true,
  }},
  server: {{
    https: httpsCfg,
  }},
  preview: {{
    https: httpsCfg,
  }},
  plugins: [
    ...(baseConfig.plugins || []),
    {{
      name: 'cyphr-m02v-ownership',
      configureServer(server) {{
        server.middlewares.use('/__e2e_health', healthMiddleware);
      }},
      configurePreviewServer(server) {{
        server.middlewares.use('/__e2e_health', healthMiddleware);
      }},
    }},
  ],
}};
""",
        encoding="utf-8",
    )
    return str(cfg_path)


def _assert_cookie_attrs(set_cookies: list[str], name: str, *, require_httponly: bool = True) -> str:
    match = [c for c in set_cookies if c.startswith(f"{name}=")]
    assert match, f"Missing Set-Cookie for {name}: {set_cookies}"
    sc = match[-1]
    low = sc.lower()
    if require_httponly:
        assert "httponly" in low, f"Missing HttpOnly on {name}: {sc}"
    assert "secure" in low and "samesite=none" in low and "partitioned" in low, (
        f"Unexpected cookie attributes for {name}: {sc}"
    )
    return sc


def _wait_https_owned(url: str, expected_pid: int, expected_token: str, proc: subprocess.Popen, ca_cert: str, timeout: float = 20.0):
    deadline = time.time() + timeout
    with httpx.Client(verify=ca_cert, timeout=2.0, trust_env=False) as http:
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Owned server exited prematurely ({proc.returncode}) for {url}")
            try:
                r = http.get(url)
                if r.status_code == 200:
                    data = r.json()
                    if expected_pid in (data.get("pid"), data.get("ppid")) and data.get("instance_token") == expected_token:
                        return
                    raise RuntimeError(f"Ownership mismatch at {url}: {data}")
            except httpx.HTTPError:
                time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for owned HTTPS server: {url}")


def _attach_traffic_guard_and_recorder(
    context,
    records: list,
    *,
    frontend_port: int,
    backend_port: int,
    idp_port: int,
):
    def _route(route):
        url = route.request.url
        if not is_allowed_cross_site_url(
            url,
            frontend_port=frontend_port,
            backend_port=backend_port,
            idp_port=idp_port,
        ):
            records.append({"blocked_external": url})
            return route.abort("accessdenied")
        return route.continue_()

    context.route("**/*", _route)

    def _on_response(resp):
        parsed = urlparse(resp.url)
        if parsed.scheme == "https" and parsed.hostname == BACKEND_HOST and parsed.port == backend_port:
            hdrs = resp.all_headers()
            set_cookie_list = resp.header_values("set-cookie")
            auth_hdr = resp.request.headers.get("authorization")
            cookie_hdr = resp.request.headers.get("cookie")
            session_binding_hdr = resp.request.headers.get("x-session-binding")
            records.append({
                "path": parsed.path,
                "method": resp.request.method,
                "status": resp.status,
                "has_auth": bool(auth_hdr),
                "has_cookie": bool(cookie_hdr),
                "has_session_binding": bool(session_binding_hdr),
                "cache_control": hdrs.get("cache-control"),
                "set_cookies": set_cookie_list,
            })

    context.on("response", _on_response)


def _init_nss_ca(nss_dir: Path, ca_cert: str):
    nss_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["certutil", "-N", "-d", f"sql:{nss_dir}", "--empty-password"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(
        ["certutil", "-A", "-n", "CYPHR-M02V-CA", "-t", "CT,,", "-i", ca_cert, "-d", f"sql:{nss_dir}"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _isolated_chromium_env(temp_home: Path, ca_cert: str, browsers_path: str) -> dict[str, str]:
    _init_nss_ca(temp_home / ".pki" / "nssdb", ca_cert)
    return _build_minimal_env({
        "HOME": str(temp_home),
        "PLAYWRIGHT_BROWSERS_PATH": browsers_path,
    })


def _verify_chromium_sandbox(context) -> str:
    probe = context.new_page()
    try:
        probe.goto("chrome://sandbox")
        txt = probe.evaluate("() => document.body ? document.body.innerText : ''")
        assert "Layer 1 Sandbox\tNamespace" in txt, f"Chromium namespace sandbox not active: {txt!r}"
        assert "PID namespaces\tYes" in txt, f"Chromium PID namespaces not active: {txt!r}"
        assert "Network namespaces\tYes" in txt, f"Chromium Network namespaces not active: {txt!r}"
        assert "Seccomp-BPF sandbox\tYes" in txt, f"Chromium Seccomp-BPF sandbox not active: {txt!r}"
        assert "You are adequately sandboxed." in txt, f"Chromium sandbox verification failed: {txt!r}"
        return "Namespace + PID/Net NS + Seccomp-BPF (adequately sandboxed)"
    finally:
        probe.close()


def _wait_signed_in(page, display_name: str, timeout: int = 15000):
    try:
        page.wait_for_function(
            "(name) => document.body && document.body.textContent.includes(name) && document.querySelector('[aria-label=\"Log out\"]') !== null",
            arg=display_name,
            timeout=timeout,
        )
    except Exception:
        body = page.evaluate("() => document.body ? document.body.innerText : ''")
        raise AssertionError(f"Timed out waiting for signed-in UI ({display_name}). URL={page.url} Tail={body[-500:]!r}")


def _wait_signed_out(page, timeout: int = 15000):
    page.wait_for_function(
        "() => document.body && document.body.textContent.includes('Sign in') && document.querySelector('input[type=\"password\"]') !== null",
        timeout=timeout,
    )


def run_m02v_matrix():
    temp_root = tempfile.mkdtemp(prefix="cyphr_m02v_")
    profiles_to_clean = [temp_root]
    pki_dir = Path(temp_root) / "pki"
    ca_cert, leaf_cert, leaf_key = _provision_temp_pki(pki_dir)

    real_browsers_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(Path.home() / ".cache" / "ms-playwright")

    idp_port = _allocate_port()
    backend_port = _allocate_port()
    frontend_port = _allocate_port()

    frontend_origin = f"https://{FRONTEND_HOST}:{frontend_port}"
    backend_origin = f"https://{BACKEND_HOST}:{backend_port}"
    idp_origin = f"https://{IDP_HOST}:{idp_port}"

    backend_token = secrets.token_urlsafe(16)
    frontend_token = secrets.token_urlsafe(16)

    ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ssl_ctx.load_cert_chain(leaf_cert, leaf_key)
    idp_server = http.server.ThreadingHTTPServer(("127.0.0.1", idp_port), _StubIdpHandler)
    idp_server.socket = ssl_ctx.wrap_socket(idp_server.socket, server_side=True)
    idp_thread = threading.Thread(target=idp_server.serve_forever, daemon=True)
    idp_thread.start()

    backend_proc = None
    vite_proc = None
    report = {"browsers": {}, "sandbox": {}, "results": {}}

    def _start_backend(skip_reset: bool) -> subprocess.Popen:
        env = _build_minimal_env({
            "E2E_BACKEND_PORT": str(backend_port),
            "E2E_FRONTEND_ORIGIN": frontend_origin,
            "E2E_BACKEND_ORIGIN": backend_origin,
            "E2E_IDP_ORIGIN": idp_origin,
            "E2E_CA_CERT": ca_cert,
            "E2E_SSL_CERT": leaf_cert,
            "E2E_SSL_KEY": leaf_key,
            "E2E_INSTANCE_TOKEN": backend_token,
            "E2E_SKIP_DB_RESET": "1" if skip_reset else "0",
        })
        p = subprocess.Popen(
            [sys.executable, str(CROSS_SITE_SERVER)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _wait_https_owned(f"{backend_origin}/stub-idp/health", p.pid, backend_token, p, ca_cert)
        return p

    try:
        cfg_path = _write_vite_https_config(temp_root, frontend_token, leaf_key, leaf_cert)
        vite_proc = subprocess.Popen(
            ["node", str(VITE_BIN), "--config", cfg_path, "--host", "127.0.0.1", "--port", str(frontend_port), "--strictPort"],
            cwd=str(REPO_ROOT / "frontend"),
            env=_build_minimal_env({"VITE_API_BASE_URL": backend_origin}),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _wait_https_owned(f"{frontend_origin}/__e2e_health", vite_proc.pid, frontend_token, vite_proc, ca_cert)
        backend_proc = _start_backend(skip_reset=False)
        mongo = MongoClient("mongodb://127.0.0.1:27028")["cyphr_m02_test"]

        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as pw:
            # The full Chromium binary exposes chrome://sandbox in headless mode.
            b_tmp = pw.chromium.launch(
                channel="chromium",
                headless=True,
                chromium_sandbox=True,
                env=_build_minimal_env({"HOME": temp_root, "PLAYWRIGHT_BROWSERS_PATH": real_browsers_path}),
            )
            report["browsers"]["chromium"] = b_tmp.version
            b_tmp.close()

            # 1. CHROMIUM DEFAULT + SANDBOX VERIFY + PARTITIONED CHIPS + MULTI-TAB ACCOUNT SWITCH + DELAYED COOKIE + OAUTH + RESTART
            prof1 = tempfile.mkdtemp(prefix="cyphr_c_default_")
            profiles_to_clean.append(prof1)
            home1 = Path(temp_root) / "chromium_home_1"
            env1 = _isolated_chromium_env(home1, ca_cert, real_browsers_path)
            records1 = []
            ctx1 = pw.chromium.launch_persistent_context(
                prof1, channel="chromium", headless=True, chromium_sandbox=True, ignore_https_errors=False, env=env1
            )
            report["sandbox"]["chromium_default"] = _verify_chromium_sandbox(ctx1)
            _attach_traffic_guard_and_recorder(ctx1, records1, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            pg = ctx1.pages[0]

            # 1a. Register Alice cookie-first across distinct https origins + Partitioned CHIPS check
            pg.goto(f"{frontend_origin}/")
            _wait_signed_out(pg)
            pg.get_by_role("button", name="Register").click()
            pg.get_by_label("Full name").fill("Alice M02V")
            pg.get_by_label("Email").fill("alice-m02v@example.com")
            pg.get_by_label("Password", exact=True).fill("StrongPass123!")
            pg.get_by_label("Confirm password").fill("StrongPass123!")
            pg.locator("button[type='submit']").click()
            _wait_signed_in(pg, "Alice M02V")

            # The stub deployment approves no providers. Drafting is available,
            # and Enter must not submit a chat to the backend.
            expect(pg.locator('[data-tip="No approved models available"]').first).to_be_visible()
            draft = pg.locator("#composer-input")
            draft.fill("Synthetic quarantine check")
            draft.press("Enter")
            expect(pg.get_by_role("button", name="Send message")).to_be_disabled()
            expect(draft).to_have_value("Synthetic quarantine check")
            assert not any(record.get("path") == "/chat" for record in records1)

            reg_rec = next(r for r in records1 if r.get("path") == "/api/register")
            assert reg_rec["status"] == 200 and reg_rec["cache_control"] == "no-store"
            _assert_cookie_attrs(reg_rec["set_cookies"], "access_token", require_httponly=True)
            _assert_cookie_attrs(reg_rec["set_cookies"], "csrf_token", require_httponly=False)
            assert not any(r.get("path") == "/api/auth/bearer-fallback" for r in records1)
            assert pg.evaluate("() => localStorage.getItem('cyphr_access_token')") is None
            pg.get_by_role("button", name="New chat").click()
            pg.wait_for_timeout(400)
            alice_user_doc = mongo["users"].find_one({"email": "alice-m02v@example.com"})
            assert alice_user_doc is not None and alice_user_doc.get("user_id")
            alice_uid = alice_user_doc["user_id"]
            assert mongo["chats"].count_documents({"user_id": alice_uid}) == 1

            cdp = ctx1.new_cdp_session(pg)
            all_cookies = cdp.send("Network.getAllCookies")["cookies"]
            part_access = [c for c in all_cookies if c["name"] == "access_token"]
            part_csrf = [c for c in all_cookies if c["name"] == "csrf_token"]
            assert part_access and part_access[0].get("partitionKey", {}).get("topLevelSite") == "https://cyphr-site-a.test"
            assert part_csrf and part_csrf[0].get("partitionKey", {}).get("topLevelSite") == "https://cyphr-site-a.test"
            pre_logout_cookie_val = part_access[0]["value"]
            alice_session_doc = mongo["sessions"].find_one({"user_id": alice_uid, "revoked_at": None})
            assert alice_session_doc is not None
            alice_binding = hmac.new(
                b"synthetic-m02v-https-jwt-secret-key-32bytes",
                f"{alice_uid}:{alice_session_doc['sid']}".encode(),
                hashlib.sha256,
            ).hexdigest()

            # 1b. Multi-Tab Account Switch Isolation (Alice -> Bob): Tab 2 resets via BroadcastChannel AND backend blocks stale X-Session-Binding
            pg2 = ctx1.new_page()
            pg2.goto(f"{frontend_origin}/")
            _wait_signed_in(pg2, "Alice M02V")

            # Tab 1 logs out Alice and registers Bob
            records1.clear()
            pg.locator('[aria-label="Log out"]').click()
            _wait_signed_out(pg)
            _wait_signed_out(pg2, timeout=10000)

            pg.get_by_role("button", name="Register").click()
            pg.get_by_label("Full name").fill("Bob M02V")
            pg.get_by_label("Email").fill("bob-m02v@example.com")
            pg.get_by_label("Password", exact=True).fill("StrongPass123!")
            pg.get_by_label("Confirm password").fill("StrongPass123!")
            pg.locator("button[type='submit']").click()
            _wait_signed_in(pg, "Bob M02V")
            pg.get_by_role("button", name="New chat").click()
            pg.wait_for_timeout(400)
            bob_user_doc = mongo["users"].find_one({"email": "bob-m02v@example.com"})
            assert bob_user_doc is not None and bob_user_doc.get("user_id")
            bob_uid = bob_user_doc["user_id"]
            assert mongo["chats"].count_documents({"user_id": bob_uid}) == 1

            # Also test Alice still open in Tab 2 -> Bob switches account without Tab 2 reloading first:
            pg2.reload()
            _wait_signed_in(pg2, "Bob M02V")
            pg.locator('[aria-label="Log out"]').click()
            _wait_signed_out(pg)
            _wait_signed_out(pg2, timeout=10000)

            # Re-verify direct HTTP race defense: Alice's cookie-replay 401 + Alice's X-Session-Binding against Bob's active cookie 401
            with httpx.Client(verify=ca_cert, trust_env=False) as h:
                assert h.get(f"{backend_origin}/api/me", cookies={"access_token": pre_logout_cookie_val}).status_code == 401
                bob_cookies = {c["name"]: c["value"] for c in cdp.send("Network.getAllCookies")["cookies"]}
                # Log in Bob directly via API or re-use Bob login to obtain active Bob cookie jar:
                csrf_b = h.get(f"{backend_origin}/api/csrf", headers={"Origin": frontend_origin}).json()["csrf_token"]
                login_b = h.post(
                    f"{backend_origin}/api/login",
                    json={"email": "bob-m02v@example.com", "password": "StrongPass123!"},
                    headers={"Origin": frontend_origin, "X-CSRF-Token": csrf_b},
                )
                assert login_b.status_code == 200
                bob_csrf = login_b.json()["csrf_token"]
                for m, ep in (("GET", "/api/chats"), ("GET", "/api/documents"), ("GET", "/api/csrf"), ("POST", "/api/chats/new"), ("POST", "/api/logout")):
                    mismatch = h.request(
                        m,
                        f"{backend_origin}{ep}",
                        headers={"Origin": frontend_origin, "X-CSRF-Token": bob_csrf, "X-Session-Binding": alice_binding},
                    )
                    assert mismatch.status_code == 401 and mismatch.json()["detail"] == "Session identity mismatch"
                assert mongo["chats"].count_documents({"user_id": bob_uid}) == 1
                assert mongo["chats"].count_documents({"user_id": alice_uid}) == 1
                bob_sess = mongo["sessions"].find_one({"user_id": bob_uid, "revoked_at": None})
                assert bob_sess is not None

            # 1c. Concurrent Login & Delayed Cookie-Mutating Response across Tabs (Alice delayed 1200ms vs Bob fast)
            pg.goto(f"{frontend_origin}/")
            pg2.goto(f"{frontend_origin}/")
            _wait_signed_out(pg)
            _wait_signed_out(pg2)

            delayed_once = {"done": False}

            def _delay_alice_login(route):
                if not delayed_once["done"] and urlparse(route.request.url).path == "/api/login":
                    post_data = route.request.post_data or ""
                    if "alice-m02v@example.com" in post_data:
                        delayed_once["done"] = True
                        hdrs = {**route.request.headers, "x-m02v-delay-ms": "5500"}
                        return route.continue_(headers=hdrs)
                return route.continue_()

            pg.route(f"{backend_origin}/api/login", _delay_alice_login)
            pg.get_by_label("Email").fill("alice-m02v@example.com")
            pg.get_by_label("Password", exact=True).fill("StrongPass123!")
            pg.locator("button[type='submit']").click()
            pg.wait_for_timeout(150)

            pg2.get_by_label("Email").fill("bob-m02v@example.com")
            pg2.get_by_label("Password", exact=True).fill("StrongPass123!")
            pg2.locator("button[type='submit']").click()
            _wait_signed_in(pg2, "Bob M02V", timeout=15000)

            # Delayed Alice login settles -> Tab 1 becomes Alice M02V AND Tab 2 (Bob) resets instead of leaking Alice's data into Bob's UI
            _wait_signed_in(pg, "Alice M02V", timeout=15000)
            _wait_signed_out(pg2, timeout=10000)
            pg.unroute(f"{backend_origin}/api/login")
            pg2.close()
            pg.locator('[aria-label="Log out"]').click()
            _wait_signed_out(pg)

            # 1d. Google cross-site OAuth + StrictMode single exchange + network interruption on logout + retry
            records1.clear()
            pg.locator("button:has-text('Google')").click()
            _wait_signed_in(pg, "Google M02V", timeout=20000)
            g_ex = [r for r in records1 if r.get("path") == "/api/auth/oauth/exchange"]
            assert len(g_ex) == 1 and g_ex[0]["status"] == 200 and g_ex[0]["cache_control"] == "no-store"
            _assert_cookie_attrs(g_ex[0]["set_cookies"], "access_token", require_httponly=True)
            assert not any(r.get("path") == "/api/auth/bearer-fallback" for r in records1)
            assert pg.evaluate("() => ({h: location.hash, q: location.search, ls: localStorage.getItem('cyphr_access_token'), tx: sessionStorage.getItem('cyphr_oauth_tx')})") == {"h": "", "q": "", "ls": None, "tx": None}

            aborted_once = {"done": False}

            def _abort_first_logout(route):
                if not aborted_once["done"] and urlparse(route.request.url).path == "/api/logout":
                    aborted_once["done"] = True
                    return route.abort("failed")
                return route.continue_()

            pg.route(f"{backend_origin}/api/logout", _abort_first_logout)
            pg.locator('[aria-label="Log out"]').click()
            pg.wait_for_timeout(4500)
            assert aborted_once["done"] is True
            _wait_signed_in(pg, "Google M02V")
            pg.unroute(f"{backend_origin}/api/logout")
            pg.locator('[aria-label="Log out"]').click()
            _wait_signed_out(pg)

            # 1e. GitHub cross-site OAuth + Backend Process Restart persistence
            records1.clear()
            pg.locator("button:has-text('GitHub')").click()
            _wait_signed_in(pg, "GitHub M02V", timeout=20000)
            assert len([r for r in records1 if r.get("path") == "/api/auth/oauth/exchange"]) == 1
            assert not any(r.get("path") == "/api/auth/bearer-fallback" for r in records1)

            _terminate_pg(backend_proc)
            backend_proc = _start_backend(skip_reset=True)
            pg.reload()
            _wait_signed_in(pg, "GitHub M02V", timeout=15000)
            assert not any("blocked_external" in r for r in records1)
            report["results"]["chromium_default_cross_site"] = "PASSED (sandboxed CHIPS partitioned cookie-first register, two-identity multi-tab switch & X-Session-Binding 401 guard, concurrent delayed login, Google/GitHub OAuth, logout retry, backend restart)"
            ctx1.close()

            # 2. CHROMIUM 3PC PHASEOUT MODE (chromium_sandbox=True + verified)
            prof2 = tempfile.mkdtemp(prefix="cyphr_c_phaseout_")
            profiles_to_clean.append(prof2)
            Path(prof2, "Default").mkdir(parents=True, exist_ok=True)
            Path(prof2, "Default", "Preferences").write_text(json.dumps({"profile": {"cookie_controls_mode": 1}}))
            home2 = Path(temp_root) / "chromium_home_2"
            env2 = _isolated_chromium_env(home2, ca_cert, real_browsers_path)
            records2 = []
            ctx2 = pw.chromium.launch_persistent_context(
                prof2, channel="chromium", headless=True, chromium_sandbox=True, ignore_https_errors=False,
                args=["--test-third-party-cookie-phaseout"], env=env2,
            )
            report["sandbox"]["chromium_phaseout"] = _verify_chromium_sandbox(ctx2)
            _attach_traffic_guard_and_recorder(ctx2, records2, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            p2 = ctx2.pages[0]
            p2.goto(f"{frontend_origin}/")
            _wait_signed_out(p2)
            p2.get_by_label("Email").fill("alice-m02v@example.com")
            p2.get_by_label("Password", exact=True).fill("StrongPass123!")
            p2.locator("button[type='submit']").click()
            _wait_signed_in(p2, "Alice M02V")
            login_rec2 = next(r for r in records2 if r.get("path") == "/api/login" and r.get("status") == 200)
            assert login_rec2["cache_control"] == "no-store"
            _assert_cookie_attrs(login_rec2["set_cookies"], "access_token", require_httponly=True)
            assert not any(r.get("path") == "/api/auth/bearer-fallback" for r in records2)
            p2.reload()
            _wait_signed_in(p2, "Alice M02V")
            assert not any("blocked_external" in r for r in records2)
            report["results"]["chromium_phaseout_chips"] = "PASSED (Partitioned cookie survived 3PC phaseout mode without Bearer fallback)"
            ctx2.close()

            # 3. CHROMIUM STRICTLY COOKIE-BLOCKED CROSS-SITE (chromium_sandbox=True + verified -> Bearer fallback)
            prof3 = tempfile.mkdtemp(prefix="cyphr_c_blocked_")
            profiles_to_clean.append(prof3)
            Path(prof3, "Default").mkdir(parents=True, exist_ok=True)
            Path(prof3, "Default", "Preferences").write_text(json.dumps({
                "profile": {
                    "cookie_controls_mode": 1,
                    "content_settings": {
                        "exceptions": {
                            "cookies": {
                                f"{backend_origin},{frontend_origin}": {"setting": 2},
                            }
                        }
                    },
                }
            }))
            home3 = Path(temp_root) / "chromium_home_3"
            env3 = _isolated_chromium_env(home3, ca_cert, real_browsers_path)
            records3 = []
            ctx3 = pw.chromium.launch_persistent_context(
                prof3, channel="chromium", headless=True, chromium_sandbox=True, ignore_https_errors=False, env=env3
            )
            report["sandbox"]["chromium_blocked"] = _verify_chromium_sandbox(ctx3)
            _attach_traffic_guard_and_recorder(ctx3, records3, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            p3 = ctx3.pages[0]
            p3.goto(f"{frontend_origin}/")
            _wait_signed_out(p3)
            p3.locator("button:has-text('Google')").click()
            _wait_signed_in(p3, "Google M02V", timeout=20000)

            fb_calls3 = [r for r in records3 if r.get("path") == "/api/auth/bearer-fallback"]
            assert len(fb_calls3) == 1 and fb_calls3[0]["status"] == 200
            me_probes3 = [r for r in records3 if r.get("path") == "/api/me"]
            assert any(r["status"] == 401 and not r["has_cookie"] and not r["has_auth"] for r in me_probes3)
            assert any(r["status"] == 200 and r["has_auth"] for r in me_probes3)
            assert p3.evaluate("() => localStorage.getItem('cyphr_access_token')") is None
            p3.reload()
            _wait_signed_out(p3)
            records3.clear()
            p3.get_by_label("Email").fill("alice-m02v@example.com")
            p3.get_by_label("Password", exact=True).fill("StrongPass123!")
            p3.locator("button[type='submit']").click()
            _wait_signed_in(p3, "Alice M02V")
            assert len([r for r in records3 if r.get("path") == "/api/auth/bearer-fallback"]) == 1
            p3.locator('[aria-label="Log out"]').click()
            _wait_signed_out(p3)
            assert not any("blocked_external" in r for r in records3)
            report["results"]["chromium_blocked_cookies_bearer_fallback"] = "PASSED (cookie-blocked /api/me 401 -> single Bearer fallback redemption, memory-only, reload clears, logout revokes)"
            ctx3.close()

            # 4 & 5. FIREFOX (Total Cookie Protection cookieBehavior=5 AND Strict 3PC Block cookieBehavior=1)
            b_ff = pw.firefox.launch(headless=True, env=_build_minimal_env({"HOME": temp_root, "PLAYWRIGHT_BROWSERS_PATH": real_browsers_path}))
            report["browsers"]["firefox"] = b_ff.version
            b_ff.close()

            prof4 = tempfile.mkdtemp(prefix="cyphr_ff_dfpi_")
            profiles_to_clean.append(prof4)
            _init_nss_ca(Path(prof4), ca_cert)
            records4 = []
            ctx4 = pw.firefox.launch_persistent_context(
                prof4, headless=True, ignore_https_errors=False,
                firefox_user_prefs={"network.cookie.cookieBehavior": 5},
                env=_build_minimal_env({"HOME": prof4, "PLAYWRIGHT_BROWSERS_PATH": real_browsers_path}),
            )
            _attach_traffic_guard_and_recorder(ctx4, records4, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            p4 = ctx4.pages[0] if ctx4.pages else ctx4.new_page()
            p4.goto(f"{frontend_origin}/")
            _wait_signed_out(p4)
            p4.locator("button:has-text('GitHub')").click()
            _wait_signed_in(p4, "GitHub M02V", timeout=20000)
            assert not any(r.get("path") == "/api/auth/bearer-fallback" for r in records4)
            p4.reload()
            _wait_signed_in(p4, "GitHub M02V")
            p4.locator('[aria-label="Log out"]').click()
            _wait_signed_out(p4)
            assert not any("blocked_external" in r for r in records4)
            report["results"]["firefox_dfpi_cookie_first"] = "PASSED (cookieBehavior=5 accepted Partitioned cross-site cookie without Bearer fallback; reload persisted)"
            ctx4.close()

            prof5 = tempfile.mkdtemp(prefix="cyphr_ff_block3pc_")
            profiles_to_clean.append(prof5)
            _init_nss_ca(Path(prof5), ca_cert)
            records5 = []
            ctx5 = pw.firefox.launch_persistent_context(
                prof5, headless=True, ignore_https_errors=False,
                firefox_user_prefs={"network.cookie.cookieBehavior": 1},
                env=_build_minimal_env({"HOME": prof5, "PLAYWRIGHT_BROWSERS_PATH": real_browsers_path}),
            )
            _attach_traffic_guard_and_recorder(ctx5, records5, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            p5 = ctx5.pages[0] if ctx5.pages else ctx5.new_page()
            p5.goto(f"{frontend_origin}/")
            _wait_signed_out(p5)
            p5.locator("button:has-text('Google')").click()
            _wait_signed_in(p5, "Google M02V", timeout=20000)
            fb_calls5 = [r for r in records5 if r.get("path") == "/api/auth/bearer-fallback"]
            assert len(fb_calls5) == 1 and fb_calls5[0]["status"] == 200
            assert p5.evaluate("() => localStorage.getItem('cyphr_access_token')") is None
            p5.reload()
            _wait_signed_out(p5)
            assert not any("blocked_external" in r for r in records5)
            report["results"]["firefox_strict_3pc_block_fallback"] = "PASSED (cookieBehavior=1 dropped cross-site cookie -> single Bearer fallback redemption, reload clears)"
            ctx5.close()

        # 6. Direct Negative OAuth Transaction Binding, Replay, Wrong Verifier & Expiry Checks over HTTPS
        with httpx.Client(verify=ca_cert, trust_env=False) as h:
            raw_code = "m02v-https-negative-code-123456"
            verifier = "m02v-https-valid-verifier-123456"
            challenge = hashlib.sha256(verifier.encode()).hexdigest()
            now = datetime.now(timezone.utc)
            mongo["oauth_exchanges"].insert_one({
                "code_hash": hashlib.sha256(raw_code.encode()).hexdigest(),
                "user_id": alice_uid,
                "origin": frontend_origin,
                "tx_nonce": "n",
                "tx_challenge": challenge,
                "created_at": now,
                "expires_at": now + timedelta(seconds=60),
                "consumed_at": None,
            })
            bad = h.post(f"{backend_origin}/api/auth/oauth/exchange", json={"code": raw_code, "tx_verifier": "wrong-verifier-value-123456"}, headers={"Origin": frontend_origin})
            assert bad.status_code == 401
            ok = h.post(f"{backend_origin}/api/auth/oauth/exchange", json={"code": raw_code, "tx_verifier": verifier}, headers={"Origin": frontend_origin})
            assert ok.status_code == 200
            rep = h.post(f"{backend_origin}/api/auth/oauth/exchange", json={"code": raw_code, "tx_verifier": verifier}, headers={"Origin": frontend_origin})
            assert rep.status_code == 401

            exp_code = "m02v-https-expired-code-123456"
            exp_ver = "m02v-https-expired-ver-123456"
            mongo["oauth_exchanges"].insert_one({
                "code_hash": hashlib.sha256(exp_code.encode()).hexdigest(),
                "user_id": alice_uid,
                "origin": frontend_origin,
                "tx_nonce": "n",
                "tx_challenge": hashlib.sha256(exp_ver.encode()).hexdigest(),
                "created_at": now - timedelta(seconds=120),
                "expires_at": now - timedelta(seconds=1),
                "consumed_at": None,
            })
            exp_r = h.post(f"{backend_origin}/api/auth/oauth/exchange", json={"code": exp_code, "tx_verifier": exp_ver}, headers={"Origin": frontend_origin})
            assert exp_r.status_code == 401

            wrong_cb = h.get(f"{backend_origin}/api/auth/google/callback", params={"code": "stub-google-code", "state": "forged-state"}, follow_redirects=False)
            assert wrong_cb.status_code in (302, 307)
            loc = wrong_cb.headers.get("location", "")
            assert loc.startswith(frontend_origin) and "error=" in loc and "access_token" not in (wrong_cb.headers.get("set-cookie", ""))
        report["results"]["negative_oauth_https"] = "PASSED (wrong state redirect, wrong tx_verifier preserves code -> valid redeems once -> replay 401 -> expired 401)"

        # 7. Built Production Bundle (vite build + vite preview over HTTPS on distinct cross-site origin)
        _terminate_pg(vite_proc)
        vite_proc = None
        subprocess.run(
            ["node", str(VITE_BIN), "build", "--config", cfg_path],
            cwd=str(REPO_ROOT / "frontend"),
            env=_build_minimal_env({"VITE_API_BASE_URL": backend_origin}),
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        vite_proc = subprocess.Popen(
            ["node", str(VITE_BIN), "preview", "--config", cfg_path, "--host", "127.0.0.1", "--port", str(frontend_port), "--strictPort"],
            cwd=str(REPO_ROOT / "frontend"),
            env=_build_minimal_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _wait_https_owned(f"{frontend_origin}/__e2e_health", vite_proc.pid, frontend_token, vite_proc, ca_cert)

        with sync_playwright() as pw:
            prof7a = tempfile.mkdtemp(prefix="cyphr_prod_cookie_")
            profiles_to_clean.append(prof7a)
            home7a = Path(temp_root) / "chromium_home_7a"
            env7a = _isolated_chromium_env(home7a, ca_cert, real_browsers_path)
            records7a = []
            ctx7a = pw.chromium.launch_persistent_context(
                prof7a, channel="chromium", headless=True, chromium_sandbox=True, ignore_https_errors=False, env=env7a
            )
            report["sandbox"]["chromium_prod_cookie"] = _verify_chromium_sandbox(ctx7a)
            _attach_traffic_guard_and_recorder(ctx7a, records7a, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            p7a = ctx7a.pages[0]
            p7a.goto(f"{frontend_origin}/#error=access_denied")
            _wait_signed_out(p7a)
            p7a.wait_for_function("() => location.hash === '' && location.search === ''", timeout=10000)
            p7a.get_by_label("Email").fill("alice-m02v@example.com")
            p7a.get_by_label("Password", exact=True).fill("StrongPass123!")
            p7a.locator("button[type='submit']").click()
            _wait_signed_in(p7a, "Alice M02V")
            assert not any(r.get("path") == "/api/auth/bearer-fallback" for r in records7a)
            p7a.reload()
            _wait_signed_in(p7a, "Alice M02V")
            p7a.locator('[aria-label="Log out"]').click()
            _wait_signed_out(p7a)
            assert not any("blocked_external" in r for r in records7a)
            ctx7a.close()

            prof7b = tempfile.mkdtemp(prefix="cyphr_prod_blocked_")
            profiles_to_clean.append(prof7b)
            Path(prof7b, "Default").mkdir(parents=True, exist_ok=True)
            Path(prof7b, "Default", "Preferences").write_text(json.dumps({
                "profile": {
                    "cookie_controls_mode": 1,
                    "content_settings": {
                        "exceptions": {
                            "cookies": {
                                f"{backend_origin},{frontend_origin}": {"setting": 2},
                            }
                        }
                    },
                }
            }))
            home7b = Path(temp_root) / "chromium_home_7b"
            env7b = _isolated_chromium_env(home7b, ca_cert, real_browsers_path)
            records7b = []
            ctx7b = pw.chromium.launch_persistent_context(
                prof7b, channel="chromium", headless=True, chromium_sandbox=True, ignore_https_errors=False, env=env7b
            )
            report["sandbox"]["chromium_prod_blocked"] = _verify_chromium_sandbox(ctx7b)
            _attach_traffic_guard_and_recorder(ctx7b, records7b, frontend_port=frontend_port, backend_port=backend_port, idp_port=idp_port)
            p7b = ctx7b.pages[0]
            p7b.goto(f"{frontend_origin}/")
            _wait_signed_out(p7b)
            p7b.get_by_label("Email").fill("alice-m02v@example.com")
            p7b.get_by_label("Password", exact=True).fill("StrongPass123!")
            p7b.locator("button[type='submit']").click()
            _wait_signed_in(p7b, "Alice M02V")
            assert len([r for r in records7b if r.get("path") == "/api/auth/bearer-fallback" and r.get("status") == 200]) == 1
            p7b.reload()
            _wait_signed_out(p7b)
            assert not any("blocked_external" in r for r in records7b)
            ctx7b.close()

        report["results"]["production_bundle_preview"] = "PASSED (built bundle cookie-first login, hash scrubbing, reload, logout, and blocked-cookie Bearer fallback)"

        print(json.dumps(report, indent=2))
        print("M02V_CROSS_SITE_MATRIX_PASSED")
    finally:
        _terminate_pg(vite_proc)
        _terminate_pg(backend_proc)
        idp_server.shutdown()
        for p in profiles_to_clean:
            shutil.rmtree(p, ignore_errors=True)


if __name__ == "__main__":
    run_m02v_matrix()
