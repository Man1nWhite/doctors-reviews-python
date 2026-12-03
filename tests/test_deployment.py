"""Static checks for the container configuration.

There is no Docker daemon in the unit-test environment, so these tests assert the
properties we would otherwise only notice at deploy time: loopback-only publishing, a
writable and persistent browser profile, an entrypoint that starts Xvfb only when needed,
and no Chromium flags reaching a Firefox browser.
"""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def web(compose):
    return compose["services"]["web"]


def test_port_is_published_on_loopback_by_default(web):
    assert web["ports"] == ["${BIND_HOST:-127.0.0.1}:9000:9000"]


def test_browser_profile_is_persistent(compose, web):
    assert "BROWSER_PROFILE_DIR=/app/data/browser" in web["environment"]
    assert "browser-profile:/app/data" in web["volumes"]
    assert "browser-profile" in compose["volumes"], "the named volume must be declared"


def test_profile_lives_on_a_named_volume_not_a_bind_mount(web):
    mounts = [mount for mount in web["volumes"] if mount.endswith(":/app/data")]
    assert mounts, "the profile directory must be mounted"
    assert not mounts[0].startswith("."), "a root-owned bind mount would break cookie persistence"


def test_service_is_reaps_children(web):
    assert web.get("init") is True


def test_dockerfile_uses_the_python_entrypoint():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "/app/docker/entrypoint.py" in dockerfile
    assert "sleep 1" not in dockerfile, "startup must wait for the Xvfb socket, not a fixed sleep"


def test_dockerfile_does_not_pass_chromium_flags_to_firefox():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    browser = (ROOT / "collectors" / "browser.py").read_text(encoding="utf-8")

    for flag in ("--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage"):
        assert flag not in dockerfile
        assert flag not in browser


def test_entrypoint_is_sent_to_the_build_context():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert "!docker/entrypoint.py" in ignored
    assert (ROOT / "docker" / "entrypoint.py").is_file()
