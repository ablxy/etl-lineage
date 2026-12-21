"""Create local configuration once. Never print generated credentials."""

import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]
for name in ("application", "projects"):
    path = root / "config" / f"{name}.yaml"
    if not path.exists():
        path.write_bytes(path.with_suffix(".example.yaml").read_bytes())
env = root / ".env"
if not env.exists():
    env.touch(mode=0o600, exist_ok=False)
    env.write_text(f"NEO4J_PASSWORD={secrets.token_hex(24)}\n")
