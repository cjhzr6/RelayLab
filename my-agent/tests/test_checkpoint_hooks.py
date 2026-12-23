"""Check recovery cadence and order replay without paid calls."""
import json
import shutil

from checkpoint_review import hook, ROOT
from evals.route_audit import summarize


def test_recovery(tmp_path):
    """No prompt retention. Recover immediately after compact, evidence change or error."""
    docs, state = tmp_path / "docs", tmp_path / "state"
    docs.mkdir()
    for path in (ROOT / "docs").iterdir():
        if path.suffix in (".md", ".json"):
            shutil.copyfile(path, docs / path.name)
    event = dict(session_id="a", hook_event_name="UserPromptSubmit", prompt="private text")
    assert hook(event, docs, state, 0)
    assert not hook(event, docs, state, 1799)
    assert hook(event, docs, state, 1800)
    assert hook(dict(event, hook_event_name="SessionStart", source="compact"), docs, state, 1801)
    assert hook(dict(event, session_id="b"), docs, state, 1802)
    (docs / "brief.md").write_text("private text", encoding="utf8")
    result = hook(event, docs, state, 1803)
    assert result and "private text" not in str(result)
    assert all("private text" not in f.read_text() for f in state.iterdir())
    (docs / "s17-results.json").write_text("{}", encoding="utf8")
    assert "失败" in str(hook(event, docs, state, 1804))


def test_reorder():
    """Original versus reversed order can change provider without increasing wins."""
    data = json.loads((ROOT / "docs/s17-results.json").read_text(encoding="utf8"))
    stats = summarize(data["receipts"], [list(range(8)), list(reversed(range(8)))])
    assert stats["success_histogram"] == {2: 2}
    assert stats["q_calls_histogram"][0] == 1
