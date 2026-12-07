from pathlib import Path


def test_every_studio_world_write_uses_the_shared_serial_queue():
    source = (Path(__file__).resolve().parents[1] / "apps" / "web" / "src" / "App.tsx").read_text(encoding="utf-8")

    assert "async function saveWorldSnapshot(projectId: string, snapshot: WorldDocument)" in source
    assert "const pendingSave = saveQueueRef.current.catch(() => undefined).then(async () => {" in source
    assert "saveQueueRef.current = pendingSave.then(() => undefined, () => undefined);" in source
    assert 'encodeURIComponent(projectId) + "/world"' in source

    autosave = source[source.index("  useEffect(() => {\n    if (!selected || loadedProjectId !== selected) return;"):source.index("\n\n  useEffect(() => {\n    const onKeyDown")]
    manual_save = source[source.index("  async function saveWorld() {"):source.index("  async function generateGame() {")]
    generation = source[source.index("  async function generateGame() {"):source.index("  function rotateSelected")]

    assert "saveWorldSnapshot(projectId, snapshot)" in autosave
    assert "await saveWorldSnapshot(projectId, snapshot);" in manual_save
    assert "await saveWorldSnapshot(projectId, snapshot);" in generation
    assert generation.index("await saveWorldSnapshot(projectId, snapshot);") < generation.index('"/generate"')
    assert 'encodeURIComponent(projectId) + "/generate"' in generation

    # The only world PUT is inside the shared queue helper.
    assert source.count('method: "PUT"') == 1
