# Local integration

From this skill folder, use Python 3.10+ and no external dependencies.

```powershell
Get-Content references/example.json -Raw | python -B scripts/relay_policy.py
python -B scripts/demo.py
```

The input is one JSON object containing spec and events. Keep credentials, prompts and endpoints outside it. A response with next names a single permitted action, never a dispatch receipt. Append a matching event such as {"task":"first","model":"campus","passed":false} and rerun from the same spec. Keep a separate durable receipt ledger to avoid duplicate sends. A response with host instead of next is final. Invalid input or a nonzero exit means stop.

## Configuration

- setup is the additional cost of one host batch. If a host turn is already paid for, use only incremental setup, possibly zero. Each task has a host marginal cost in the same proxy units. These values are not subscription balances.
- calls is the total external call cap, 0 through twice the task count. budget and each cap are nonnegative integers in one common money unit, e.g. microdollars. cap must cover the worst possible request, cash is expected cost in that unit. Each call conservatively consumes its full cap. Model loss is cash_weight times cash plus time_weight times seconds, in proxy units. A real payment ledger must reserve before dispatch. Expected seconds do not enforce timeouts.
- models maps up to 16 local aliases to costs and stats. Each stats key is a task family. first is [verified passes, observed attempts]. after maps the failed first alias to [successful repairs, repair attempts] on that same family. Count only trusted labels for that exact provider, model version, prompting and check. Missing or zero observations make the action unavailable. Seed using actual past work or an explicitly authorized calibration. Replace stats after a provider change.
- tasks contains 1–48 items with unique id, family, host, verified and allow. verified means an independent verifier is available and approved for this task. The allow list grants no new permission. Missing checks, scopes or evidence imply host only. Split infeasible large state spaces into smaller batches, accounting separately for each host setup.
- Events must be recorded in sequence. Use true only on independent pass, false on definite failure and null if unknown. A null stops the batch without further external calls. Failure may permit one different model. No self-approval.

## SDK

The demo is a complete local example with deterministic clients and checks. Set dependence to observed (default) to use audited conditional counts. For a sensitivity run only, set dependence to worst and aligned to true when all first-attempt rates were measured on a common population with the same prompt and validator. This uses the minimum possible conditional repair probability given the smoothed marginals. It does not correct sampling error. Do not use worst mode for feedback prompts, correlated batches or selective, non-comparable histories. It requires fresh paired calibration instead of learn.

Add this folder's scripts directory to your Python import path. Use preconfigured client functions accepting one sanitized string and returning text. They must enforce authorization, timeout, usage accounting and paid caps. Provide trusted checks keyed by task ID. Only the accepted answers are returned separately. No callback can authorize a new endpoint.

```python
from relay_policy import Router, dispatch

def process(spec, approved_inputs, clients, checks):
    receipt, accepted = dispatch(spec, approved_inputs, clients, checks)
    return receipt, accepted
```

After independently auditing every verdict and checking for duplicate batch IDs in your own ledger, use Router(spec).learn(receipt["events"]) once to obtain an updated spec in memory. The host supplies new tasks and a fresh remaining budget. Skip learning on disputed verdicts. The script stores no credentials or histories and does not sign into subscription accounts.
