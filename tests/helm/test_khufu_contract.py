"""Render Ghillie's declared Khufu bindings against the application chart."""

from __future__ import annotations

import tomllib
import typing as typ

from tests.helm.test_template_render import (
    _assert_resource_count,
    _get_container_secret_refs,
    _run_helm_template,
)

if typ.TYPE_CHECKING:
    from pathlib import Path


def test_khufu_deployment(repo_root: Path) -> None:
    """The declared overrides reach the workload without catch-all ingress."""
    with (repo_root / ".khufu.toml").open("rb") as stream:
        contract = tomllib.load(stream)
    assert contract["environment"]["GHILLIE_DATABASE_URL"] == {
        "source": "postgres.application-uri",
        "codec": "postgresql-asyncpg-uri",
    }
    chart = contract["chart"]
    bindings = chart["bindings"]
    path = repo_root / chart["path"]
    (values,) = chart["values"]
    image = {
        bindings["image_repository"]: "localhost/ghillie",
        bindings["image_tag"]: "khufu-test",
        bindings["image_pull_policy"]: "Never",
    }
    reference_name = "isolated-report-db"
    docs = _run_helm_template(
        path,
        repo_root / values,
        {**image, bindings["application_secret"]: reference_name},
    )
    (deployment,) = _assert_resource_count(docs, "Deployment", 1)
    (container,) = deployment["spec"]["template"]["spec"]["containers"]
    assert container["image"] == "localhost/ghillie:khufu-test"
    assert container["imagePullPolicy"] == "Never"
    assert _get_container_secret_refs(docs) == [reference_name]
    _assert_resource_count(docs, "Ingress", 0)

    misplaced = _run_helm_template(
        path, repo_root / values, {**image, "existingSecretName": reference_name}
    )
    _assert_resource_count(misplaced, "Deployment", 1)
    assert reference_name not in _get_container_secret_refs(misplaced)
