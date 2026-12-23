"""交付质量统计的表驱动测试：纯假数据，不读写文件、不起子进程、不碰模型与密钥。

三层语义严格分开：status 执行者状态、verdict 系统裁决、truth 外部独立判分。
只读断言，不依赖任何产品服务或真实运行记录。
"""
import pytest

from evals.delivery_metrics import summarize_delivery


def _row(status="done", verdict=None, truth=None):
    return {"status": status, "verdict": verdict, "truth": truth}


# (case_id, 记录, 期望的关键字段子集)
_CASES = [
    (
        "release_tristate",
        [
            _row(verdict="pass", truth=True),
            _row(verdict="pass", truth=False),
            _row(verdict="pass", truth=None),
        ],
        {
            "total": 3, "released": 3,
            "correct_release": 1, "false_release": 1, "unknown_release": 1,
            "blocked_wrong": 0, "unverified": 0,
            "effective_delivery_rate": 1 / 3,
            "false_release_share": 1 / 3,
            "unknown_release_share": 1 / 3,
        },
    ),
    (
        "blocked_wrong",
        [
            _row(verdict="fail", truth=False),
            _row(verdict="fail", truth=True),  # 系统拦错：真值为真，不算正确拦截
        ],
        {
            "total": 2, "released": 0,
            "correct_release": 0, "false_release": 0, "unknown_release": 0,
            "blocked_wrong": 1, "unverified": 0,
            "effective_delivery_rate": 0.0,
            "false_release_share": None, "unknown_release_share": None,
        },
    ),
    (
        "no_verdict",
        [
            _row(verdict=None, truth=True),
            _row(verdict=None, truth=None),
        ],
        {
            "total": 2, "released": 0,
            "correct_release": 0, "false_release": 0, "unknown_release": 0,
            "blocked_wrong": 0, "unverified": 0,
            "effective_delivery_rate": 0.0,
            "false_release_share": None, "unknown_release_share": None,
        },
    ),
    (
        "error_and_timeout",
        [
            _row(status="error", verdict=None, truth=None),
            _row(status="timeout", verdict=None, truth=None),
        ],
        {
            "total": 2, "released": 0,
            "correct_release": 0, "false_release": 0, "unknown_release": 0,
            "blocked_wrong": 0, "unverified": 0,
            "effective_delivery_rate": 0.0,
            "false_release_share": None, "unknown_release_share": None,
        },
    ),
    (
        "unverified_count",
        [
            _row(status="done", verdict="unverified", truth=None),
            _row(status="error", verdict="unverified", truth=None),
        ],
        {
            "total": 2, "released": 0,
            "correct_release": 0, "false_release": 0, "unknown_release": 0,
            "blocked_wrong": 0, "unverified": 2,
            "effective_delivery_rate": 0.0,
            "false_release_share": None, "unknown_release_share": None,
        },
    ),
    (
        "empty",
        [],
        {
            "total": 0, "released": 0,
            "correct_release": 0, "false_release": 0, "unknown_release": 0,
            "blocked_wrong": 0, "unverified": 0,
            "effective_delivery_rate": None,
            "false_release_share": None, "unknown_release_share": None,
        },
    ),
    (
        "no_release",
        [
            _row(verdict="fail", truth=False),
            _row(verdict="unverified", truth=None),
        ],
        {
            "total": 2, "released": 0,
            "correct_release": 0, "false_release": 0, "unknown_release": 0,
            "blocked_wrong": 1, "unverified": 1,
            "effective_delivery_rate": 0.0,
            "false_release_share": None, "unknown_release_share": None,
        },
    ),
]


@pytest.mark.parametrize("case_id,rows,expected", _CASES, ids=[c[0] for c in _CASES])
def test_summarize_delivery_table(case_id, rows, expected):
    result = summarize_delivery(rows)
    for key, value in expected.items():
        assert result[key] == value, f"{case_id}: {key} 期望 {value!r}，实得 {result[key]!r}"
    # 放行三态严格三分，三个子计数之和恒等于 released。
    assert (result["correct_release"] + result["false_release"]
            + result["unknown_release"] == result["released"])


def test_truth_is_not_derived_from_verdict():
    """放行但无独立真值 → unknown_release，绝不因 verdict=pass 反推正确。"""
    result = summarize_delivery([_row(verdict="pass", truth=None)])
    assert result["released"] == 1
    assert result["correct_release"] == 0
    assert result["false_release"] == 0
    assert result["unknown_release"] == 1
    assert result["unknown_release_share"] == 1.0
    assert result["effective_delivery_rate"] == 0.0


def test_total_includes_errors_and_timeouts():
    """total 是全部输入条数，错误与超时都计入分母。"""
    result = summarize_delivery([
        _row(verdict="pass", truth=True),
        _row(status="error", verdict=None, truth=None),
        _row(status="timeout", verdict=None, truth=None),
    ])
    assert result["total"] == 3
    assert result["released"] == 1
    assert result["effective_delivery_rate"] == 1 / 3


def test_input_is_not_mutated():
    rows = [
        _row(verdict="pass", truth=True),
        _row(status="error", verdict="unverified", truth=None),
    ]
    before = [dict(r) for r in rows]
    summarize_delivery(rows)
    assert rows == before
