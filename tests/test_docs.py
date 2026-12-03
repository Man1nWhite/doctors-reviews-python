"""Documentation invariants: configuration that exists in code must be documented.

The review found `.env.example` and the README drifting from the code (a cryptic
"HTTPS_PROXY оставьте пустым" note, environment variables read but never documented).
These tests make that drift fail instead of accumulating.
"""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
ENV_EXAMPLE = ROOT / ".env.example"

# Variables that the application itself does not read.
NON_APP_VARS = {
    "BIND_HOST",  # consumed by docker-compose.yml, not by Python
}

SOURCE_GLOBS = ["*.py", "app/*.py", "collectors/*.py", "docker/*.py"]


def _source_files():
    for pattern in SOURCE_GLOBS:
        yield from ROOT.glob(pattern)


def env_vars_in_code() -> set[str]:
    names: set[str] = set()
    for path in _source_files():
        if path.parent.name == "tests":
            continue
        names.update(re.findall(r'getenv\(\s*"([A-Z0-9_]+)"', path.read_text(encoding="utf-8")))
    return names


def test_every_environment_variable_is_documented_in_the_readme():
    readme = README.read_text(encoding="utf-8")

    missing = sorted(name for name in env_vars_in_code() if name not in readme)

    assert not missing, f"environment variables read by the code but absent from README.md: {missing}"


def test_env_example_has_no_variables_the_code_never_reads():
    """Catches typos such as HTPP_PROXY, which look configured but do nothing."""
    code = env_vars_in_code() | NON_APP_VARS
    declared = {
        line.split("=", 1)[0].strip()
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.strip().startswith("#")
    }

    unknown = sorted(declared - code)

    assert not unknown, f".env.example declares variables nothing reads: {unknown}"


def test_every_env_example_variable_is_in_the_readme():
    readme = README.read_text(encoding="utf-8")
    declared = {
        line.split("=", 1)[0].strip()
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.strip().startswith("#")
    }

    missing = sorted(name for name in declared if name not in readme)

    assert not missing, f".env.example variables missing from README.md: {missing}"


def test_compose_only_configuration_is_documented():
    readme = README.read_text(encoding="utf-8")

    for name in NON_APP_VARS:
        assert name in readme, f"{name} is used by docker-compose.yml but not documented"


def test_repository_layout_section_lists_both_parts():
    """P4.2 asked for a layout section: the service and the data pipeline share one root."""
    readme = README.read_text(encoding="utf-8")

    assert "### Состав репозитория" in readme
    for entry in ("main.py", "collectors/", "rate_doctors.py", "collect_reviews.py", "output/"):
        assert entry in readme


@pytest.mark.parametrize("path", ["docker-compose.yml", "docker/entrypoint.py", "Dockerfile"])
def test_deployment_files_are_referenced_in_the_readme(path):
    assert path.split("/")[-1] in README.read_text(encoding="utf-8")


def test_compose_file_is_valid_yaml_with_the_expected_service():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    assert "web" in compose["services"]
    assert compose["services"]["web"]["build"]["context"] == "."
