"""Check the Python oracle using independently written SQL on every fixture."""
from io import StringIO
import sqlite3
import pytest

from evals.sql_tasks import fixtures, evaluate, judge, TASKS
from evals.sql_compare import compare, extend, FIXED, SECOND
from evals.sql_summary import summarize

CALENDAR = "WITH RECURSIVE days(d) AS (SELECT 1 UNION ALL SELECT d+1 FROM days WHERE d<31)"
NET = "CASE status WHEN 'paid' THEN cents WHEN 'refund' THEN -cents ELSE 0 END"
SOLUTIONS = {
    "E1": "select id,cents from orders where status='paid' and cents>=1000 order by cents desc,id",
    "E2": "select day,count(*),sum(cents) from orders where status='paid' group by day order by day",
    "E3": "select id from users except select user_id from orders where status='paid' order by 1",
    "M1": f"select u.id,sum({NET}) from users u left join orders on user_id=u.id group by u.id order by 2 desc,1",
    "M2": """select user_id,id,cents from orders a where status='paid' and not exists(
        select 1 from orders b where b.user_id=a.user_id and b.status='paid'
        and (b.day,b.id)>(a.day,a.id)) order by 1""",
    "M3": """select user_id,min(day) from orders a where status='paid' and day>(
        select min(day) from orders b where b.user_id=a.user_id and b.status='paid')
        group by user_id order by 1""",
    "H1": """with distinct_days as (select distinct user_id u,day d from orders where status='paid'),
        seq as (select u,d,d-row_number() over(partition by u order by d) g from distinct_days),
        runs as (select u,count(*) n,min(d) s from seq group by u,g)
        select u,n,s from (select *,row_number() over(partition by u order by n desc,s) r from runs)
        where r=1 order by u""",
    "H2": CALENDAR + f""" select d, sum({NET}) from days left join orders on day between d-2 and d
        group by d order by 2 desc,d limit 1""",
    "H3": CALENDAR + f""", pay as (select user_id u,min(day) a from orders where status='paid'
        group by user_id) select u,(select min(d) from days where d>a and
        (select sum({NET}) from orders where user_id=u and day<=d)<=0) from pay order by u""",
}


@pytest.mark.parametrize("task", TASKS)
def test_oracle(task):
    public, hidden = fixtures()
    assert len(hidden) == 15
    assert judge(task, SOLUTIONS[task], public+hidden) == "pass"


@pytest.mark.parametrize("query", ["delete from users", "select * from sqlite_master",
                                   "select load_extension('not_allowed')", "select 1; select 2",
                                   "with recursive x(n) as (select 1 union all select n+1 from x) select sum(n) from x"])
def test_limits(query):
    with pytest.raises((sqlite3.Error, ValueError)):
        evaluate(query, fixtures()[0][0])


def test_matched_requests_reused():
    calls = []

    def send(model, prompt):
        task = next(t for t in TASKS if TASKS[t] in prompt)
        calls.append((model, task))
        return dict(sql=SOLUTIONS[task], finish="stop", tokens=100, seconds=1)

    rows = compare(send, StringIO())
    assert len(rows) == 18 and all(r["correct"] for r in rows)
    assert len(calls) == 9 and all(m == FIXED for m, _ in calls)
    assert sum(a["shared"] for r in rows for a in r["attempts"]) == 9


def test_unseen_data_detects_wrong_release():
    public, hidden = fixtures()
    q = "select 3 union all select 4"
    assert judge("E3", q, public) == "pass"
    assert judge("E3", q, hidden) != "pass"


def test_fixed_control_only_adds_missing_calls():
    calls = []

    def send(model, prompt):
        task = next(t for t in TASKS if TASKS[t] in prompt)
        calls.append((task, model))
        # Push the router away from the first model by reporting expensive outputs.
        return dict(sql=SOLUTIONS[task], finish="stop", tokens=500, seconds=1)

    pairs = compare(send, StringIO())
    prefix = pairs[:7]
    resumed = []
    def resume_send(model, prompt):
        resumed.append((model, prompt))
        task = next(t for t in TASKS if TASKS[t] in prompt)
        return dict(sql=SOLUTIONS[task], finish="stop", tokens=500, seconds=1)
    assert extend(resume_send, prefix, StringIO(), secondary=False) == pairs
    assert len(resumed) == sum(not a["shared"] for row in pairs[7:] for a in row["attempts"])
    count = len(calls)
    triples = extend(send, pairs, StringIO())
    report = summarize(triples)
    assert all(m == SECOND for _, m in calls[count:])
    assert len(calls) == len(set(calls)) == report["physical_calls"]
    assert len(calls) < 27
    assert report["results"]["v4"]["all"]["correct"] == 9
    assert report["results"]["auto"]["all"]["tokens"] == 4500
    with pytest.raises(ValueError):
        summarize(triples[:-1])


def test_limits_and_truncation_are_scored():
    def send(model, prompt):
        task = next(t for t in TASKS if TASKS[t] in prompt)
        if task == "M2":
            return dict(sql="", finish="length", tokens=900, seconds=1)
        if task == "E3":
            return dict(sql="select 3 union all select 4", finish="stop", tokens=100, seconds=1)
        return dict(sql=SOLUTIONS[task], finish="stop", tokens=100, seconds=1)

    data = summarize(compare(send, StringIO()))["results"]["fixed"]["all"]
    assert data["correct"] == 7 and data["false_release"] == data["truncated"] == 1
