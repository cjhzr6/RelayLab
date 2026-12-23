import pathlib
pathlib.Path("io_utils.py").write_text(
    "from config import DEFAULT_MODEL, MAX_STEPS\n\n\ndef load_cfg():\n    return {\"steps\": MAX_STEPS, \"model\": DEFAULT_MODEL}\n",
    encoding="utf-8")
pathlib.Path("text_utils.py").write_text(
    "def divide(a, b):\n    return a / b\n\n\ndef greet(name):\n    return f\"hello {name}\"\n",
    encoding="utf-8")
pathlib.Path("main.py").write_text(
    "from io_utils import load_cfg\nfrom text_utils import greet\n\nprint(greet(\"world\"))\nprint(load_cfg())\n",
    encoding="utf-8")
