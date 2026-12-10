"""/trim: the person frees context by cutting the output of commands from before their last message. Each cut output
is kept in a file the stub names, so the model can read it again, and the model is told what happened."""
from __future__ import annotations

import io
import json

from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fakes import FakeModel, call, load_runtime, make_session, say, sent_items, tool_outputs, transcript
from tenku import session, ui

LONG = "python3 -c \"print(('first' + '-output ') * 200)\""     # the command's text stays; only its output goes
LATER = "python3 -c \"print(('second' + '-output ') * 200)\""


def two_messages(tmp_path, srv):
    """A session where the person sent two messages, each answered after one long command (and a short one)."""
    h = make_session(tmp_path, srv.url)
    agent = load_runtime(h).Agent(h)
    agent.start()
    assert agent.submit("first")[0] == "replied"
    assert agent.submit("second")[0] == "replied"
    return h, agent


def test_trim_cuts_outputs_from_before_the_last_message_into_files(tmp_path):
    srv = FakeModel([[call("bash", 1, command=LONG), call("bash", 2, command="echo short")], [say("one")],
                     [call("bash", 3, command=LATER)], [say("two")], [say("three")]])
    try:
        h, agent = two_messages(tmp_path, srv)
        before = tool_outputs(transcript(h))
        done = agent.trim_outputs()
        after = tool_outputs(transcript(h))
        assert agent.submit("third")[0] == "replied"
    finally:
        srv.close()
    assert done["cut"] == 1 and done["chars"] > 2000
    assert after[0].startswith("[cut by the user to free context; full output: ") and after[0].endswith("]")
    path = after[0].split("full output: ", 1)[1][:-1]
    assert open(path, encoding="utf-8").read() == before[0]       # exactly what the model saw, to read again
    assert after[1:] == before[1:]               # a short output, and the one after the last message, stay
    sent = json.dumps(sent_items(srv.requests[-1]))
    assert "first-output" not in sent and "second-output" in sent
    assert "[harness] the user trimmed the output of 1 earlier command to free context; each says where its full " \
           "output is." in sent
    trims = [e for e in map(json.loads, (h / "log" / "journal.jsonl").read_text().splitlines()) if e["kind"] == "trim"]
    assert len(trims) == 1 and trims[0]["chars"] == done["chars"]


def test_nothing_to_trim_leaves_the_transcript_and_says_nothing_to_the_model(tmp_path):
    srv = FakeModel([[call("bash", 1, command="echo short")], [say("one")], [say("two")]])
    try:
        h, agent = two_messages(tmp_path, srv)
        raw = (h / "transcript.json").read_bytes()
        assert agent.trim_outputs() is None
    finally:
        srv.close()
    assert (h / "transcript.json").read_bytes() == raw and agent.notes == []


def test_a_second_trim_does_not_cut_a_stub_again(tmp_path):
    srv = FakeModel([[call("bash", 1, command=LONG)], [say("one")], [say("two")]])
    try:
        _, agent = two_messages(tmp_path, srv)
        assert agent.trim_outputs()["cut"] == 1
        assert agent.trim_outputs() is None
    finally:
        srv.close()


def interactive(tmp_path):
    d = session.create(tmp_path, interactive=True, overrides={"model": "fake", "context_window": 100000})
    return ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=200))


def test_the_trim_command_says_what_it_freed(isolated_home, tmp_path):
    app = interactive(tmp_path)
    app.command("/trim")
    assert "Nothing to trim" in app.c.file.getvalue()
    app.agent.items = [
        {"role": "user", "content": "look"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
                                                             "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "x" * 30000},
        {"role": "user", "content": "[harness] turn 1 | context 9,000 tokens"},
        {"role": "assistant", "content": "seen"},
        {"role": "user", "content": "and now?"}]
    app.agent.meta["last_context_tokens"] = 9000
    app.command("/trim")
    out = app.c.file.getvalue()
    assert "Trimmed the output of 1 command (context about 9,000 → " in out and "log/outputs" in out
    assert app.context_level() < 0.09                            # the bar shows the estimate before the next call
    assert transcript(app.dir)[2]["content"].startswith("[cut by the user")


def test_an_edit_not_yet_sent_is_kept_when_trimming(tmp_path):
    """/context edits wait for the next message; /trim takes them up first instead of writing over them."""
    srv = FakeModel([[call("bash", 1, command=LONG)], [say("one")], [say("two")]])
    try:
        h, agent = two_messages(tmp_path, srv)
        items = transcript(h)
        items[0]["content"] = items[0]["content"].replace("first", "first, as edited")
        (h / "transcript.json").write_text(json.dumps({"items": items}))        # as the person's editor saves it
        assert agent.trim_outputs()["cut"] == 1
    finally:
        srv.close()
    kept = transcript(h)
    assert "first, as edited" in kept[0]["content"] and kept[2]["content"].startswith("[cut by the user")
