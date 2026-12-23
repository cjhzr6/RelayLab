"""Run two isolated subscription controls. No API credentials or worker results."""
import json
import os
import subprocess
import tempfile
import time

from .paired_cases import TASKS
from optimizer.personal import HOME

OUT = HOME / "s17"


def run(role, indices=None, *, specs=TASKS, out=OUT):
    """One batched response per role, without tools."""
    out.mkdir(exist_ok=True, parents=True)
    dest = out / (role + ".json")
    if dest.exists():
        return
    request = ("Give one brief strategy hint per task in English (<=30 words), no answers, "
               "no SQL code or exact test inputs." if role == "hint" else
               "Solve each task. Values must be raw answers as strings, including serialized arrays.")
    tasks = {i: specs[i] for i in (range(len(specs)) if indices is None else indices)}
    if not tasks:
        return
    keys = "0 to 7" if indices is None and len(specs) == 8 else ", ".join(map(str, tasks))
    prompt = ("Do not call tools, read files, use memory or delegate. " + request +
              " Return ONLY a JSON object with keys " + keys +
              ", all values strings. Task output constraints apply inside each string.\n" +
              json.dumps(tasks))
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "PATH", "USERPROFILE", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA",
        "COMSPEC", "HOMEPATH", "HOMEDRIVE", "PATHEXT", "PROGRAMFILES", "USERNAME"}}
    start = time.monotonic()
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.run(["codex", "exec", "--ephemeral", "--no-subagents",
                               "--skip-git-repo-check", "-s", "read-only", "--json", "-"],
                              cwd=cwd, env=env, input=prompt.encode(), capture_output=True, timeout=240)
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith(b"{")]
    items = [e["item"] for e in events if e["type"] == "item.completed"]
    if proc.returncode or not items or any(x["type"] not in ("agent_message", "reasoning") for x in items):
        print("unavailable", proc.returncode, [x["type"] for x in items],
              [e["type"] for e in events][-5:])
        return
    answers = json.loads(items[-1]["text"])
    assert set(answers) == set(map(str, tasks)) and all(type(v) is str for v in answers.values())
    usage = next(e["usage"] for e in events if e["type"] == "turn.completed")
    dest.write_text(json.dumps(dict(answers=answers, usage=usage,
                                    seconds=round(time.monotonic()-start, 2))), encoding="utf8")
    print(role, usage, flush=True)


if __name__ == "__main__":
    run("hint")
    run("direct")
