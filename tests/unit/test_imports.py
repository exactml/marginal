import importlib
import subprocess
import sys

import pytest

PACKAGES = [
    "marginal",
    "marginal.config",
    "marginal.providers",
    "marginal.context",
    "marginal.graph",
    "marginal.policy",
    "marginal.review",
    "marginal.github",
    "marginal.cli",
    "marginal.oic.domain.schema",
    "marginal.oic.domain.status",
    "marginal.oic.store.database",
    "marginal.oic.store.repositories",
]


@pytest.mark.parametrize("package", PACKAGES)
def test_package_imports(package):
    importlib.import_module(package)


@pytest.mark.parametrize("sdk", ["openai", "anthropic"])
def test_the_cli_starts_without_an_optional_provider_sdk(sdk):
    # A fresh interpreter: the SDK is blocked before anything imports it.
    code = f"import sys; sys.modules[{sdk!r}] = None; import marginal.cli"
    subprocess.run([sys.executable, "-c", code], check=True)
