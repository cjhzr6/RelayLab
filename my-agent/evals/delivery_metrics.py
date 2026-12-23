"""离线交付质量统计：纯函数，不读写文件、不导入产品服务、不修改输入。

三层口径严格分开，绝不互相推导：
- status 是执行者自报的执行状态，只有字面 "done" 算完成；
- verdict 是系统裁决，取 "pass" / "fail" / "unverified" / None；
- truth 是外部独立判分，取 True / False / None，禁止由 verdict 反推。

只有 status=done 且 verdict=pass 才算放行；放行之后再按 truth 严格三分。
无 verdict 的旧臂由上游 C3 在调用前排除，本模块不做任何猜测。
"""


def summarize_delivery(rows):
    """汇总一批交付记录的放行质量指标。

    ``rows`` 为字典序列，逐条读取 status / verdict / truth 三个字段，
    不修改传入对象。分母为零的比率返回 None，其余返回未舍入的浮点数。
    """
    total = len(rows)
    released = correct = false = unknown = 0
    blocked_wrong = unverified = 0

    for row in rows:
        status = row.get("status")
        verdict = row.get("verdict")
        truth = row.get("truth")

        # unverified 只看系统裁决，与执行者状态无关。
        if verdict == "unverified":
            unverified += 1

        if status == "done" and verdict == "pass":
            released += 1
            # 严格按独立真值三分：只有字面 True / False 落入对应桶，
            # 其余（含 None）记入未知，绝不因 verdict=pass 就当成正确。
            if truth is True:
                correct += 1
            elif truth is False:
                false += 1
            else:
                unknown += 1
        elif status == "done" and verdict == "fail" and truth is False:
            # 正确拦截：执行者称完成、系统拦下，且独立真值确认确实错误。
            blocked_wrong += 1

    return {
        "total": total,
        "released": released,
        "correct_release": correct,
        "false_release": false,
        "unknown_release": unknown,
        "blocked_wrong": blocked_wrong,
        "unverified": unverified,
        "effective_delivery_rate": correct / total if total else None,
        "false_release_share": false / released if released else None,
        "unknown_release_share": unknown / released if released else None,
    }
