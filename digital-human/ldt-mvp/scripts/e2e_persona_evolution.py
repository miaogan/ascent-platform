"""Drive the ERIS-10 API through a complete, human-approved evolution cycle."""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


class API:
    def __init__(self, base_url: str, token: str = "") -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token

    def call(self, method: str, path: str, body: dict[str, Any] | None = None,
             params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"Accept": "application/json"}
        if self.token:
            headers["X-Session-Token"] = self.token
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                detail = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                detail = {"error": raw.decode("utf-8", "replace")}
            raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
        return json.loads(raw.decode("utf-8"))


def print_stage(name: str, payload: dict[str, Any]) -> None:
    print(f"\n== {name} ==")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8766")
    parser.add_argument("--token", default="")
    parser.add_argument("--persona-id", required=True)
    parser.add_argument("--team-id", default="_default")
    parser.add_argument("--material-file", required=True)
    parser.add_argument("--title", default="Persona evolution source")
    parser.add_argument("--kb-id", default="")
    parser.add_argument("--top-k", type=int, default=8)
    parser.add_argument("--instruction", default="")
    parser.add_argument("--approve", action="store_true")
    parser.add_argument(
        "--chat-input",
        default="In one short sentence, who are you now?",
    )
    parser.add_argument("--reflection", default="")
    parser.add_argument("--reflection-instruction", default="")
    parser.add_argument("--rollback", action="store_true")
    args = parser.parse_args()

    material_path = Path(args.material_file)
    text = material_path.read_text(encoding="utf-8")
    api = API(args.base_url, args.token)
    scope = {
        "persona_id": args.persona_id,
        "team_id": args.team_id,
        "profile": "private",
        "shareable": False,
    }
    ingested = api.call("POST", "/ascend/evolution/materials", {
        "title": args.title,
        "text": text,
        **scope,
        **({"kb_id": args.kb_id} if args.kb_id else {}),
        "wait_seconds": 30,
    })
    print_stage("material", ingested)
    material = ingested["material"]

    deadline = time.monotonic() + 120
    while True:
        try:
            extracted = api.call(
                "POST",
                f"/ascend/evolution/materials/{material['material_id']}/extract",
                {**scope, "top_k": args.top_k, "wait_seconds": 30},
            )
            break
        except RuntimeError as exc:
            if "not indexed" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(2)
    print_stage("evidence", extracted)
    evidence = extracted["evidence"]
    if evidence["status"] != "ready":
        raise RuntimeError("RAG returned no cited evidence for this material")

    drafted = api.call("POST", "/ascend/evolution/drafts", {
        **scope,
        "evidence_id": evidence["evidence_id"],
        "instruction": args.instruction,
    })
    print_stage("draft", drafted)
    draft = drafted["draft"]
    if not str(draft.get("diff") or "").strip():
        raise RuntimeError(
            "NexusFlow produced no persona difference; add a specific --instruction "
            "or ingest evidence that changes identity, voice, values or narrative"
        )
    if not args.approve:
        print("\nDraft is awaiting human approval; rerun with --approve to publish.")
        return 0

    published = api.call(
        "POST",
        f"/ascend/evolution/drafts/{draft['draft_id']}/publish",
        {**scope, "note": "approved by e2e_persona_evolution.py"},
    )
    print_stage("published", published)
    version = published["version"]
    baseline_id = version.get("base_version_id")

    chatted = api.call("POST", "/chat", {
        "user_input": args.chat_input,
        "persona_id": args.persona_id,
        "session_id": f"persona-evolution-{version['version_id']}",
    })
    print_stage("conversation", chatted)
    if not str(chatted.get("reply") or "").strip() or chatted.get("status") in {
        "error", "blocked", "heuristic",
    }:
        raise RuntimeError(f"post-evolution conversation failed: {chatted}")

    if args.reflection:
        reflected = api.call("POST", "/ascend/evolution/reflections", {
            **scope,
            "signal": args.reflection,
            "instruction": args.reflection_instruction,
            "version_id": version["version_id"],
            "top_k": args.top_k,
        })
        print_stage("reflection proposal", reflected)

    if args.rollback:
        if not baseline_id:
            raise RuntimeError("published version has no baseline rollback target")
        rolled_back = api.call(
            "POST",
            f"/ascend/evolution/versions/{baseline_id}/rollback",
            {**scope, "note": "e2e rollback to baseline"},
        )
        print_stage("rollback", rolled_back)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
