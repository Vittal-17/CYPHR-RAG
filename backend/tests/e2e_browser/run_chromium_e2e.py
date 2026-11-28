"""Reproducible headless Chromium CDP E2E check for CYPHR M-02 auth lifecycle."""

import asyncio
import contextlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse
import httpx
import websockets

REPO_ROOT = Path(__file__).resolve().parents[3]
STUB_SERVER = Path(__file__).resolve().parent / "stub_server.py"
VITE_BIN = REPO_ROOT / "frontend" / "node_modules" / "vite" / "bin" / "vite.js"
CHROMIUM_BIN = "/usr/bin/chromium"


def allocate_ephemeral_port() -> int:
    """Bind an ephemeral loopback port and release it for an owned child subprocess."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def is_allowed_browser_url(url: str, frontend_port: int, backend_port: int) -> bool:
    """Restrict browser requests strictly to the owned local frontend/backend origins or inline schemes."""
    if not url or not isinstance(url, str):
        return False
    if url.startswith(("data:", "blob:")):
        return True
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "ws"):
        return False
    if parsed.hostname not in ("localhost", "127.0.0.1"):
        return False
    return parsed.port in (frontend_port, backend_port)


def build_chromium_command(user_data_dir: str, cdp_port: int = 0) -> list[str]:
    """Build Chromium launch arguments without --no-sandbox and with local DNS/background restrictions."""
    return [
        CHROMIUM_BIN,
        "--headless",
        "--disable-gpu",
        "--no-first-run",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={user_data_dir}",
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
        "about:blank",
    ]


def write_ephemeral_vite_config(user_data_dir: str, frontend_instance_token: str) -> str:
    """Write a temporary Vite config wrapper exposing an ownership health endpoint inside user_data_dir."""
    base_cfg_path = (REPO_ROOT / "frontend" / "vite.config.js").resolve().as_posix()
    cfg_path = Path(user_data_dir) / "vite.e2e.config.mjs"
    token_json = json.dumps(frontend_instance_token)
    cfg_path.write_text(
        f"""import baseConfig from '{base_cfg_path}';

export default {{
  ...baseConfig,
  envDir: false,
  plugins: [
    ...(baseConfig.plugins || []),
    {{
      name: 'cyphr-e2e-ownership',
      configureServer(server) {{
        server.middlewares.use('/__e2e_health', (_req, res) => {{
          res.setHeader('Content-Type', 'application/json');
          res.end(JSON.stringify({{
            status: 'ok',
            pid: process.pid,
            ppid: process.ppid,
            instance_token: {token_json},
          }}));
        }});
      }},
    }},
  ],
}};
""",
        encoding="utf-8",
    )
    return str(cfg_path)


def terminate_process_group(proc: subprocess.Popen | None) -> None:
    """Safely terminate an owned process and its process group without raising."""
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
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=2)
    except Exception:
        with contextlib.suppress(Exception):
            proc.kill()


def cleanup_e2e_resources(procs: list[subprocess.Popen | None], user_data_dir: str | None) -> None:
    """Guarantee subprocess and temporary Chromium profile cleanup even on failure."""
    for proc in procs:
        terminate_process_group(proc)
    if user_data_dir:
        shutil.rmtree(user_data_dir, ignore_errors=True)


async def _cdp_call(ws, next_id: list[int], disallowed_urls: list[str], method: str, params: dict | None = None, *, on_event=None):
    msg_id = next_id[0]
    next_id[0] += 1
    await ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
    while True:
        raw = await ws.recv()
        data = json.loads(raw)
        if on_event is not None and "method" in data:
            on_event(data["method"], data.get("params", {}))
        if data.get("method") == "Fetch.requestPaused":
            req_params = data["params"]
            req_id = req_params["requestId"]
            req_url = req_params["request"]["url"]
            if not hasattr(ws, "_allowed_ports") or is_allowed_browser_url(
                req_url, ws._allowed_ports[0], ws._allowed_ports[1]
            ):
                await ws.send(json.dumps({
                    "id": next_id[0],
                    "method": "Fetch.continueRequest",
                    "params": {"requestId": req_id},
                }))
            else:
                disallowed_urls.append(req_url)
                await ws.send(json.dumps({
                    "id": next_id[0],
                    "method": "Fetch.failRequest",
                    "params": {"requestId": req_id, "errorReason": "AccessDenied"},
                }))
            next_id[0] += 1
            continue
        if data.get("id") == msg_id:
            if "error" in data:
                raise RuntimeError(f"CDP error on {method}: {data['error']}")
            return data.get("result", {})


async def _cdp_eval(ws, next_id: list[int], disallowed_urls: list[str], expr: str, *, on_event=None):
    res = await _cdp_call(
        ws,
        next_id,
        disallowed_urls,
        "Runtime.evaluate",
        {"expression": expr, "returnByValue": True, "awaitPromise": True},
        on_event=on_event,
    )
    if "exceptionDetails" in res:
        raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
    return res.get("result", {}).get("value")


async def _wait_for_text(ws, next_id: list[int], disallowed_urls: list[str], text: str, timeout: float = 20.0, *, on_event=None):
    deadline = time.time() + timeout
    expression = "document.body ? document.body.textContent : ''"
    while time.time() < deadline:
        body = await _cdp_eval(ws, next_id, disallowed_urls, expression, on_event=on_event)
        if disallowed_urls:
            raise AssertionError(f"Disallowed browser network targets detected: {disallowed_urls}")
        if body and text in body:
            return body
        await asyncio.sleep(0.25)
    body = await _cdp_eval(ws, next_id, disallowed_urls, expression, on_event=on_event)
    raise AssertionError(f"Timed out waiting for text {text!r}. Body was:\n{body[:600]}")


async def _wait_backend_owned(backend_port: int, backend_proc: subprocess.Popen, instance_token: str, timeout: float = 15.0):
    deadline = time.time() + timeout
    async with httpx.AsyncClient() as http:
        while time.time() < deadline:
            if backend_proc.poll() is not None:
                raise RuntimeError(f"Stub backend exited prematurely with code {backend_proc.returncode}")
            try:
                resp = await http.get(f"http://127.0.0.1:{backend_port}/stub-idp/health", timeout=1.0)
                if resp.status_code == 200:
                    payload = resp.json()
                    if payload.get("pid") == backend_proc.pid and payload.get("instance_token") == instance_token:
                        return
                    raise RuntimeError(f"Unexpected backend ownership mismatch on port {backend_port}: {payload}")
            except httpx.HTTPError:
                await asyncio.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for owned stub backend on port {backend_port}")


async def _wait_vite_owned(
    frontend_port: int,
    vite_proc: subprocess.Popen,
    frontend_instance_token: str,
    timeout: float = 15.0,
):
    deadline = time.time() + timeout
    async with httpx.AsyncClient() as http:
        while time.time() < deadline:
            if vite_proc.poll() is not None:
                raise RuntimeError(f"Vite dev server exited prematurely with code {vite_proc.returncode}")
            try:
                health_resp = await http.get(f"http://localhost:{frontend_port}/__e2e_health", timeout=1.0)
                if health_resp.status_code == 200:
                    payload = health_resp.json()
                    pid_matches = vite_proc.pid in (payload.get("pid"), payload.get("ppid"))
                    if not pid_matches or payload.get("instance_token") != frontend_instance_token:
                        raise RuntimeError(f"Unexpected Vite ownership mismatch on port {frontend_port}: {payload}")
                    page_resp = await http.get(f"http://localhost:{frontend_port}/", timeout=1.0)
                    if page_resp.status_code == 200 and "CYPHR" in page_resp.text:
                        return
            except httpx.HTTPError:
                await asyncio.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for owned Vite server on port {frontend_port}")


async def _wait_cdp_owned(
    chrome_proc: subprocess.Popen,
    user_data_dir: str,
    timeout: float = 15.0,
) -> str:
    deadline = time.time() + timeout
    active_port_file = Path(user_data_dir) / "DevToolsActivePort"
    async with httpx.AsyncClient() as http:
        while time.time() < timeout + (deadline - timeout):
            if time.time() >= deadline:
                break
            if chrome_proc.poll() is not None:
                raise RuntimeError(
                    f"Secure Chromium launch (without --no-sandbox) exited prematurely with code {chrome_proc.returncode}"
                )
            try:
                if not active_port_file.exists():
                    await asyncio.sleep(0.2)
                    continue
                lines = [line.strip() for line in active_port_file.read_text(encoding="utf-8").splitlines() if line.strip()]
                if len(lines) < 2 or not lines[0].isdigit():
                    await asyncio.sleep(0.2)
                    continue
                cdp_port = int(lines[0])
                expected_browser_ws_path = lines[1]

                ver_resp = await http.get(f"http://127.0.0.1:{cdp_port}/json/version", timeout=1.0)
                if ver_resp.status_code != 200:
                    await asyncio.sleep(0.2)
                    continue
                browser_ws = ver_resp.json().get("webSocketDebuggerUrl", "")
                if urlparse(browser_ws).path != expected_browser_ws_path:
                    raise RuntimeError(f"CDP browser WebSocket mismatch: {browser_ws} vs {expected_browser_ws_path}")

                resp = await http.get(f"http://127.0.0.1:{cdp_port}/json", timeout=1.0)
                pages = [p for p in resp.json() if p.get("type") == "page" and p.get("webSocketDebuggerUrl")]
                if pages:
                    return pages[0]["webSocketDebuggerUrl"]
            except httpx.HTTPError:
                await asyncio.sleep(0.25)
    raise RuntimeError("Owned secure Chromium CDP did not become ready in time")


async def run_e2e(*, _inject_after_launch=None):
    backend_port = allocate_ephemeral_port()
    frontend_port = allocate_ephemeral_port()
    backend_instance_token = secrets.token_urlsafe(16)
    frontend_instance_token = secrets.token_urlsafe(16)
    user_data_dir = tempfile.mkdtemp(prefix="cyphr_chromium_")

    backend_proc = None
    vite_proc = None
    chrome_proc = None
    disallowed_urls: list[str] = []

    try:
        vite_cfg_path = write_ephemeral_vite_config(user_data_dir, frontend_instance_token)
        backend_env = {
            **os.environ,
            "E2E_BACKEND_PORT": str(backend_port),
            "E2E_FRONTEND_PORT": str(frontend_port),
            "E2E_INSTANCE_TOKEN": backend_instance_token,
        }
        backend_proc = subprocess.Popen(
            [sys.executable, str(STUB_SERVER)],
            env=backend_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        vite_proc = subprocess.Popen(
            [
                "node",
                str(VITE_BIN),
                "--config",
                vite_cfg_path,
                "--host",
                "127.0.0.1",
                "--port",
                str(frontend_port),
                "--strictPort",
            ],
            cwd=str(REPO_ROOT / "frontend"),
            env={**os.environ, "VITE_API_BASE_URL": f"http://localhost:{backend_port}"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        chrome_proc = subprocess.Popen(
            build_chromium_command(user_data_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

        if _inject_after_launch is not None:
            _inject_after_launch(
                backend_proc=backend_proc,
                vite_proc=vite_proc,
                chrome_proc=chrome_proc,
                user_data_dir=user_data_dir,
            )

        await _wait_backend_owned(backend_port, backend_proc, backend_instance_token)
        await _wait_vite_owned(frontend_port, vite_proc, frontend_instance_token)
        ws_url = await _wait_cdp_owned(chrome_proc, user_data_dir)

        next_id = [1]
        base_frontend_url = f"http://localhost:{frontend_port}"
        async with websockets.connect(ws_url) as ws:
            ws._allowed_ports = (frontend_port, backend_port)
            await _cdp_call(ws, next_id, disallowed_urls, "Page.enable")
            await _cdp_call(ws, next_id, disallowed_urls, "Runtime.enable")
            await _cdp_call(
                ws,
                next_id,
                disallowed_urls,
                "Fetch.enable",
                {"patterns": [{"urlPattern": "*"}]},
            )

            await _cdp_call(
                ws,
                next_id,
                disallowed_urls,
                "Page.navigate",
                {"url": f"{base_frontend_url}/"},
            )
            await _wait_for_text(ws, next_id, disallowed_urls, "Sign in")

            # Google OAuth -> #oauth_code= -> cookie-first exchange -> workspace
            await _cdp_eval(
                ws,
                next_id,
                disallowed_urls,
                "[...document.querySelectorAll('button')].find(b => b.innerText.includes('Google')).click()",
            )
            await _wait_for_text(ws, next_id, disallowed_urls, "Google E2E", timeout=20.0)
            state = await _cdp_eval(
                ws,
                next_id,
                disallowed_urls,
                "({hash: window.location.hash, search: window.location.search, ls: localStorage.getItem('cyphr_access_token'), tx: sessionStorage.getItem('cyphr_oauth_tx')})",
            )
            assert state == {"hash": "", "search": "", "ls": None, "tx": None}, f"Unexpected post-Google state: {state}"

            # Reload -> cookie-only session persistence
            await _cdp_call(ws, next_id, disallowed_urls, "Page.reload", {"ignoreCache": True})
            await _wait_for_text(ws, next_id, disallowed_urls, "Google E2E", timeout=15.0)

            # Browser logout UX & reload state check (server revocation proven in backend Mongo suite)
            await _cdp_eval(ws, next_id, disallowed_urls, "document.querySelector('[aria-label=\"Log out\"]').click()")
            await _wait_for_text(ws, next_id, disallowed_urls, "Sign in", timeout=15.0)
            await _cdp_call(ws, next_id, disallowed_urls, "Page.reload", {"ignoreCache": True})
            await _wait_for_text(ws, next_id, disallowed_urls, "Sign in", timeout=15.0)

            # GitHub OAuth -> #oauth_code= -> cookie-first exchange -> workspace
            await _cdp_eval(
                ws,
                next_id,
                disallowed_urls,
                "[...document.querySelectorAll('button')].find(b => b.innerText.includes('GitHub')).click()",
            )
            await _wait_for_text(ws, next_id, disallowed_urls, "GitHub E2E", timeout=20.0)
            gh_state = await _cdp_eval(
                ws,
                next_id,
                disallowed_urls,
                "({hash: window.location.hash, search: window.location.search, ls: localStorage.getItem('cyphr_access_token'), tx: sessionStorage.getItem('cyphr_oauth_tx')})",
            )
            assert gh_state == {"hash": "", "search": "", "ls": None, "tx": None}, f"Unexpected post-GitHub state: {gh_state}"
            assert not disallowed_urls, f"Disallowed browser network targets detected: {disallowed_urls}"
            print(
                "CHROMIUM_E2E_PASSED: Google OAuth, cookie reload, browser logout UX + reload, "
                "and GitHub OAuth verified with ephemeral ports, owned processes, and local CDP traffic allowlist."
            )
    finally:
        cleanup_e2e_resources([chrome_proc, vite_proc, backend_proc], user_data_dir)


if __name__ == "__main__":
    asyncio.run(run_e2e())
