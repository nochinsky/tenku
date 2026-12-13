"""context_management "auto": near the context limit the framework cuts the output of all but the last 10 commands
(each kept whole in a file), and if that leaves it over 60% the reasoning from before the person's latest message.
It never summarizes, and it does nothing unless that frees a worthwhile share of the window."""
from __future__ import annotations

import io
import json

from prompt_toolkit.output import DummyOutput
from rich.console import Console

from fakes import FakeModel, call, load_runtime, make_session, say, sent_items, tool_outputs, transcript
from tenku import export, session, ui

# The fake server reports 1,000 + k prompt tokens for request k: with a window of 1,200 every request is over 80%.
WINDOW = 1200


def command(n: int) -> str:
    return f"python3 -c \"print('out{n}-' * 300)\""


def journal(h):
    return [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]


def test_near_the_limit_the_output_of_all_but_the_last_ten_commands_is_cut(tmp_path):
    srv = FakeModel([[call("bash", n, command=command(n)) for n in range(15)], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, context_window=WINDOW)
        agent = load_runtime(h).Agent(h)
        agent.start()
        seen: list = []
        agent.observer = lambda kind, data: seen.append((kind, data))
        assert agent.submit("go")[0] == "replied"
    finally:
        srv.close()
    after = tool_outputs(transcript(h))
    assert len(after) == 15
    for out in after[:5]:
        assert out.startswith("[cut by the framework to free context; full output: ") and out.endswith("]")
    path = after[0].split("full output: ", 1)[1][:-1]
    assert "out0-out0-" in open(path, encoding="utf-8").read()     # kept whole, to read again
    assert all("out" in out and not out.startswith("[cut") for out in after[5:])
    sent = json.dumps(sent_items(srv.requests[1]))
    assert "out0-out0-" not in sent and "out14-out14-" in sent
    assert "[harness] the context was 83% full, so the framework cut the output of 5 earlier commands (all but your " \
           "last 10); each says where its full output is." in sent
    assert "removed your reasoning" not in sent
    done = [e for e in journal(h) if e["kind"] == "context_managed"]
    assert len(done) == 1 and done[0]["cut"] == 5 and done[0]["reasoning_dropped"] == 0
    assert [d for k, d in seen if k == "context_managed"][0]["cut"] == 5


def test_off_leaves_the_context_alone(tmp_path):
    srv = FakeModel([[call("bash", n, command=command(n)) for n in range(15)], [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, context_window=WINDOW, context_management="off")
        agent = load_runtime(h).Agent(h)
        agent.start()
        assert agent.submit("go")[0] == "replied"
    finally:
        srv.close()
    assert not any(out.startswith("[cut") for out in tool_outputs(transcript(h)))
    assert not [e for e in journal(h) if e["kind"] == "context_managed"]


def agent_with(tmp_path, items, **config):
    srv = FakeModel([])
    srv.close()
    h = make_session(tmp_path, srv.url, **{"context_window": WINDOW, **config})
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.items = items
    agent.meta["last_context_tokens"] = 1000
    return h, agent


def bash_call(i: str) -> dict:
    return {"role": "assistant", "content": "", "reasoning_content": f"thinking about step {i}. " * 40,
            "tool_calls": [{"id": i, "type": "function", "function": {"name": "bash", "arguments": "{}"}}]}


def test_reasoning_from_before_the_latest_message_goes_only_when_cutting_output_is_not_enough(tmp_path):
    items = [{"role": "user", "content": "first task"}, bash_call("a"), {"role": "tool", "tool_call_id": "a",
                                                                         "content": "ok"},
             {"role": "assistant", "content": "first done", "reasoning_content": "wrapping up. " * 40},
             {"role": "user", "content": "[harness] turn 2 | context 1,000 tokens"},
             {"role": "user", "content": "second task"}, bash_call("b"),
             {"role": "tool", "tool_call_id": "b", "content": "ok"}]
    h, agent = agent_with(tmp_path, items)
    done = agent.manage_context()
    assert done["cut"] == 0 and done["reasoning_dropped"] == 2
    kept = transcript(h)
    assert not any("reasoning_content" in it for it in kept[:5])
    assert kept[6]["reasoning_content"].startswith("thinking about step b")   # the current task's reasoning stays
    assert agent.notes == ["[harness] the context was 83% full, so the framework removed your reasoning from before "
                           "the user's latest message."]


def long_session(first_outputs: int) -> list:
    """Two tasks; the first four of 14 command outputs are *first_outputs* characters long, the rest 1,800."""
    items = [{"role": "user", "content": "first task"}]
    for n in range(14):
        size = first_outputs if n < 4 else 1800
        items += [bash_call(f"c{n}"), {"role": "tool", "tool_call_id": f"c{n}", "content": ("x" * size)}]
    return items + [{"role": "user", "content": "second task"}]


def test_when_cutting_output_gets_well_under_the_limit_the_reasoning_stays(tmp_path):
    h, agent = agent_with(tmp_path, long_session(first_outputs=60_000))
    done = agent.manage_context()
    assert done["cut"] == 4 and done["reasoning_dropped"] == 0
    assert done["tokens_after_est"] < 0.6 * WINDOW
    assert all("reasoning_content" in it for it in transcript(h) if it.get("tool_calls"))


def test_a_cut_that_would_leave_the_context_nearly_full_also_drops_earlier_reasoning(tmp_path):
    """Only just under 80%, the next cut would come a few turns later, and each cut has the server read it all again."""
    h, agent = agent_with(tmp_path, long_session(first_outputs=1800))
    done = agent.manage_context()
    assert done["cut"] == 4 and done["reasoning_dropped"] == 14
    assert not any("reasoning_content" in it for it in transcript(h) if it.get("tool_calls"))
    assert agent.notes[0].endswith("It also removed your reasoning from before the user's latest message.")


def test_nothing_is_done_for_a_small_gain(tmp_path):
    """Cutting one output at a time would have a local server read the prompt again after every command."""
    items = [{"role": "user", "content": "task " + "details " * 3000}]
    for n in range(11):
        items += [bash_call(f"c{n}"), {"role": "tool", "tool_call_id": f"c{n}", "content": "x" * 500}]
    h, agent = agent_with(tmp_path, items)
    assert agent.manage_context() is None
    assert agent.items == items and agent.notes == [] and not (h / "transcript.json").exists()
    assert not list((h / "log" / "outputs").glob("cut_*"))


def test_under_the_threshold_nothing_happens(tmp_path):
    items = [{"role": "user", "content": "task"}]
    for n in range(14):
        items += [bash_call(f"c{n}"), {"role": "tool", "tool_call_id": f"c{n}", "content": f"out{n}-" * 300}]
    _, agent = agent_with(tmp_path, items, context_window=2000)
    assert agent.manage_context() is None


def test_the_person_sees_what_was_freed(isolated_home, tmp_path):
    d = session.create(tmp_path, interactive=True, overrides={"model": "fake", "context_window": WINDOW})
    app = ui.Interactive(d, tmp_path, pt_output=DummyOutput(), console=Console(file=io.StringIO(), width=200))
    app.agent.items = [{"role": "user", "content": "task"}]
    for n in range(14):
        app.agent.items += [bash_call(f"c{n}"), {"role": "tool", "tool_call_id": f"c{n}", "content": f"o{n}-" * 300}]
    app.agent.meta["last_context_tokens"] = 1000
    app.agent.observer = app.observe
    done = app.agent.manage_context()
    out = app.c.file.getvalue()
    assert "Tenku freed context · cut the output of 4 older commands · 1.0K → ≈" in out
    assert app.context_level() == done["tokens_after_est"] / WINDOW            # the bar moves before the next call
    entries = [e for e in export._timeline(d) if e["kind"] == "freed"]
    assert entries and entries[0]["cut"] == 4                                    # shown again on /resume and export
    events = io.StringIO()
    ui.JsonEvents(events)("context_managed", done)
    assert json.loads(events.getvalue())["type"] == "context_freed"
