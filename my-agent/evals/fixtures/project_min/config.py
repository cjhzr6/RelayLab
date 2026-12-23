"""最小项目配置（评测夹具，供单文件编辑类任务使用）。"""
MAX_STEPS = 24
DEFAULT_MODEL = "deepseek-flash"


def describe():
    return f"steps={MAX_STEPS} model={DEFAULT_MODEL}"
