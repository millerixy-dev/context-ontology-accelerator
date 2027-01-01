"""Verify two-image builds, platform enforcement and deployment identity preservation."""

import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ROUTE = ROOT / "deploy/enterprise-k8s/sdm-rdflib"


@pytest.fixture
def build_sandbox(tmp_path):
    """Run the real orchestrator against a fake Docker, without building or contacting a registry."""
    route = tmp_path / "deploy/enterprise-k8s/sdm-rdflib"
    route.mkdir(parents=True)
    script = route / "build-images.sh"
    shutil.copyfile(ROUTE / "build-images.sh", script)
    for name in (
        "smithy-generated/control-plane-python-server/pyproject.toml",
        "smithy-generated/openapi/openapi/ControlPlaneService.openapi.json",
        "packages/web-app/dist/index.html",
        "deploy/enterprise-k8s/sdm-rdflib/unified_api.py",
    ):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("fixture")
    binary = tmp_path / "bin"
    binary.mkdir()
    fake = binary / "docker"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['DOCKER_CALLS'], 'a') as out: out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1:3] == ['image', 'inspect']: print(os.environ.get('FAKE_PLATFORM', 'linux/amd64'))\n"
    )
    fake.chmod(0o755)
    log = tmp_path / "calls.jsonl"
    env = {"PATH": f"{binary}:{os.environ['PATH']}", "DOCKER_CALLS": str(log)}
    env.pop("COA_BUILD_PLATFORM", None)
    return script, log, env


def test_rpm_mirror_reaches_both_backend_builds(build_sandbox):
    script, log, env = build_sandbox
    subprocess.run(
        ["bash", str(script), "mirror"], env={**env, "AL2023_RPM_BASEURL": "https://rpm.test/al2023"}, check=True
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    targets = [call[call.index("-t") + 1] for call in calls if "AL2023_RPM_BASEURL" in call]
    assert targets == ["coa-serve:mirror", "coa-sdm-backend:mirror"]


def test_build_defaults_to_amd64_with_only_two_release_images(build_sandbox):
    script, log, env = build_sandbox
    subprocess.run(["bash", str(script), "release-123"], env=env, check=True)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    builds = [call for call in calls if call[0] == "build"]
    assert len(builds) == 3  # One internal base, then backend and Web.
    assert {call[call.index("-t") + 1] for call in builds} == {
        "coa-serve:release-123",
        "coa-sdm-backend:release-123",
        "coa-sdm-web:release-123",
    }
    assert all(call[call.index("--platform") + 1] == "linux/amd64" for call in builds)
    assert all(call[0] not in {"push", "login"} for call in calls)


@pytest.mark.parametrize("tag,platform", [("bad/tag", "linux/amd64"), ("ok", "windows/amd64")])
def test_bad_build_inputs_fail_before_docker(build_sandbox, tag, platform):
    script, log, env = build_sandbox
    result = subprocess.run(
        ["bash", str(script), tag], env={**env, "COA_BUILD_PLATFORM": platform}, capture_output=True
    )
    assert result.returncode == 2
    assert not log.exists()


def test_wrong_architecture_prevents_successful_build_result(build_sandbox):
    script, _, env = build_sandbox
    result = subprocess.run(
        ["bash", str(script), "ok"], env={**env, "FAKE_PLATFORM": "linux/arm64"}, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "platform mismatch" in result.stderr


def test_registry_manifest_uses_pushed_digest_not_image_id():
    module = runpy.run_path(str(ROUTE / "release.py"))
    info = {
        "Os": "linux",
        "Architecture": "amd64",
        "Id": "sha256:local-image",
        "RepoDigests": ["registry.test/team/coa-sdm-backend@sha256:remote-manifest"],
    }
    with patch("subprocess.check_output", return_value=json.dumps(info)):
        record = module["image_metadata"]("coa-sdm-backend", "v1", "linux/amd64", "registry.test/team")
    info["RepoDigests"].append("coa-sdm-backend@sha256:local-manifest")
    with patch("subprocess.check_output", return_value=json.dumps(info)):
        local = module["image_metadata"]("coa-sdm-backend", "v1", "linux/amd64", "")
    assert local["image"] == "coa-sdm-backend:v1"
    assert record["image"] == "registry.test/team/coa-sdm-backend@sha256:remote-manifest"
    assert record["imageId"] != record["image"].split("@")[-1]
    info["RepoDigests"] = []
    with (
        patch("subprocess.check_output", return_value=json.dumps(info)),
        pytest.raises(ValueError, match="digest not found"),
    ):
        module["image_metadata"]("coa-sdm-backend", "v1", "linux/amd64", "registry.test/team")


def test_release_render_changes_only_application_images():
    kubectl = shutil.which("kubectl")
    if kubectl is None:
        pytest.skip("kubectl is required for overlay rendering")
    module = runpy.run_path(str(ROUTE / "release.py"))
    raw = subprocess.check_output([kubectl, "kustomize", str(ROUTE / "full")], text=True)
    originals = list(yaml.safe_load_all(raw))
    refs = {name: f"registry.test/team/{name}@sha256:fixture" for name in module["IMAGES"]}
    rendered = list(yaml.safe_load_all(module["render"]("full", refs)))
    assert len(originals) == len(rendered)
    for old, new in zip(originals, rendered, strict=True):
        containers = new.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
        for container in containers:
            for name, reference in refs.items():
                if container["image"] == reference:
                    container["image"] = name + ":local"
        assert new == old
    jobs = [obj for obj in yaml.safe_load_all(module["render"]("scan-tables", refs)) if obj["kind"] == "Job"]
    assert jobs[0]["spec"]["template"]["spec"]["containers"][0]["image"] == refs["coa-sdm-backend"]


def test_codearts_prepare_exports_inputs_for_both_release_images():
    prepare = (ROUTE / "Prepare.Dockerfile").read_text()
    assert "COA_PREPARE_ONLY=1 bash deploy/enterprise-k8s/sdm-rdflib/prepare-images.sh" in prepare
    assert "rm -f packages/web-app/dist/runtime-config.json" in prepare
    exported = prepare.split("FROM scratch AS artifacts\n")[1]
    for filename, paths in {
        "Dockerfile": (
            "smithy-generated/control-plane-python-server/",
            "smithy-generated/openapi/openapi/*.openapi.json",
        ),
        "Web.Dockerfile": ("packages/web-app/dist/",),
    }.items():
        dockerfile = (ROUTE / filename).read_text()
        assert "ARG PREPARE_IMAGE=local-inputs" in dockerfile
        assert "FROM scratch AS local-inputs" in dockerfile
        assert "FROM ${PREPARE_IMAGE} AS inputs" in dockerfile
        for path in paths:
            dest = "/workspace/" + path.split("*")[0]
            assert f"COPY --from=prepare /workspace/{path} {dest}\n" in exported
            assert f"COPY {path} {dest}\n" in dockerfile
            assert f"COPY --from=inputs /workspace/{path} " in dockerfile


def test_codearts_gradle_mirror_keeps_pinned_distribution():
    wrapper = (ROOT / "models/gradle/wrapper/gradle-wrapper.properties").read_text()
    props = dict(line.split("=", 1) for line in wrapper.splitlines() if "=" in line)
    archive = props["distributionUrl"].rsplit("/", 1)[1]
    assert len(props["distributionSha256Sum"]) == 64
    prepare = (ROUTE / "Prepare.Dockerfile").read_text()
    before_build = prepare.split("RUN bash deploy/enterprise-k8s/")[0]
    assert f"ARG GRADLE_DISTRIBUTION_URL=https://repo.huaweicloud.com/gradle/{archive}" in before_build
    assert "ARG SMITHY_MAVEN_MIRROR=https://repo.huaweicloud.com/repository/maven" in before_build
    assert "s|^distributionUrl=.*|distributionUrl=$GRADLE_DISTRIBUTION_URL|" in before_build


def test_codearts_vendored_model_matches_lock(tmp_path):
    assert "ENV COA_VENDOR_SPACY_MODEL=1" in (ROUTE / "Prepare.Dockerfile").read_text()
    command = [sys.executable, ROUTE / "verify_spacy_model.py"]
    model = subprocess.check_output(command, cwd=ROOT, text=True).strip()
    assert (ROOT / model).is_file()
    shutil.copyfile(ROOT / "uv.lock", tmp_path / "uv.lock")
    corrupt = tmp_path / model
    corrupt.parent.mkdir(parents=True)
    corrupt.write_bytes(b"invalid wheel")
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode != 0
    assert "does not match uv.lock" in result.stderr


@pytest.mark.parametrize("exit_code", [0, 1])
def test_codearts_localizes_spacy_before_uv_resolution(tmp_path, exit_code):
    assert "verify_spacy_model.py --sync" in (ROUTE / "prepare-images.sh").read_text()
    project = Path("packages/context-manager/pyproject.toml")
    model = project.parent / "vendor/en_core_web_sm-3.8.0-py3-none-any.whl"
    for path in (Path("uv.lock"), project, model):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, tmp_path / path)
    uv = tmp_path / "uv"
    uv.write_text(
        "#!/bin/sh\nset -eu\n"
        'test "$*" = "sync --locked --all-packages --python 3.12"\n'
        f"cp uv.lock snapshot.lock\ncp {project} snapshot.toml\nexit {exit_code}\n"
    )
    uv.chmod(0o755)
    result = subprocess.run(
        [sys.executable, ROUTE / "verify_spacy_model.py", "--sync"],
        cwd=tmp_path,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
    )
    assert result.returncode == exit_code
    for path in (Path("uv.lock"), project):
        assert (tmp_path / path).read_bytes() == (ROOT / path).read_bytes()
    lock = (tmp_path / "snapshot.lock").read_text()
    metadata = (tmp_path / "snapshot.toml").read_text()
    assert "github.com/explosion/spacy-models" not in lock + metadata
    assert (tmp_path / model).as_uri() in metadata
    packages = tomllib.loads(lock)["package"]
    entry = next(pkg for pkg in packages if pkg["name"] == "en-core-web-sm")
    assert entry["source"] == {"path": model.as_posix()}
    assert entry["wheels"][0]["filename"] == model.name
    assert entry["wheels"][0]["hash"] in (ROOT / "uv.lock").read_text()


def test_tool_cache_layers_preserve_files_and_symlinks(tmp_path):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as source:
        for i in range(16):
            member = tarfile.TarInfo(f"cache/pkg/{i}")
            member.size = 1
            source.addfile(member, io.BytesIO(bytes([i])))
        symlink = tarfile.TarInfo("cache/current")
        symlink.type = tarfile.SYMTYPE
        symlink.linkname = "pkg/1"
        source.addfile(symlink)
    subprocess.run(
        [sys.executable, ROUTE / "split_tools_cache.py", tmp_path],
        input=stream.getvalue(),
        check=True,
    )
    layers = sorted(tmp_path.glob("cache-*.tar"))
    assert len(layers) == 8
    files = {}
    dockerfile = (ROUTE / "Tools.Dockerfile").read_text()
    for layer in layers:
        assert f"ADD {layer.name} /work/" in dockerfile
        with tarfile.open(layer) as archive:
            for member in archive:
                assert member.name not in files
                files[member.name] = member.linkname if member.issym() else archive.extractfile(member).read()
    assert files.pop("cache/current") == "pkg/1"
    assert files == {f"cache/pkg/{i}": bytes([i]) for i in range(16)}


def test_internal_runtime_selects_offline_builds(build_sandbox):
    script, log, env = build_sandbox
    subprocess.run(
        ["bash", str(script), "offline"],
        env={**env, "RUNTIME_IMAGE": "internal/runtime:v1", "NGINX_IMAGE": "internal/nginx:v1"},
        check=True,
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    builds = [call for call in calls if call[0] == "build"]
    assert builds[0][builds[0].index("-f") + 1].endswith("Serve.Dockerfile")
    assert "RUNTIME_IMAGE=internal/runtime:v1" in builds[0]
    assert "INSTALL_STAGE=offline" in builds[1]
    assert all("none" in call for call in builds[:2])
    assert "NGINX_IMAGE=internal/nginx:v1" in builds[2]


@pytest.mark.parametrize("fail_at", ["", "format", "check", "lint", "libs/common/tests/unit"])
def test_quality_gate_runs_full_suites_and_stops_on_failure(tmp_path, fail_at):
    route = tmp_path / "deploy/enterprise-k8s/sdm-rdflib"
    route.mkdir(parents=True)
    shutil.copyfile(ROUTE / "quality-check.sh", route / "quality-check.sh")
    binary = tmp_path / ".venv/bin"
    binary.mkdir(parents=True)
    log = tmp_path / "calls"
    stub = (
        f"#!{sys.executable}\nimport os, sys\n"
        "with open(os.environ['CALLS'], 'a') as out: out.write(' '.join(sys.argv[1:])+'\\n')\n"
        "sys.exit(1 if os.environ.get('FAIL_AT') in sys.argv[1:] else 0)\n"
    )
    for name in ("ruff", "python", "pnpm"):
        path = binary / name
        path.write_text(stub)
        path.chmod(0o755)
    result = subprocess.run(
        ["bash", route / "quality-check.sh"],
        env={
            **os.environ,
            "PATH": f"{binary}:{os.environ['PATH']}",
            "CALLS": str(log),
            "COA_TEST_WORKERS": "2",
            "FAIL_AT": fail_at,
        },
    )
    calls = log.read_text().splitlines()
    assert result.returncode == int(bool(fail_at))
    expected_static = [
        'format --check --config extend-exclude = ["workshop", "smithy-generated"] .',
        'check --config extend-exclude = ["workshop", "smithy-generated"] .',
        "--filter coa-web-app lint",
    ]
    if fail_at:
        expected_count = {"format": 1, "check": 2, "lint": 3, "libs/common/tests/unit": 4}[fail_at]
        assert len(calls) == expected_count
        assert calls[: min(expected_count, 3)] == expected_static[: min(expected_count, 3)]
    else:
        assert calls[:3] == expected_static
        assert "-n 2 --dist loadscope --durations=30" in calls[3]
        for suite in ("libs/common", "packages/ontology-engine", "packages/mcp-server", "packages/context-manager"):
            assert any(f"{suite}/tests/unit" in call for call in calls)
        assert any("test_vs_sdm_13_execution_routing.py" in call for call in calls)
        assert any("coa-web-app test" in call for call in calls)
    dockerfile = (ROUTE / "Prepare.Dockerfile").read_text()
    assert "COPY --from=quality /quality/passed /quality/passed" in dockerfile
