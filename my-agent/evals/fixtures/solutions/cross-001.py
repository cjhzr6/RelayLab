import sessions
sessions.ROOT = __import__("os").path.join(__import__("os").getcwd(), ".sessions")
sessions.ensure("sub")
sessions.send_to("sub", "评测：请检查 tests 目录", "eval")
