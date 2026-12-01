"""Guard: every setting must be documented in .env.example."""

from pathlib import Path

from app.config import Settings


def test_env_example_lists_every_setting():
    text = (Path(__file__).parent.parent / ".env.example").read_text()
    keys = {
        line.split("=", 1)[0].strip()
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    missing = {name.upper() for name in Settings.model_fields} - keys
    assert not missing, f"add these to .env.example: {sorted(missing)}"
