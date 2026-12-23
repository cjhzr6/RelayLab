"""Local batch policy. Standard library only. Never interprets prompts or opens a network."""
from copy import deepcopy
from functools import lru_cache
import json
import sys


def number(x, integer=False):
    """Reject coercion, non-finite, negative and implausibly large units."""
    if type(x) not in ((int,) if integer else (int, float)) or not 0 <= x <= 10**12:
        raise ValueError("invalid non-negative resource")
    return x


def alias(x):
    """Identifiers are opaque, not commands or URLs."""
    if not isinstance(x, str) or not 1 <= len(x) <= 96 or not x.isprintable():
        raise ValueError("bad alias")
    return x


def probability(counts):
    """Beta(1,1) posterior mean. Missing conditional evidence disables that action."""
    if not isinstance(counts, list) or len(counts) != 2:
        raise ValueError("use [accepted, observed]")
    k, n = (number(x, True) for x in counts)
    if k > n:
        raise ValueError("accepted exceeds observed")
    return (k+1)/(n+2) if n else None


class Router:
    """Exact finite-horizon Bellman recursion for fixed estimates and task order."""

    def __init__(self, spec, *, state_limit=60000):
        self.spec = deepcopy(spec)
        self.tasks = self.spec["tasks"]
        self.models = self.spec["models"]
        if not isinstance(self.tasks, list) or not 1 <= len(self.tasks) <= 48:
            raise ValueError("split into batches of 1..48 tasks")
        if not isinstance(self.models, dict) or len(self.models) > 16:
            raise ValueError("use at most 16 models")
        self.setup = number(spec["setup"])
        self.slots = number(spec["calls"], True)
        self.cap = number(spec["budget"], True)
        self.cash_weight = number(spec["cash_weight"])
        self.time_weight = number(spec["time_weight"])
        if self.slots > 2*len(self.tasks):
            raise ValueError("at most two calls per task")
        self.costs = {}
        self.probs = {}
        dependence = spec.get("dependence", "observed")
        if dependence not in ("observed", "worst"):
            raise ValueError("unsupported dependence mode")
        if dependence == "worst" and spec.get("aligned") is not True:
            raise ValueError("worst mode requires aligned first-attempt populations")
        for a, model in self.models.items():
            alias(a)
            cap = number(model["cap"], True)
            cash = number(model["cash"])
            if cash > cap:
                raise ValueError("expected cash exceeds reservation")
            self.costs[a] = (cap, self.cash_weight*cash+self.time_weight*number(model["seconds"]))
            for family, stats in model["stats"].items():
                alias(family)
                self.probs[family, a, None] = probability(stats["first"])
                for previous, counts in stats.get("after", {}).items():
                    if previous not in self.models or previous == a:
                        raise ValueError("invalid preceding model")
                    self.probs[family, a, previous] = probability(counts)
        if dependence == "worst":
            # Model outputs to an identical task are potential outcomes. Given only
            # marginals, nested success sets attain every pair's lower bound at once.
            for b in self.models:
                for family in self.models[b]["stats"]:
                    pb = self.probs[family, b, None]
                    for a in self.models:
                        pa = self.probs.get((family, a, None))
                        if a != b:
                            self.probs[family, b, a] = (None if pa is None or pb is None else
                                                       max(0.0, (pb-pa)/(1-pa)))
        seen = set()
        for task in self.tasks:
            key = alias(task["id"])
            alias(task["family"])
            number(task["host"])
            if key in seen:
                raise ValueError("duplicate task")
            seen.add(key)
            allow = task.get("allow", [])
            if not isinstance(allow, list) or any(a not in self.models for a in allow):
                raise ValueError("bad approval scope")
            if type(task.get("verified", False)) is not bool:
                raise ValueError("expected verified flag")
        self.visits = 0
        self.limit = number(state_limit, True)
        self.value = lru_cache(maxsize=None)(self._solve)
        self.start = (0, self.slots, self.cap, False, None)
        self.value(*self.start)

    def _solve(self, i, slots, cash, pending, previous):
        """Value plus next action. Host has no implicit provider credentials."""
        self.visits += 1
        if self.visits > self.limit:
            raise ValueError("state limit reached: reduce batch, candidates or budget precision")
        if i == len(self.tasks):
            return 0, None
        task = self.tasks[i]
        rest = self.value(i+1, slots, cash, True, None)[0]
        best = (task["host"]+(0 if pending else self.setup)+rest, None)
        if not slots or not task.get("verified"):
            return best
        for a in sorted(set(task.get("allow", []))):
            reserve, loss = self.costs[a]
            prob = self.probs.get((task["family"], a, previous))
            if reserve > cash or prob is None or a == previous:
                continue
            left = slots-1, cash-reserve
            success = self.value(i+1, *left, pending, None)[0]
            if previous is None:
                failure = self.value(i, *left, pending, a)[0]
            else:
                failure = task["host"]+(0 if pending else self.setup)+self.value(i+1, *left, True, None)[0]
            score = loss + prob*success + (1-prob)*failure
            if score < best[0]:
                best = score, a
        return best

    def execute(self, invoke):
        """Invoke trusted callbacks only. Unknown status stops external work for this batch."""
        i, slots, cash, pending, previous = self.start
        events, unresolved, accepted = [], [], []
        stopped = False
        while i < len(self.tasks):
            task = self.tasks[i]["id"]
            _, arm = self.value(i, slots, cash, pending, previous)
            ok = False
            if arm is not None:
                slots -= 1
                cash -= self.costs[arm][0]
                try:
                    ok = invoke(task, arm)
                except Exception:
                    ok = None
                if type(ok) is not bool:
                    ok = None
                events.append(dict(task=task, model=arm, after=previous, passed=ok))
                if ok is None:
                    unresolved.extend(t["id"] for t in self.tasks[i:])
                    stopped = True
                    break
                if ok:
                    accepted.append(task)
                elif previous is None:
                    previous = arm
                    continue
            if arm is None or not ok:
                unresolved.append(task)
                pending = True
            previous = None
            i += 1
        return dict(accepted=accepted, host=unresolved, stopped=stopped, events=events,
                    reserved=self.cap-cash, expected_loss=self.value(*self.start)[0])

    def preview(self, history):
        """Replay explicit local observations, returning the next permitted request."""
        if not isinstance(history, list):
            raise ValueError("events must be an array")
        offset = 0
        next_request = []

        def replay(task, model):
            nonlocal offset
            if offset == len(history):
                next_request.append(dict(task=task, model=model))
                return None
            item = history[offset]
            if (item["task"], item["model"]) != (task, model):
                raise ValueError("event does not match policy")
            verdict = item["passed"]
            if verdict is not None and type(verdict) is not bool:
                raise ValueError("invalid event verdict")
            offset += 1
            return verdict

        report = self.execute(replay)
        if len(report["events"]) != offset+len(next_request) or offset != len(history):
            raise ValueError("stale or invalid events")
        if next_request:
            return dict(next=next_request[0], expected_loss=report["expected_loss"],
                        maximum_reserved_if_sent=report["reserved"])
        return report

    def learn(self, events):
        """Return updated configuration for the next batch. Apply a complete receipt once."""
        if self.spec.get("dependence") == "worst":
            raise ValueError("recalibrate worst mode on aligned samples")
        report = self.preview(events)
        if "next" in report or report["events"] != events:
            raise ValueError("expected a complete matching trace")
        updated = deepcopy(self.spec)
        families = {t["id"]: t["family"] for t in self.tasks}
        for event in events:
            if event["passed"] is None:
                continue
            stats = updated["models"][event["model"]]["stats"][families[event["task"]]]
            prev = event["after"]
            counts = stats["first"] if prev is None else stats["after"][prev]
            counts[0] += int(event["passed"])
            counts[1] += 1
        return updated


def dispatch(spec, jobs, clients, checks):
    """Run approved requests using existing clients and host-owned verification callbacks.

    Callers own redaction, endpoint trust, hard transport limits, cash holds and logs.
    No returned text is forwarded to another model. Callbacks never receive secrets here.
    """
    engine = Router(spec)
    answers = {}
    for task in spec["tasks"]:
        if task.get("verified") and task.get("allow"):
            if not callable(checks.get(task["id"])) or not isinstance(jobs.get(task["id"]), str):
                raise ValueError("missing verifier or approved input")
            if any(not callable(clients.get(a)) for a in task["allow"]):
                raise ValueError("missing client")

    def invoke(task, arm):
        candidate = clients[arm](jobs[task])
        if not isinstance(candidate, str) or not candidate.strip():
            return None
        ok = checks[task](candidate)
        if ok is True:
            answers[task] = candidate
        return ok

    result = engine.execute(invoke)
    return result, answers


def main():
    """Read one JSON object from stdin, never pick up endpoint settings from the prompt."""
    data = json.load(sys.stdin.buffer)
    router = Router(data["spec"])
    print(json.dumps(router.preview(data.get("events", [])), allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        sys.exit("Invalid policy, state limit or stale events. Do not dispatch.")
