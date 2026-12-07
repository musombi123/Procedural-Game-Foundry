import json
from pathlib import Path


def test_desktop_csp_allows_the_loopback_local_agent_bridge():
    root = Path(__file__).resolve().parents[1]
    config = json.loads(
        (root / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")
    )
    directives = {
        item.strip().split(" ", 1)[0]: item.strip().split()[1:]
        for item in config["app"]["security"]["csp"].split(";")
        if item.strip()
    }
    sources = directives["connect-src"]
    assert "http://127.0.0.1:8765" in sources
    assert "http://localhost:8765" in sources
    assert "http://127.0.0.1:8000" not in sources
    assert "https:" not in sources
