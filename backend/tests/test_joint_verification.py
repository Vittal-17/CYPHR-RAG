import asyncio
import copy
import json
from io import BytesIO
import shutil
import subprocess
import tarfile

import httpx
import pytest

from app.domains.chat_answers import ANSWER_INSTRUCTIONS, ANSWER_INSTRUCTIONS_V2, Evidence, data_messages, validate_completion
from app.domains.retrieval import pack_history
from tests.evals import joint_verification as jv, m08v_execution as m08v
from tests.evals.adapters import SCOPE
from tests.evals.hosted_generation import AttemptBudget, HostedCompletion, hosted_http
from tests.evals.scoring import digest


def stage_historical_patches(root, destination, expected):
    archive = root / "docs/remediation/M-09P/R1/historical-evidence.tar.xz"
    assert digest(archive.read_bytes()) == "683dda33bc7139dad60fc3ee92a4d4f24128c96dd135e80d466a76d6038fd434"
    with tarfile.open(archive, "r:xz") as bundle:
        members = bundle.getmembers()
        assert len(members) == len(expected) and {member.name for member in members} == expected.keys()
        for member in members:
            assert member.isfile() and member.size <= 8 * 1024 * 1024
            raw = bundle.extractfile(member).read()
            sha = expected[member.name]
            assert digest(raw) == sha, member.name
            original = root / member.name
            if original.exists():
                assert digest(original.read_bytes()) == sha, member.name
            target = destination / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)


@pytest.fixture(scope="module")
def historical_source(tmp_path_factory):
    # Restore the exact pre-beta source and independently verify supplied evidence.
    release = "docs/remediation/M-08-M-09-JV/M-08-M-09-JV.patch"
    preparation = m08v.PREPARATION.read_bytes()
    assert digest(preparation) == m08v.PREPARATION_SHA
    protected = {**json.loads(preparation)["protected_sha256"], **jv.HISTORICAL}
    patches = {name: sha for name, sha in protected.items() if name.endswith(".patch")}
    patches[release] = "8d4fc198b038e1a365ae4963c7ea6bee516acac35b52f84bafe9a7ccdb31aa7b"
    snapshot = tmp_path_factory.mktemp("joint-verification-source")
    baseline = subprocess.check_output(["git", "archive", jv.BASE], cwd=jv.ROOT, timeout=15)
    with tarfile.open(fileobj=BytesIO(baseline)) as bundle:
        bundle.extractall(snapshot, filter="data")
    stage_historical_patches(jv.ROOT, snapshot, patches)
    subprocess.run(["git", "apply", "--whitespace=error-all", str(snapshot / release)],
                   cwd=snapshot, check=True, timeout=15)
    for name in (*protected, m08v.PREPARATION.relative_to(jv.ROOT)):
        if name in patches:
            continue
        path = snapshot / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(jv.ROOT / name, path)
    return snapshot


@pytest.fixture
def study(historical_source, monkeypatch):
    with monkeypatch.context() as pinned:
        pinned.setattr(jv, "ROOT", historical_source)
        pinned.setattr(m08v, "PREPARATION", historical_source / m08v.PREPARATION.relative_to(m08v.ROOT))
        pinned.setattr(m08v, "ROOT", historical_source)
        archived, protected = jv.verify_sources()
        assert len(protected) == 26
    cases = archived["reports"]["atlas"]["frozen"]["cases"]
    boundary = jv.JointBoundary(cases)
    corpus = jv.frozen_corpus()
    case = next(row for row in corpus["cases"] if row["id"] == "follow-01")
    rows = [{**corpus["evidence"][key], **SCOPE, "chunk_id": key, "registry_managed": True,
             "ingestion_attempt": "published"} for key in boundary.ranked[case["id"]]]
    evidence = {f"C{i}": Evidence.from_row(f"C{i}", row, SCOPE) for i, row in enumerate(rows, 1)}
    messages = data_messages(
        ANSWER_INSTRUCTIONS_V2, question=case["question"], history=pack_history(case["history"], include_first=True),
        evidence=[entry.prompt_data() for entry in evidence.values()],
    )
    return boundary, case["id"], rows, evidence, messages


@pytest.mark.parametrize("change", ["historical", "question", "history", "private_text", "private_filename",
                                  "tenant", "kb", "page", "attempt", "rank", "foreign_case"])
def test_boundary_rejects_changed_input_before_transport(study, change):
    boundary, case, rows, _, messages = study
    if change == "historical":
        messages[0]["content"] = ANSWER_INSTRUCTIONS
    elif change in ("question", "history"):
        data = json.loads(messages[1]["content"])
        data[change] = "unauthorized data"
        messages[1]["content"] = json.dumps(data)
    elif change == "rank":
        rows.reverse()
    elif change == "foreign_case":
        case = "unauthorized-case"
    else:
        fields = {"private_text": "text", "private_filename": "filename", "tenant": "user_id", "kb": "kb_id",
                  "page": "page", "attempt": "ingestion_attempt"}
        rows[0][fields[change]] = "unauthorized data"
    with pytest.raises(ValueError):
        boundary.payload(case, rows, messages=messages, temperature=.2, max_completion_tokens=2048)


@pytest.mark.parametrize(("content", "finish", "refusal", "state", "reason"), [
    ('{"state":"answer","claims":[{"text":"Recorded value","evidence":["C1"]}]}', "stop", None, "answer", None),
    ('{"state":"partial_answer","claims":[{"text":"Recorded value","evidence":["C1"]}]}', "stop", None,
     "partial_answer", None),
    ('{"state":"clarify"}', "stop", None, "clarify", None),
    ('{"state":"abstain"}', "stop", None, "abstain", "model_abstention"),
    ('{"state":"answer","claims":[{"text":"Recorded value","evidence":["C99"]}]}', "stop", None, "abstain",
     "protocol_rejection"),
    (None, "length", None, "abstain", "protocol_rejection"),
    (None, "stop", "declined", "abstain", "provider_refusal"),
])
def test_wire_payload_uses_current_instructions_and_result_uses_production_validator(study, content, finish, refusal,
                                                                                   state, reason):
    boundary, case, rows, evidence, messages = study
    kwargs = {"messages": messages, "temperature": .2, "max_completion_tokens": 2048}
    wire = boundary.payload(case, rows, **kwargs)

    def handle(request):
        assert request.method == "POST" and str(request.url) == jv.ENDPOINT
        assert request.headers["Authorization"] == "Bearer free"
        assert request.content == wire
        assert json.loads(request.content)["messages"] == messages
        return httpx.Response(200, json={
            "model": jv.MODEL, "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            "choices": [{"finish_reason": finish, "message": {"content": content, "refusal": refusal}}],
        })

    async def run():
        async with hosted_http(transport=httpx.MockTransport(handle)) as http:
            hosted = HostedCompletion(http, boundary, AttemptBudget())
            output = await hosted.create(case_id=case, rows=rows, expected_payload=wire, model=jv.MODEL, **kwargs)
            assert hosted.attempts[0]["usage"]["total_tokens"] == 30
            return validate_completion(output, evidence)

    answer = asyncio.run(run())
    assert (answer.state, answer.abstention_reason) == (state, reason)
    assert bool(answer.citations) == (state in ("answer", "partial_answer"))


def test_joint_cache_requires_exclusive_files_and_exact_manifest(tmp_path, monkeypatch):
    test_key = "a" * 64
    plan = {test_key: ("retrieval.query", "Synthetic")}
    directory = tmp_path / "cache"
    directory.mkdir(mode=0o700)
    for name in ("vector-manifest.json", f"{test_key}.json"):
        (directory / name).touch(mode=0o600)
    keys_seen = []

    class FakeCache:
        manifest_sha256 = jv.MANIFEST_SHA

        def __init__(self, folder, supplied_plan):
            assert folder == directory and supplied_plan == plan
            keys_seen.extend(supplied_plan)

    monkeypatch.setattr(jv, "CachedJina", FakeCache)
    jv.verify_cache(directory, plan)
    (directory / f"{test_key}.json").chmod(0o644)
    with pytest.raises(ValueError, match="permissions"):
        jv.verify_cache(directory, plan)
    (directory / f"{test_key}.json").chmod(0o600)
    FakeCache.manifest_sha256 = "changed"
    with pytest.raises(ValueError, match="exact collected"):
        jv.verify_cache(directory, plan)
    assert keys_seen == [test_key, test_key]


def test_joint_ranks_and_prompt_order_are_independent_of_labels(study):
    boundary, case, rows, _, messages = study
    original = boundary.payload(case, rows, messages=messages, temperature=.2, max_completion_tokens=2048)
    altered = copy.deepcopy(boundary._cases[case])
    altered["relevance"] = {}
    altered["facts"] = []
    boundary._cases[case] = altered
    current = boundary.payload(case, rows, messages=messages, temperature=.2, max_completion_tokens=2048)
    assert digest(original) == digest(current)
