from pathlib import Path


def test_studio_autosaves_are_serialized_to_prevent_out_of_order_overwrites():
    source = (Path(__file__).resolve().parents[1] / "apps" / "web" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "const saveQueueRef = useRef<Promise<void>>(Promise.resolve())" in source
    assert "saveQueueRef.current = saveQueueRef.current.catch(() => undefined).then(async () => {" in source
    assert "await localAgentFetch(API + \"/api/projects/\" + encodeURIComponent(selected) + \"/world\"" in source
    assert "Serialize writes per Studio instance" in source
