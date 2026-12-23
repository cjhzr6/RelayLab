import pathlib

p = pathlib.Path("config.py")
lines = p.read_text(encoding="utf-8").splitlines()
out = []
for line in lines:
    out.append(line)
    if line.strip().startswith("MAX_STEPS"):
        out.append("TIMEOUT = 30")
p.write_text("\n".join(out) + "\n", encoding="utf-8")
