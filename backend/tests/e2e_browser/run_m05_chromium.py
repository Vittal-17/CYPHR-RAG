"""Run from backend/ with `python -m tests.e2e_browser.run_m05_chromium`."""

import asyncio
import json
import sys
from unittest.mock import AsyncMock, patch

from app.domains.retrieval import RetrievalService
from tests.e2e_browser import run_m04_chromium as local
from tests.e2e_browser import run_chromium_e2e as cdp
from tests.test_m05_conversations import ANSWER


async def exercise(ws, backend_origin, frontend_origin, db, _root):
    next_id, blocked = [1], []
    posted = []

    def observe(method, params):
        if method == "Network.requestWillBeSent":
            request = params["request"]
            if request["method"] == "POST" and request["url"] == f"{backend_origin}/chat":
                headers = {name.lower(): value for name, value in request["headers"].items()}
                posted.append((headers["idempotency-key"], json.loads(request["postData"])))

    async def command(method, params=None):
        return await cdp._cdp_call(ws, next_id, blocked, method, params, on_event=observe)

    async def js(expression):
        return await cdp._cdp_eval(ws, next_id, blocked, expression, on_event=observe)

    async def wait_text(text):
        await cdp._wait_for_text(ws, next_id, blocked, text, timeout=12, on_event=observe)

    async def wait_for(expression):
        async with asyncio.timeout(10):
            while not await js(expression):
                await asyncio.sleep(0.1)

    async def type_value(selector, value, *, textarea=False, submit=False):
        input_type = "HTMLTextAreaElement" if textarea else "HTMLInputElement"
        submit_event = "input.form.requestSubmit();" if submit else ""
        await js(f"""(() => {{
            const input = document.querySelector({json.dumps(selector)});
            Object.getOwnPropertyDescriptor({input_type}.prototype, 'value').set.call(input, {json.dumps(value)});
            input.dispatchEvent(new Event('input', {{bubbles: true}}));
            {submit_event}
        }})()""")

    async def replay(key, payload):
        return await js(f"""(async () => {{
            const base = {json.dumps(backend_origin)};
            const csrf = await fetch(base + '/api/csrf', {{credentials: 'include'}}).then(r => r.json());
            const response = await fetch(base + '/chat', {{
                method: 'POST',
                credentials: 'include',
                headers: {{'Content-Type': 'application/json', 'X-CSRF-Token': csrf.csrf_token,
                           'Idempotency-Key': {json.dumps(key)}}},
                body: JSON.stringify({json.dumps(payload)})
            }});
            return {{status: response.status, body: await response.json()}};
        }})()""")

    await command("Page.enable")
    await command("Network.enable")
    await command("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 900, "deviceScaleFactor": 1, "mobile": False})
    await command("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    await command("Page.navigate", {"url": frontend_origin})
    await wait_text("Sign in")
    await js("[...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Register').click()")
    await wait_text("Create your account")
    for key, value in {
        "fullname": "M05 Browser", "email": "m05-browser@example.com",
        "password": "SyntheticBrowserPass123!", "confirmPassword": "SyntheticBrowserPass123!",
    }.items():
        await type_value(f'input[name="{key}"]', value, submit=key == "confirmPassword")

    await wait_text("M05 Browser")
    for count, question in enumerate(("First synthetic question", "Follow-up synthetic question"), start=1):
        await type_value("#composer-input", question, textarea=True)
        await wait_for("""document.querySelector('[aria-label="Send message"]')?.disabled === false""")
        await js("""document.querySelector('[aria-label="Send message"]').click()""")
        await wait_for(f"""[...document.querySelectorAll('p')].filter(p => p.textContent === 'Synthetic answer').length === {count}""")

    record = db.chats.find_one()
    chat_id = record["chat_id"]
    assert record["version"] == 2 and len(record["messages"]) == 4
    assert len(posted) == 2 and posted[0][0] != posted[1][0]
    assert posted[0][1]["chat_id"] is None and posted[1][1]["chat_id"] == chat_id
    retried = await replay(*posted[0])
    assert retried["status"] == 200 and retried["body"]["chat_id"] == chat_id and retried["body"]["version"] == 1
    assert retried["body"]["response"] == ANSWER
    assert db.chats.find_one()["messages"] == record["messages"]

    await js("""document.querySelector('[aria-label="Rename Synthetic title"]').click()""")
    await type_value('[aria-label="Conversation title"]', "Browser renamed")
    await js("""document.querySelector('[aria-label="Conversation title"]').dispatchEvent(
        new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));""")
    await wait_text("Browser renamed")
    assert db.chats.find_one()["version"] == 3

    await command("Page.reload", {"ignoreCache": True})
    await wait_text("Browser renamed")
    await wait_text("Follow-up synthetic question")
    await wait_text("reference.pdf")
    await js("""document.querySelector('[aria-label="Delete Browser renamed"]').click()""")
    await js("""document.querySelector('[aria-label="Confirm deleting Browser renamed"]').click()""")
    await wait_text("Conversation deleted")
    await wait_for("""!document.querySelector('[aria-label="Delete Browser renamed"]')""")
    assert "messages" not in db.chats.find_one()
    assert (await replay(*posted[0]))["status"] == 409
    await command("Page.reload", {"ignoreCache": True})
    await wait_text("Ask your documents anything")
    assert await js("!document.body.textContent.includes('Browser renamed')")
    assert not blocked, blocked


async def main():
    async with asyncio.timeout(75):
        await local.run(scenario=exercise, server_module="tests.e2e_browser.run_m05_chromium")
    print("M05_CHROMIUM_PASSED: sign-up, first turn, follow-up, keyed replay, rename, reload, delete")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        mode, name, backend_port, frontend_port = sys.argv[1:]
        if mode != "--serve":
            raise ValueError(f"Unexpected mode: {mode}")
        with (
            patch.object(RetrievalService, "generate_chat_response", new=AsyncMock(return_value=ANSWER)),
            patch.object(RetrievalService, "generate_auto_title", new=AsyncMock(return_value="Synthetic title")),
        ):
            local.serve(name, int(backend_port), int(frontend_port), extra_env={
                "PROVIDER_PRIVACY_APPROVALS": "groq,jina", "JINA_API_KEY": "synthetic-browser-jina",
                "GROQ_API_KEY": "synthetic-browser-groq", "LLM_GROQ_ENABLED": "true",
            })
    else:
        asyncio.run(main())
