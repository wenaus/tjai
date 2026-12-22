#!/usr/bin/env python3
"""Focused checks of bootstrap completeness, scope and failure handling."""
import session_bootstrap as boot


def rejects(function, message):
    try:
        function()
    except RuntimeError as exc:
        assert message in str(exc), str(exc)
    else:
        raise AssertionError(f"Expected failure containing {message!r}")


requests = []


def paged(tool, arguments):
    requests.append(arguments)
    offset = arguments["offset"]
    return {"entries": [{"entry_id": str(offset), "content": "complete content"}],
            "complete": offset == 1, "next_offset": None if offset else 1}


assert len(list(boot.pages("get_profile", {}, paged))) == 2
assert [row["offset"] for row in requests] == [0, 1]
rejects(lambda: list(boot.pages("get_profile", {}, lambda *_: {
    "entries": [], "complete": False, "next_offset": 0})), "non-forward")


def shared(tool, arguments):
    if arguments["context"] == "swf":
        assert arguments["location_name"] == "swf-testbed"
        assert arguments.get("include_general", True)
        entries = [{"entry_id": "general", "content": "Full common instruction."}]
    else:
        assert arguments["include_general"] is False and "location_name" not in arguments
        entries = []
    entries.append({"entry_id": arguments["context"], "content": "Full project instruction."})
    return {"entries": entries, "complete": True}


assert len(boot.guidance(("swf", "tjai"), "swf-testbed", shared)) == 3
rejects(lambda: boot.guidance(("swf", "tjai"), "swf-testbed", lambda _, arguments: {
    "entries": [{"entry_id": "same", "content": arguments["context"]}],
    "complete": True}), "Guidance changed")


own = {"id": "self", "native_id": "native-self", "host": "test-host", "client": "codex",
       "online": True, "delivery": "codex_app_server", "name": "test-1", "state": "active"}


def packet(peers, content="Profile text"):
    calls = []

    def read(tool, arguments):
        calls.append(tool)
        if tool == "list_sessions":
            assert arguments["host"] == own["host"] and not arguments["include_offline"]
            return peers
        assert tool in ("get_profile", "get_ai_guidance"), tool
        return {"entries": [{"entry_id": tool, "content": content if tool == "get_profile"
                             else "Guidance text"}], "complete": True}

    output, metrics = boot.build(own["host"], ("tjai",), read, native_id=own["native_id"])
    assert calls == ["get_profile", "get_ai_guidance", "list_sessions"]
    assert len(output) == metrics["characters"]
    return output


output = packet([own, {**own, "native_id": "other", "name": "peer-name"}])
assert output.count("Profile text") == output.count("Guidance text") == 1
assert "peer-name" not in output and "AI Hi" not in output
assert "one ready line" in output
rejects(lambda: packet([own], "X" * boot.MAX_OUTPUT_CHARS), "No content was truncated")
for field, value in (("host", "elsewhere"), ("client", "claude"), ("native_id", "other"),
                     ("online", False), ("delivery", "pull")):
    rejects(lambda: packet([{**own, field: value}]), "no online native TJAI receiver")
rejects(lambda: packet([]), "no online native TJAI receiver")
rejects(lambda: packet({}), "expected a session list")
print("Compact bootstrap scope, pagination, deduplication, budget and receiver checks passed.")
