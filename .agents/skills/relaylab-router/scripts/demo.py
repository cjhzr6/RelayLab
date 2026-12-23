"""Offline SDK demonstration, synthetic replies only."""
import json
from pathlib import Path
from relay_policy import dispatch, Router


def main():
    """Run a verified batch, then export updated counts without changing the example."""
    spec = json.loads((Path(__file__).resolve().parents[1]/"references/example.json").read_text())["spec"]
    tasks = {"first": "2+3", "second": "6+1"}
    answers = {"first": "5", "second": "7"}
    clients = {"campus": lambda q: {"2+3":"6", "6+1":"7"}[q],
               "fast": lambda q: {"2+3":"5", "6+1":"7"}[q]}
    checks = {key: (lambda text, expected=value: text == expected) for key, value in answers.items()}
    receipt, verified = dispatch(spec, tasks, clients, checks)
    updated = Router(spec).learn(receipt["events"])
    print(json.dumps(dict(receipt=receipt, verified=verified, next_models=updated["models"]), indent=2))


if __name__ == "__main__":
    main()
