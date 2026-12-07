from pathlib import Path


def test_studio_autosaves_are_serialized_to_prevent_out_of_order_overwrites():
    source = (Path(__file__).resolve().parents[1] / "apps" / "web" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "const saveQueueRef = useRef<Promise<void>>(Promise.resolve())" in source
    assert "async function saveWorldSnapshot(projectId: string, snapshot: WorldDocument)" in source
    assert "const pendingSave = saveQueueRef.current.catch(() => undefined).then(async () => {" in source
    assert "saveQueueRef.current = pendingSave.then(() => undefined, () => undefined);" in source
    assert 'encodeURIComponent(projectId) + "/world"' in source
    autosave_start = source.index("  useEffect(() => {\n    if (!selected || loadedProjectId !== selected) return;")
    autosave_end = source.index("\n\n  useEffect(() => {\n    const onKeyDown", autosave_start)
    assert "saveWorldSnapshot(projectId, snapshot)" in source[autosave_start:autosave_end]
