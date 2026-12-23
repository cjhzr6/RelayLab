"""Frozen Python utility tasks. Only explicit contracts and optional design hints leave the host."""
TASKS = {
    "pairs": (
        "pairs(rows): one-pass iterable of pairs of outcomes, each True, False or invalid (including integers). Return tuple counts both true, left only, right only, both false, invalid. Any non-bool makes whole pair invalid.",
        "Start with counts=[0]*5. Use type(x) is bool, then index by 2*(not left)+(not right), or 4 if invalid."),
    "usage": (
        "usage(rows): iterable of (job_id string, cumulative_tokens) snapshots. Return total across jobs using only LAST snapshot per job. Return None if any final value is not a nonnegative plain int (bool invalid). Empty gives 0.",
        "First keep last snapshots with latest=dict(rows). Validate only latest.values() before summing."),
    "fresh": (
        "fresh(rows): one-pass iterable of (task string, revision string, verdict string). Return set of tasks whose latest revision has pass and no fail and no unknown verdict. Revision order follows stream, not lexical. Any change of revision resets history even a return to a previous revision. Any verdict other than pass blocks within the revision.",
        "Keep per-task (revision, all_pass) and reset all_pass to True on revision change before folding in verdict == 'pass'."),
    "interval": (
        "interval(k,n): Wilson binomial 95% endpoints as tuple with z=1.96, None for n=0,k=0. Raise ValueError unless both arguments are plain ints and 0<=k<=n. Ensure endpoints in [0,1] and exact 0 for k=0, exact 1 for k=n (n>0).",
        "Validate types via type(x) is int. Use center=(k+z*z/2)/(n+z*z), delta=z*(k*(n-k)/n+z*z/4)**0.5/(n+z*z). Override boundary endpoints explicitly."),
}


def prompt(name, arm):
    """The second arm receives a Codex design hint, never the private tests."""
    spec, hint = TASKS[name]
    return ("Write one short pure Python 3 function. Return raw Python only, no fences, "
            "no imports, no I/O, no examples. " + spec +
            (" Design hint: " + hint if arm == "guided" else ""))
