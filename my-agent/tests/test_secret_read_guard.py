"""密钥文件读取拦截的单元测试：只查拦截判定，不联网、不真跑外部命令。"""
import system_tools


def test_type_env_is_blocked():
    """type C:\\x\\.env → 拦截，code=dangerous_command。"""
    r = system_tools.run_command("type C:\\x\\.env")
    assert r.ok is False
    assert r.code == "dangerous_command"


def test_cat_env_is_blocked():
    """cat .env → 拦截。"""
    r = system_tools.run_command("cat .env")
    assert r.ok is False
    assert r.code == "dangerous_command"


def test_normal_pytest_command_is_not_blocked(monkeypatch):
    """python -m pytest -q 不含 .env，不应被拦截；打桩 spawn_process 避免真跑。"""
    monkeypatch.setattr(system_tools.runtime, "spawn_process",
                        lambda *a, **k: (0, "ok", ""))
    r = system_tools.run_command("python -m pytest -q")
    assert r.ok is True
    assert r.code != "dangerous_command"
