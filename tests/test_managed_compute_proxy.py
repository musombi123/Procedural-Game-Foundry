import json

from services.api import main as api_main


def test_local_capacity_projection_excludes_paths_device_names_and_serials():
    profile = {
        "machine": {
            "logical_cpu_count": 4,
            "cpu_utilization_percent": 37.5,
            "cpu_available_cores": 2.5,
            "ram_total_gib": 7.9,
            "ram_available_gib": 2.33,
            "disk_free_gib": 356.12,
            "disk_root": "C:\\Users\\private\\NEXORA",
            "cpu_model": "private model name",
        },
        "tools": {
            "blender": {"available": False, "path": "C:\\Private\\blender.exe", "version": None},
            "godot": {"available": True, "path": "C:\\Private\\godot.exe", "version": "4.6.1"},
        },
        "gpu": {
            "nvidia_cuda_available": True,
            "primary": {
                "vendor": "NVIDIA",
                "name": "Private GPU model",
                "memory_total_bytes": 8 * 1024**3,
                "memory_free_bytes": 6 * 1024**3,
            },
        },
        "android": {
            "sdk_root": "C:\\Users\\private\\Android\\Sdk",
            "adb": "C:\\Users\\private\\Android\\Sdk\\platform-tools\\adb.exe",
            "build_tools_installed": True,
            "ready_to_verify_apk": True,
        },
        "device_serial": "private-device-serial",
    }
    result = api_main._safe_local_compute_profile(profile)
    encoded = json.dumps(result)
    assert result["machine"]["logical_cpu_count"] == 4
    assert result["machine"]["cpu_available_cores"] == 2.5
    assert result["tools"]["blender"] == {"available": False}
    assert result["tools"]["godot"] == {"available": True}
    assert result["android"]["sdk_root"] == "configured"
    assert "C:\\Users\\private" not in encoded
    assert "Private GPU model" not in encoded
    assert "private-device-serial" not in encoded
    assert "cpu_model" not in result["machine"]


def test_managed_compute_capabilities_are_disabled_by_local_only_policy(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Cloud compute must never be contacted.")
    monkeypatch.setattr(api_main, "_managed_compute_request", forbidden)
    result = api_main.managed_compute_capabilities()
    assert result["available"] is False
    assert result["execution_location"] == "creator_device"
    assert result["job_submission_enabled"] is False
    assert result["reason_code"] == "LOCAL_ONLY_POLICY"


def test_compute_plan_uses_local_measurements_and_never_calls_cloud(monkeypatch):
    from services.worker import system_profile
    monkeypatch.setattr(system_profile, "collect_system_profile", lambda _root: {
        "machine": {"logical_cpu_count": 8, "cpu_available_cores": 6, "ram_total_gib": 32,
                    "ram_available_gib": 20, "disk_free_gib": 100},
        "tools": {"blender": {"available": True}, "godot": {"available": True}},
        "gpu": {"primary": None},
    })
    monkeypatch.setattr(api_main, "_managed_compute_request",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Cloud request attempted.")))
    payload = api_main.ManagedComputePlanRequest(workload="procedural_3d")
    result = api_main.managed_compute_plan(payload)
    assert result["decision"] == "run_locally"
    assert result["execution_location"] == "creator_device"
    assert result["requires_remote_project_transfer"] is False
    assert result["cloud_compute_enabled"] is False
    assert result["local_metrics_shared"] is False
    assert result["local_metrics_policy"] == "measured_locally_only_never_transmitted"


def test_insufficient_local_capacity_waits_instead_of_uploading_project_data(monkeypatch):
    from services.worker import system_profile
    monkeypatch.setattr(system_profile, "collect_system_profile", lambda _root: {
        "machine": {"logical_cpu_count": 4, "cpu_available_cores": 1, "ram_total_gib": 8,
                    "ram_available_gib": 1, "disk_free_gib": 8},
        "tools": {"blender": {"available": False}, "godot": {"available": True}},
        "gpu": {"primary": None},
    })
    monkeypatch.setattr(api_main, "_managed_compute_request",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("Cloud request attempted.")))
    result = api_main.managed_compute_plan(api_main.ManagedComputePlanRequest(workload="procedural_3d"))
    assert result["decision"] == "wait_for_capacity"
    assert result["execution_location"] == "unavailable"
    assert result["requires_remote_project_transfer"] is False
    assert result["requires_remote_upload_confirmation"] is False
    assert result["job_submission_enabled"] is False
