# M-02V Cross-Site HTTPS E2E Provisioning & Cleanup

`run_cross_site_https_m02v.py` provisions its own disposable ECDSA Root CA and SAN leaf certificates inside a temporary directory and loads them strictly into isolated per-profile Chromium/Firefox NSS databases (`certutil`). It strips inherited proxy, CA bundle, and production environment variables and disables `dotenv.load_dotenv`.

## Prerequisites (Disposables / Hosts)
1. Local MongoDB `7.0` listening on `127.0.0.1:27028` (tested against `cyphr_m02_test` only).
2. Python environment with `pytest`, `playwright`, `httpx`, `pymongo`, `motor`, `fastapi`, `uvicorn`, plus Playwright Chromium and Firefox, `openssl`, and `libnss3-tools` (`certutil`).
3. Local `/etc/hosts` entries mapping the three owned `.test` sites to loopback:
   ```text
   127.0.0.1 app.cyphr-site-a.test
   127.0.0.1 api.cyphr-site-b.test
   127.0.0.1 idp.cyphr-idp.test
   ```

## Run
```bash
/path/to/venv/bin/python backend/tests/e2e_browser/run_cross_site_https_m02v.py
```

## Cleanup
- Temporary PKI, Vite build/config, browser profiles, and isolated NSS trust stores are deleted automatically in `finally:`.
- To remove the `/etc/hosts` test entries afterward:
  ```bash
  sudo sed -i '/cyphr-site-a\.test\|cyphr-site-b\.test\|cyphr-idp\.test/d' /etc/hosts
  ```
