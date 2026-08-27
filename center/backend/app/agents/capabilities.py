from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from center.backend.app.agents.invocation import AgentInvocationContext


_CAPABILITY_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_:.-]{0,127}$")


class CapabilityError(RuntimeError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


class CapabilityRegistrationError(CapabilityError):
    pass


class CapabilityResolutionError(CapabilityError):
    pass


@dataclass(frozen=True)
class CapabilityDescriptor:
    name: str
    version: str
    dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "dependencies", tuple(self.dependencies))


class CapabilityHandle(Protocol):
    @property
    def value(self) -> object: ...

    def request_close(self, reason: str) -> None: ...

    def wait_closed(self, timeout_seconds: float) -> None: ...


class CapabilityProvider(Protocol):
    @property
    def descriptor(self) -> CapabilityDescriptor: ...

    def start(
        self,
        context: AgentInvocationContext,
        dependencies: Mapping[str, object],
    ) -> CapabilityHandle: ...


class CapabilityRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, CapabilityProvider] = {}
        self._frozen = False

    @property
    def frozen(self) -> bool:
        return self._frozen

    def register(self, provider: CapabilityProvider) -> None:
        if self._frozen:
            raise CapabilityRegistrationError(
                "capability_registry_frozen",
                "能力注册表已冻结",
            )

        descriptor = provider.descriptor
        self._validate_descriptor(descriptor)
        if descriptor.name in self._providers:
            raise CapabilityRegistrationError(
                "capability_duplicate",
                f"能力已注册: {descriptor.name}",
            )
        self._providers[descriptor.name] = provider

    def freeze(self) -> None:
        self._frozen = True

    def resolve(self, required: Sequence[str]) -> tuple[CapabilityProvider, ...]:
        if not self._frozen:
            raise CapabilityResolutionError(
                "capability_registry_not_frozen",
                "能力注册表尚未冻结",
            )

        required_names = tuple(sorted(set(required)))
        for name in required_names:
            if name not in self._providers:
                raise CapabilityResolutionError(
                    "capability_required_missing",
                    f"缺少必需能力: {name}",
                )

        states: dict[str, int] = {}
        resolved: list[CapabilityProvider] = []

        def visit(name: str) -> None:
            state = states.get(name, 0)
            if state == 2:
                return
            if state == 1:
                raise CapabilityResolutionError(
                    "capability_dependency_cycle",
                    f"能力依赖存在循环: {name}",
                )

            provider = self._providers.get(name)
            if provider is None:
                raise CapabilityResolutionError(
                    "capability_dependency_missing",
                    f"缺少能力依赖: {name}",
                )

            states[name] = 1
            for dependency in sorted(provider.descriptor.dependencies):
                visit(dependency)
            states[name] = 2
            resolved.append(provider)

        for name in required_names:
            visit(name)
        return tuple(resolved)

    @staticmethod
    def _validate_descriptor(descriptor: CapabilityDescriptor) -> None:
        if not _CAPABILITY_NAME_PATTERN.fullmatch(descriptor.name):
            raise CapabilityRegistrationError(
                "capability_name_invalid",
                "能力名称格式无效",
            )
        if not descriptor.version.strip():
            raise CapabilityRegistrationError(
                "capability_version_invalid",
                f"能力版本不能为空: {descriptor.name}",
            )
        if descriptor.name in descriptor.dependencies:
            raise CapabilityRegistrationError(
                "capability_self_dependency",
                f"能力不能依赖自身: {descriptor.name}",
            )
        if len(set(descriptor.dependencies)) != len(descriptor.dependencies):
            raise CapabilityRegistrationError(
                "capability_dependency_duplicate",
                f"能力依赖不能重复: {descriptor.name}",
            )
        for dependency in descriptor.dependencies:
            if not _CAPABILITY_NAME_PATTERN.fullmatch(dependency):
                raise CapabilityRegistrationError(
                    "capability_name_invalid",
                    f"能力依赖名称格式无效: {descriptor.name}",
                )


__all__ = [
    "CapabilityDescriptor",
    "CapabilityError",
    "CapabilityHandle",
    "CapabilityProvider",
    "CapabilityRegistrationError",
    "CapabilityRegistry",
    "CapabilityResolutionError",
]
