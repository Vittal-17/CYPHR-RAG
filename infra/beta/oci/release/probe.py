"""Probe the reviewed container without credentials or inference."""

import argparse
from http.client import HTTPConnection
import os
from pathlib import Path
import platform
import sys


HOST = "api.beta.cyphr.cfd"
ORIGIN = "https://beta.cyphr.cfd"


def check_runtime(architecture):
    if platform.machine() != architecture or sys.version_info[:3] != (3, 12, 16):
        raise RuntimeError("Unexpected machine or CPython build")
    if (os.getuid(), os.getgid()) != (10001, 10001) or not os.statvfs("/").f_flag & os.ST_RDONLY:
        raise RuntimeError("Expected the read-only non-root runtime")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
                  if ":" in line)
    if int(status["CapEff"], 16) or int(status["NoNewPrivs"]) != 1:
        raise RuntimeError("Container privilege policy differs")
    import bcrypt
    import bson._cbson
    import _cffi_backend
    import cryptography.hazmat.bindings._rust
    import jiter
    import pydantic_core
    import pymongo._cmessage
    from main import app

    if not app or not bcrypt.checkpw(b"synthetic-auth-probe", bcrypt.hashpw(b"synthetic-auth-probe", bcrypt.gensalt(rounds=4))):
        raise RuntimeError("Application import or native bcrypt check failed")
    print(f"{architecture} CPython 3.12.16 runtime imports and isolation verified")


def check_health():
    if any(os.environ.get(key) != "false" for key in (
        "LLM_FREELLM_ENABLED", "LLM_GEMINI_ENABLED", "LLM_GROQ_ENABLED",
    )) or os.environ.get("PROVIDER_PRIVACY_APPROVALS") or os.environ.get("JINA_API_KEY"):
        raise RuntimeError("Health probe requires the reviewed disabled-provider configuration")

    def get(path, host, origin):
        conn = HTTPConnection("172.30.241.3", 8000, timeout=3)
        try:
            conn.request("GET", path, headers={"Host": host, "Origin": origin})
            response = conn.getresponse()
            return response.status, response.headers, response.read(1024)
        finally:
            conn.close()

    status, headers, body = get("/health", HOST, ORIGIN)
    if (status != 200 or body != b'{"status":"ok","service":"CYPHR-RAG"}'
            or headers.get("Set-Cookie") or headers.get("Access-Control-Allow-Origin") != ORIGIN
            or headers.get("Access-Control-Allow-Credentials") != "true"):
        raise RuntimeError("Health body, cookie or origin contract differs")
    status, _, _ = get("/api/me", "wrong.invalid", ORIGIN)
    if status != 400:
        raise RuntimeError("Unexpected response to wrong Host")
    status, headers, _ = get("/api/me", HOST, "https://foreign.invalid")
    if status != 401 or headers.get("Access-Control-Allow-Origin"):
        raise RuntimeError("Unexpected foreign origin or unauthenticated account access")
    print("Sealed beta health, Host, origin and authentication probes passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["imports", "health"])
    parser.add_argument("--architecture", choices=["aarch64", "x86_64"], default="aarch64")
    args = parser.parse_args()
    check_runtime(args.architecture)
    if args.mode == "health":
        check_health()


if __name__ == "__main__":
    main()
