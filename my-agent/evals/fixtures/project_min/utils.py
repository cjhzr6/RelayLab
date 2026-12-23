from config import DEFAULT_MODEL, MAX_STEPS


def load_cfg():
    return {"steps": MAX_STEPS, "model": DEFAULT_MODEL}


def divide(a, b):
    return a / b


def greet(name):
    return f"hello {name}"
