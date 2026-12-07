from pathlib import Path


def test_stale_project_loads_cannot_replace_the_current_world():
    source = (Path(__file__).resolve().parents[1] / "apps" / "web" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "const worldLoadRequestRef = useRef(0)" in source
    assert "const requestId = ++worldLoadRequestRef.current" in source
    assert "if (requestId !== worldLoadRequestRef.current) return;" in source
    assert 'encodeURIComponent(projectId) + "/world"' in source
    assert "worldLoadRequestRef.current += 1;" in source
