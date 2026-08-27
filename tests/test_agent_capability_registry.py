from __future__ import annotations

from dataclasses import dataclass

import pytest

from center.backend.app.agents.capabilities import (
    CapabilityDescriptor,
    CapabilityRegistrationError,
    CapabilityRegistry,
    CapabilityResolutionError,
)


@dataclass(frozen=True)
class _Provider:
    descriptor: CapabilityDescriptor

    def start(self, context, dependencies):  # pragma: no cover - registry never starts providers
        raise AssertionError("provider must not be started while resolving")


def _provider(
    name: str,
    *,
    version: str = "1",
    dependencies: tuple[str, ...] = (),
) -> _Provider:
    return _Provider(CapabilityDescriptor(name, version, dependencies))


def test_registry_rejects_duplicate_provider_before_freeze() -> None:
    registry = CapabilityRegistry()
    registry.register(_provider("db_session"))

    with pytest.raises(CapabilityRegistrationError) as error:
        registry.register(_provider("db_session"))

    assert error.value.category == "capability_duplicate"
    assert str(error.value) == "能力已注册: db_session"


@pytest.mark.parametrize(
    ("provider", "category"),
    [
        (_provider(""), "capability_name_invalid"),
        (_provider("UPPER_CASE"), "capability_name_invalid"),
        (_provider("contains space"), "capability_name_invalid"),
        (_provider("a" * 129), "capability_name_invalid"),
        (_provider("valid_name", version=""), "capability_version_invalid"),
        (_provider("self", dependencies=("self",)), "capability_self_dependency"),
        (_provider("duplicate_dep", dependencies=("db", "db")), "capability_dependency_duplicate"),
    ],
)
def test_registry_rejects_invalid_descriptors(provider: _Provider, category: str) -> None:
    registry = CapabilityRegistry()

    with pytest.raises(CapabilityRegistrationError) as error:
        registry.register(provider)

    assert error.value.category == category


def test_registry_rejects_registration_after_freeze() -> None:
    registry = CapabilityRegistry()
    registry.freeze()

    with pytest.raises(CapabilityRegistrationError) as error:
        registry.register(_provider("db_session"))

    assert error.value.category == "capability_registry_frozen"


def test_resolve_requires_frozen_registry() -> None:
    registry = CapabilityRegistry()
    registry.register(_provider("db_session"))

    with pytest.raises(CapabilityResolutionError) as error:
        registry.resolve(("db_session",))

    assert error.value.category == "capability_registry_not_frozen"


@pytest.mark.parametrize(
    ("providers", "required", "category", "name"),
    [
        ((), ("missing",), "capability_required_missing", "missing"),
        ((_provider("handler", dependencies=("db",)),), ("handler",), "capability_dependency_missing", "db"),
    ],
)
def test_resolve_rejects_missing_capabilities(
    providers: tuple[_Provider, ...],
    required: tuple[str, ...],
    category: str,
    name: str,
) -> None:
    registry = CapabilityRegistry()
    for provider in providers:
        registry.register(provider)
    registry.freeze()

    with pytest.raises(CapabilityResolutionError) as error:
        registry.resolve(required)

    assert error.value.category == category
    assert name in str(error.value)


def test_resolve_rejects_multi_node_dependency_cycle() -> None:
    registry = CapabilityRegistry()
    registry.register(_provider("first", dependencies=("second",)))
    registry.register(_provider("second", dependencies=("third",)))
    registry.register(_provider("third", dependencies=("first",)))
    registry.freeze()

    with pytest.raises(CapabilityResolutionError) as error:
        registry.resolve(("first",))

    assert error.value.category == "capability_dependency_cycle"
    assert "first" in str(error.value)


def test_resolve_is_dependency_first_deterministic_and_unique() -> None:
    registry = CapabilityRegistry()
    registry.register(_provider("handler", dependencies=("model", "db")))
    registry.register(_provider("audit", dependencies=("db",)))
    registry.register(_provider("model", dependencies=("db",)))
    registry.register(_provider("db"))
    registry.freeze()

    first = registry.resolve(("handler", "audit"))
    second = registry.resolve(("audit", "handler", "audit"))

    assert [item.descriptor.name for item in first] == ["db", "audit", "model", "handler"]
    assert [item.descriptor.name for item in second] == ["db", "audit", "model", "handler"]
    assert len({id(item) for item in first}) == len(first)


def test_descriptor_normalizes_dependencies_to_immutable_tuple() -> None:
    descriptor = CapabilityDescriptor("handler", "1", ["db", "model"])  # type: ignore[arg-type]

    assert descriptor.dependencies == ("db", "model")
    with pytest.raises(AttributeError):
        descriptor.name = "changed"  # type: ignore[misc]
