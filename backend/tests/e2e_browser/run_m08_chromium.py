"""Exercise real PDF ingestion and Atlas retrieval from local Chromium."""

import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import patch

from pymongo.operations import SearchIndexModel

from app.domains.chat_answers import ABSTENTION, CLARIFICATION, PARTIAL_NOTICE, TITLE_INSTRUCTIONS
from app.domains.evidence_first import EVIDENCE_FIRST_INSTRUCTIONS
from llm_providers import ProviderClients
from tests.e2e_browser import run_chromium_e2e as cdp
from tests.e2e_browser import run_m04_chromium as local
from tests.evals.adapters import ATLAS_URI, INDEX_PATH
from tests.evals.protocol import completion
from tests.test_m04_ingestion import VECTOR, pdf_bytes

ANSWER = "The emergency override requires the copper jumper."
QUESTION = "What does the emergency override require?"
UNRELATED = "How far is the synthetic satellite?"
COMPARE = "Compare the emergency override requirements in override.pdf and service.pdf."
AMBIGUOUS = "What does it say about restarting?"
MODULE = "tests.e2e_browser.run_m08_chromium"


async def exercise(ws, _backend, frontend, db, root):
    next_id, blocked = [1], []

    async def command(method, params=None):
        return await cdp._cdp_call(ws, next_id, blocked, method, params)

    async def js(expression):
        return await cdp._cdp_eval(ws, next_id, blocked, expression)

    async def wait_text(text):
        await cdp._wait_for_text(ws, next_id, blocked, text, timeout=12)

    async def upload_pdf(path):
        async with asyncio.timeout(10):
            while not await js(f"Boolean(document.querySelector({json.dumps(local.FILE_INPUT)}))"):
                await asyncio.sleep(0.1)
        tree = await command("DOM.getDocument")
        match = await command("DOM.querySelector", {"nodeId": tree["root"]["nodeId"], "selector": local.FILE_INPUT})
        assert match["nodeId"], "The knowledge base upload input is missing"
        await command("DOM.setFileInputFiles", {"nodeId": match["nodeId"], "files": [str(path)]})
        await wait_text("Indexed — answers can cite this document now")

    async def send(question):
        await js(f"""(() => {{
            const input = document.querySelector('#composer-input');
            Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(input, {json.dumps(question)});
            input.dispatchEvent(new Event('input', {{bubbles: true}}));
        }})()""")
        async with asyncio.timeout(8):
            while not await js("document.querySelector('[aria-label=\"Send message\"]')?.disabled === false"):
                await asyncio.sleep(0.1)
        await js("document.querySelector('[aria-label=\"Send message\"]').click()")

    await command("Page.enable")
    await command("DOM.enable")
    await command("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
    await command("Page.navigate", {"url": frontend})
    await wait_text("Sign in")
    await js("[...document.querySelectorAll('button')].find(b => b.textContent.trim() === 'Register').click()")
    await wait_text("Create your account")
    await js("""(() => {
        for (const [name, value] of Object.entries({
            fullname: 'M08 Browser', email: 'm08-browser@example.com',
            password: 'SyntheticBrowserPass123!', confirmPassword: 'SyntheticBrowserPass123!'
        })) {
            const input = document.querySelector('input[name="' + name + '"]');
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
            input.dispatchEvent(new Event('input', {bubbles: true}));
        }
        document.querySelector('form').requestSubmit();
    })()""")
    await wait_text("M08 Browser")
    await js("""[...document.querySelectorAll('button')].find(b =>
        b.getAttribute('aria-label') === 'Open knowledge base' || b.textContent.trim().startsWith('Knowledge base')).click()""")
    await wait_text("Your documents")
    path = root / "override.pdf"
    path.write_bytes(pdf_bytes(page_texts=["The emergency override requires the copper", "jumper before restarting."]))
    await upload_pdf(path)
    chunk = db.documents.find_one({"filename": "override.pdf"})
    assert (chunk["page"], chunk["page_start"], chunk["page_end"]) == (1, 1, 2)
    service = root / "service.pdf"
    service.write_bytes(pdf_bytes(page_texts=["Service visits are tracked in the maintenance ledger."]))
    await upload_pdf(service)

    spec = json.loads(INDEX_PATH.read_bytes())
    index = SearchIndexModel(name=spec["name"], type=spec["type"], definition=spec["definition"])
    await asyncio.to_thread(db.documents.create_search_index, index)

    def ready():
        if not any(row.get("queryable") for row in db.documents.list_search_indexes(spec["name"])):
            return False
        pipeline = [{"$vectorSearch": {"index": spec["name"], "path": "embedding", "queryVector": VECTOR,
                                       "limit": 2, "numCandidates": 10}}]
        return len(list(db.documents.aggregate(pipeline))) == 2

    async with asyncio.timeout(25):
        while not await asyncio.to_thread(ready):
            await asyncio.sleep(0.25)

    await js("document.querySelector('[role=dialog] button[aria-label=\"Close\"]').click()")
    await send(QUESTION)
    await wait_text(ANSWER)
    await wait_text("override.pdf")
    await wait_text("pp. 1–2")
    await send(UNRELATED)
    await wait_text(ABSTENTION)
    assert await js("document.querySelectorAll('[aria-label=\"Sources\"]').length") == 1
    saved = db.chats.find_one()["messages"]
    assert saved[-3]["content"] == ANSWER + " [C1]"
    assert saved[-3]["state"] == "answer"
    assert saved[-3]["citations"][0] == {
        "id": "C1", "doc_id": chunk["doc_id"], "chunk_id": chunk["chunk_id"], "filename": "override.pdf",
        "page_start": 1, "page_end": 2, "snippet": chunk["text"],
    }
    assert saved[-1]["citations"] == [] and saved[-1]["state"] == "abstain"
    assert saved[-1]["content"] == ABSTENTION

    await send(COMPARE)
    await wait_text(PARTIAL_NOTICE)
    await send(AMBIGUOUS)
    await wait_text(CLARIFICATION)
    saved = db.chats.find_one()["messages"]
    assert saved[-3]["state"] == "partial_answer" and saved[-3]["citations"][0]["chunk_id"] == chunk["chunk_id"]
    assert saved[-1]["state"] == "clarify" and saved[-1]["citations"] == []

    await command("Page.reload", {"ignoreCache": True})
    await wait_text(ABSTENTION)
    await wait_text(PARTIAL_NOTICE)
    await wait_text(CLARIFICATION)
    await wait_text("override.pdf")
    await wait_text("pp. 1–2")
    assert await js("document.querySelectorAll('[aria-label=\"Sources\"]').length") == 2
    assert not blocked, blocked


async def embed_query(query):
    assert query in {QUESTION, UNRELATED, COMPARE}, query
    return [-value for value in VECTOR] if query == UNRELATED else VECTOR


async def create(*, messages, **_):
    if messages[0]["content"] == TITLE_INSTRUCTIONS:
        return completion("Emergency override")
    assert messages[0]["content"] == EVIDENCE_FIRST_INSTRUCTIONS
    data = json.loads(messages[1]["content"])
    assert data["question"] in {QUESTION, COMPARE}
    override = next(row for row in data["evidence"] if row["filename"] == "override.pdf")
    assert "copper\njumper" in override["text"]
    if data["question"] == COMPARE:
        assert {row["filename"] for row in data["evidence"]} == {"override.pdf", "service.pdf"}
    return completion(json.dumps({"state": "answer", "claims": [
        {"text": ANSWER, "evidence": [{"id": override["id"], "quote": "copper\njumper"}]},
    ]}))


async def main():
    async with asyncio.timeout(85):
        await local.run(scenario=exercise, server_module=MODULE, mongo_uri=ATLAS_URI)
    print("M09_CHROMIUM_PASSED: PDF seam, cross-page citation, abstention, partial answer, clarification, and reload")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        mode, name, backend_port, frontend_port = sys.argv[1:]
        if mode != "--serve":
            raise ValueError(f"Unexpected mode: {mode}")
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        with patch.object(ProviderClients, "get_provider_client", return_value=(client, "groq", "synthetic")):
            local.serve(name, int(backend_port), int(frontend_port), embed_query=embed_query, extra_env={
                "MONGODB_URI": ATLAS_URI,
                "PROVIDER_PRIVACY_APPROVALS": "groq,jina", "JINA_API_KEY": "synthetic-browser-jina",
                "GROQ_API_KEY": "synthetic-browser-groq", "LLM_GROQ_ENABLED": "true",
            })
    else:
        asyncio.run(main())
