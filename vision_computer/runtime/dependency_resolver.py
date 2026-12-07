#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runtime.dependency_resolver —— plugin dependency and version checking.

Implemented with the standard library only (no ``packaging`` dependency).
Supported specifiers::

    *  (any)
    ==1.2.3        exact (1.2 == 1.2.0)
    =1.2.3         exact alias
    !=1.2.3
    >=1.2  <=2.0  >1.0  <2.0
    ~=1.4.2        compatible release: >=1.4.2, <1.5.0
    ^1.2.3         caret (semver): >=1.2.3, <2.0.0
    ">=1.0,<2.0"    comma-separated conjunction

The resolver checks a manifest against available versions, orders plugins so
that dependencies install first, detects cycles, and reports version conflicts
when plugins require mutually incompatible versions of the same dependency.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from vision_computer.core.errors import DependencyCycleError, DependencyError, VersionConflictError

_VERSION_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(?:[-+][0-9A-Za-z.\-]+)?$")
_CLAUSE_RE = re.compile(r"^(==|!=|>=|<=|~=|\^|>|<|=)?\s*([vV]?\d+(?:\.\d+)*)(?:[-+][0-9A-Za-z.\-]+)?$")


def parse_version(version: str) -> tuple[int, ...]:
    """Parse ``"1.2.3"``/``"v1.2"``/``"1.2.3-beta"`` into a comparable tuple."""
    text = str(version or "").strip()
    match = _VERSION_RE.match(text)
    if not match:
        raise DependencyError(f"invalid version: {version!r}")
    return tuple(int(part) for part in match.group(1).split("."))


def _pad(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)), b + (0,) * (width - len(b))


def compare_versions(left: str | tuple[int, ...], right: str | tuple[int, ...]) -> int:
    """Return -1/0/1 like ``cmp``.  ``1.2`` equals ``1.2.0``."""
    a = parse_version(left) if isinstance(left, str) else left
    b = parse_version(right) if isinstance(right, str) else right
    a, b = _pad(a, b)
    return (a > b) - (a < b)


def _compatible_upper(parts: tuple[int, ...]) -> tuple[int, ...]:
    if len(parts) <= 1:
        return (parts[0] + 1,)
    upper = list(parts[:-1])
    upper[-1] += 1
    return tuple(upper)


def _caret_upper(parts: tuple[int, ...]) -> tuple[int, ...]:
    if parts[0] != 0 or len(parts) == 1:
        return (parts[0] + 1,)
    if parts[1] != 0 or len(parts) == 2:
        return (0, parts[1] + 1)
    third = parts[2] + 1 if len(parts) > 2 else 1
    return (0, 0, third)


def satisfies(version: str, spec: str | None) -> bool:
    """Whether ``version`` satisfies ``spec`` (see module docstring)."""
    current = parse_version(version)
    text = str(spec or "").strip()
    if not text or text in ("*", "any"):
        return True
    clauses = [c.strip() for c in re.split(r"[,\s]+", text) if c.strip()]
    if not clauses:
        return True
    for clause in clauses:
        match = _CLAUSE_RE.match(clause)
        if not match:
            raise DependencyError(f"invalid version specifier: {clause!r}")
        operator = match.group(1) or "=="
        target = parse_version(match.group(2))
        if operator in ("==", "="):
            if compare_versions(current, target) != 0:
                return False
        elif operator == "!=":
            if compare_versions(current, target) == 0:
                return False
        elif operator == ">":
            if compare_versions(current, target) <= 0:
                return False
        elif operator == ">=":
            if compare_versions(current, target) < 0:
                return False
        elif operator == "<":
            if compare_versions(current, target) >= 0:
                return False
        elif operator == "<=":
            if compare_versions(current, target) > 0:
                return False
        elif operator == "~=":
            if compare_versions(current, target) < 0:
                return False
            if compare_versions(current, _compatible_upper(target)) >= 0:
                return False
        elif operator == "^":
            if compare_versions(current, target) < 0:
                return False
            if compare_versions(current, _caret_upper(target)) >= 0:
                return False
        else:  # pragma: no cover - regex keeps this unreachable
            raise DependencyError(f"unsupported version operator: {operator!r}")
    return True


def validate_spec(spec: str | None) -> bool:
    """Validate a version specifier without applying it to a version.

    Returns ``True`` for a valid spec (including ``None``, ``""``, ``"*"`` and
    ``"any"``) and raises :class:`DependencyError` otherwise.
    """
    text = str(spec or "").strip()
    if not text or text in ("*", "any"):
        return True
    clauses = [c.strip() for c in re.split(r"[,\s]+", text) if c.strip()]
    if not clauses:
        return True
    for clause in clauses:
        match = _CLAUSE_RE.match(clause)
        if not match:
            raise DependencyError(f"invalid version specifier: {clause!r}")
        parse_version(match.group(2))
    return True


# ---------------------------------------------------------------------------
# Plugin dependency reports (Phase 4)
# ---------------------------------------------------------------------------

@dataclass
class DependencyCheck:
    """Result of checking one plugin's dependencies."""

    ok: bool = True
    missing: list[str] = field(default_factory=list)
    incompatible: list[str] = field(default_factory=list)
    requirements: dict[str, str] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "missing": list(self.missing),
            "incompatible": list(self.incompatible),
            "requirements": dict(self.requirements),
            "issues": list(self.issues),
            "checked": list(self.checked),
        }


@dataclass
class DependencyResolution:
    """Result of resolving/auto-installing a plugin's dependencies."""

    ok: bool = True
    check: DependencyCheck | None = None
    installed: dict[str, str] = field(default_factory=dict)
    actions: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    auto_install: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "auto_install": self.auto_install,
            "installed": dict(self.installed),
            "actions": list(self.actions),
            "issues": list(self.issues),
            "check": self.check.to_dict() if self.check is not None else None,
        }


def check_plugin_dependencies(manifest: Any, installed: Mapping[str, str] | None = None,
                              *, available: Mapping[str, str] | None = None,
                              manifests: Iterable[Any] | None = None) -> DependencyCheck:
    """Verify every dependency of ``manifest`` is installed and compatible.

    ``installed`` maps dependency name -> installed version.  ``available``
    adds versions supplied by the runtime (for example ``vision-computer-core``)
    and ``manifests`` adds manifests being considered together (useful before
    they are installed).
    """
    pool: dict[str, str] = {}
    if available:
        pool.update({str(k): str(v) for k, v in available.items()})
    if installed:
        pool.update({str(k): str(v) for k, v in installed.items()})
    for item in manifests or []:
        pool[str(item.name)] = str(item.version)

    check = DependencyCheck(requirements={
        str(k): str(v) for k, v in dict(manifest.dependencies or {}).items()
    })
    for dep, spec in check.requirements.items():
        check.checked.append(dep)
        if dep == getattr(manifest, "name", None):
            check.issues.append(f"{dep} depends on itself")
            check.incompatible.append(dep)
            continue
        if dep not in pool:
            check.missing.append(dep)
            message = (f"{getattr(manifest, 'name', '?')} "
                       f"{getattr(manifest, 'version', '?')} requires {dep} "
                       f"{spec!r}, but {dep} is not installed")
            check.issues.append(message)
            continue
        try:
            satisfied = satisfies(pool[dep], spec)
        except DependencyError as exc:
            check.issues.append(
                f"{getattr(manifest, 'name', '?')}: invalid requirement for {dep}: {exc}"
            )
            check.incompatible.append(dep)
            continue
        if not satisfied:
            check.incompatible.append(dep)
            check.issues.append(
                f"{getattr(manifest, 'name', '?')} "
                f"{getattr(manifest, 'version', '?')} requires {dep} {spec!r}, "
                f"but installed version is {pool[dep]}"
            )
    check.ok = not check.missing and not check.incompatible
    return check


def _candidate_versions(specs: Iterable[str]) -> set[tuple[int, ...]]:
    """Generate plausible versions around every bound in the specs.

    Used only to prove that no version can satisfy all requirements when the
    dependency itself is not installed/available.  The candidate set is
    deliberately generous: exact bounds, adjacent components and midpoints.
    """
    targets: list[tuple[int, ...]] = []
    for spec in specs:
        text = str(spec or "").strip()
        for clause in re.split(r"[,\s]+", text):
            match = _CLAUSE_RE.match(clause.strip())
            if match:
                targets.append(parse_version(match.group(2)))
    candidates: set[tuple[int, ...]] = {(0,), (0, 0, 1), (1,), (999999,)}
    for target in targets:
        candidates.add(target)
        candidates.add(target + (0, 1))
        candidates.add(target + (1,))
        candidates.add(target + (0, 0, 1))
        if target and target[-1] > 0:
            candidates.add(target[:-1] + (target[-1] - 1,))
    for index, first in enumerate(targets):
        for second in targets[index + 1:]:
            width = max(len(first), len(second))
            a = first + (0,) * (width - len(first))
            b = second + (0,) * (width - len(second))
            candidates.add(tuple((x + y) // 2 for x, y in zip(a, b)))
            candidates.add(tuple(min(x, y) for x, y in zip(a, b)))
            candidates.add(tuple(max(x, y) for x, y in zip(a, b)))
    return candidates


def check_version_conflict(manifests: Iterable[Any],
                           *, available: Mapping[str, str] | None = None) -> list[str]:
    """Detect two plugins requiring incompatible versions of one dependency.

    A conflict is reported when duplicate plugin names carry different
    versions, when the available dependency version fails a requirement, or
    when the requirements are mutually unsatisfiable even before the
    dependency is installed.
    """
    items = list(manifests)
    issues: list[str] = []
    by_name: dict[str, Any] = {}
    for manifest in items:
        other = by_name.get(manifest.name)
        if other is not None:
            if other.version != manifest.version:
                issues.append(
                    f"version conflict: {manifest.name} is registered as both "
                    f"{other.version} and {manifest.version}"
                )
            continue
        by_name[manifest.name] = manifest
    resolver = DependencyResolver(available or {})
    issues.extend(resolver.find_version_conflicts(by_name.values()))

    # Detect contradictory requirements when no candidate version is installed.
    requirements: dict[str, list[tuple[str, str]]] = {}
    for manifest in by_name.values():
        for dep, spec in dict(manifest.dependencies or {}).items():
            requirements.setdefault(str(dep), []).append(
                (manifest.name, str(spec or "*"))
            )
    pool = set(by_name)
    if available:
        pool.update(str(name) for name in available)
    for dep, reqs in requirements.items():
        if dep in pool or len(reqs) < 2:
            continue
        specs = [spec for _requester, spec in reqs]
        candidates = _candidate_versions(specs)
        satisfiable = False
        for candidate in candidates:
            version = ".".join(str(part) for part in candidate) or "0"
            try:
                if all(satisfies(version, spec) for spec in specs):
                    satisfiable = True
                    break
            except DependencyError:
                continue
        if not satisfiable:
            detail = "; ".join(f"{requester} needs {spec}" for requester, spec in reqs)
            issues.append(
                f"version conflict for {dep}: no version satisfies all "
                f"requirements ({detail})"
            )
    return issues


def resolve_dependencies(manifest: Any, installed: Mapping[str, str] | None = None,
                         *, available: Mapping[str, str] | None = None,
                         auto_install: bool = False,
                         installer: Any = None) -> DependencyResolution:
    """Check dependencies and optionally install missing/incompatible ones.

    ``installer(name, spec) -> version`` is a port supplied by the plugin
    manager (or a test).  When ``auto_install`` is false the result simply
    reports what is missing.  When it is true but no installer is supplied the
    result is unsuccessful with an explanatory issue.
    """
    installed_map = {str(k): str(v) for k, v in (installed or {}).items()}
    check = check_plugin_dependencies(manifest, installed_map, available=available)
    resolution = DependencyResolution(
        ok=check.ok,
        check=check,
        installed=dict(installed_map),
        issues=list(check.issues),
        auto_install=bool(auto_install),
    )
    if check.ok:
        return resolution
    if not auto_install:
        return resolution
    if installer is None or not callable(installer):
        resolution.ok = False
        resolution.issues.append(
            "auto-install was requested but no dependency installer was provided"
        )
        return resolution

    problems = list(dict.fromkeys(check.missing + check.incompatible))
    installer_issues: list[str] = []
    for name in problems:
        spec = str((manifest.dependencies or {}).get(name, "*"))
        try:
            version = installer(name, spec)
        except Exception as exc:  # noqa: BLE001 - report, do not crash the manager
            installer_issues.append(
                f"auto-install of {name} {spec!r} failed: {type(exc).__name__}: {exc}"
            )
            continue
        if version is None:
            installer_issues.append(
                f"auto-install of {name} {spec!r} returned no version"
            )
            continue
        try:
            parse_version(str(version))
        except DependencyError as exc:
            installer_issues.append(
                f"auto-install of {name} reported invalid version {version!r}: {exc}"
            )
            continue
        installed_map[name] = str(version)
        resolution.actions.append(f"installed {name} {version} (required {spec})")
        resolution.installed = dict(installed_map)

    final = check_plugin_dependencies(manifest, installed_map, available=available)
    resolution.check = final
    resolution.ok = final.ok
    resolution.installed = dict(installed_map)
    resolution.issues = list(dict.fromkeys(installer_issues + final.issues))
    return resolution


class DependencyResolver:
    """Check plugin dependencies, order installation and detect conflicts."""

    def __init__(self, available: Mapping[str, str] | None = None):
        self._available: dict[str, str] = {str(k): str(v) for k, v in (available or {}).items()}

    # ---- available versions -------------------------------------------
    @property
    def available(self) -> dict[str, str]:
        return dict(self._available)

    def register_available(self, name: str, version: str) -> None:
        parse_version(version)
        self._available[str(name)] = str(version)

    def _pool(self, manifests: Iterable[Any] | None = None,
              available: Mapping[str, str] | None = None) -> dict[str, str]:
        pool = dict(self._available)
        if available:
            pool.update({str(k): str(v) for k, v in available.items()})
        for manifest in manifests or []:
            pool[manifest.name] = manifest.version
        return pool

    # ---- manifest checks ----------------------------------------------
    def check_manifest(self, manifest: Any, *, available: Mapping[str, str] | None = None,
                       manifests: Iterable[Any] | None = None) -> list[str]:
        """Return human-readable issues for one manifest (empty means OK)."""
        pool = self._pool(manifests, available)
        issues: list[str] = []
        for dep, spec in dict(manifest.dependencies or {}).items():
            if dep == manifest.name:
                issues.append(f"{manifest.name} depends on itself")
                continue
            if dep not in pool:
                issues.append(
                    f"{manifest.name} {manifest.version} requires {dep} {spec!r}, "
                    f"but {dep} is not available"
                )
                continue
            try:
                if not satisfies(pool[dep], spec):
                    issues.append(
                        f"{manifest.name} {manifest.version} requires {dep} {spec!r}, "
                        f"but available version is {pool[dep]}"
                    )
            except DependencyError as exc:
                issues.append(f"{manifest.name}: invalid requirement for {dep}: {exc}")
        return issues

    def check_all(self, manifests: Iterable[Any]) -> list[str]:
        """Check every manifest and report duplicate names/version conflicts."""
        items = list(manifests)
        issues: list[str] = []
        by_name: dict[str, Any] = {}
        for manifest in items:
            if manifest.name in by_name:
                other = by_name[manifest.name]
                if other.version != manifest.version:
                    issues.append(
                        f"version conflict: {manifest.name} is registered as both "
                        f"{other.version} and {manifest.version}"
                    )
                continue
            by_name[manifest.name] = manifest
        issues.extend(self.find_version_conflicts(by_name.values()))
        for manifest in by_name.values():
            issues.extend(self.check_manifest(manifest, manifests=by_name.values()))
        return issues

    def find_version_conflicts(self, manifests: Iterable[Any]) -> list[str]:
        """Report dependencies whose requirements cannot share one version."""
        items = list(manifests)
        requirements: dict[str, list[tuple[str, str]]] = {}
        for manifest in items:
            for dep, spec in dict(manifest.dependencies or {}).items():
                requirements.setdefault(dep, []).append((manifest.name, str(spec or "*")))
        pool = self._pool(items)
        conflicts: list[str] = []
        for dep, reqs in requirements.items():
            if dep not in pool:
                continue
            candidate = pool[dep]
            bad: list[str] = []
            for requester, spec in reqs:
                try:
                    if not satisfies(candidate, spec):
                        bad.append(f"{requester} needs {spec}")
                except DependencyError as exc:
                    bad.append(f"{requester} has an invalid spec ({exc})")
            if bad:
                conflicts.append(
                    f"version conflict for {dep}: available {candidate}, but " + "; ".join(bad)
                )
        return conflicts

    # ---- Phase 4 plugin-level helpers ---------------------------------
    def check_plugin_dependencies(self, manifest: Any,
                                  installed: Mapping[str, str] | None = None,
                                  *, available: Mapping[str, str] | None = None
                                  ) -> DependencyCheck:
        """Check one plugin against installed versions and this resolver's pool."""
        merged = dict(self._available)
        if available:
            merged.update({str(k): str(v) for k, v in available.items()})
        return check_plugin_dependencies(manifest, installed, available=merged)

    def check_version_conflict(self, manifests: Iterable[Any]) -> list[str]:
        """Report incompatible requirements + duplicate names with versions."""
        return check_version_conflict(manifests, available=self._available)

    def resolve_dependencies(self, manifest: Any,
                             installed: Mapping[str, str] | None = None, *,
                             auto_install: bool = False, installer: Any = None
                             ) -> DependencyResolution:
        """Check and optionally auto-install a plugin's dependencies."""
        return resolve_dependencies(
            manifest, installed, available=self._available,
            auto_install=auto_install, installer=installer,
        )

    # ---- ordering ------------------------------------------------------
    def resolve(self, manifests: Iterable[Any]) -> list[str]:
        """Return plugin names in dependency-first install order.

        Raises :class:`DependencyError` for missing/unsatisfied dependencies and
        :class:`DependencyCycleError` for cycles.
        """
        items = list(manifests)
        by_name: dict[str, Any] = {}
        for manifest in items:
            if manifest.name in by_name and by_name[manifest.name].version != manifest.version:
                raise VersionConflictError(
                    f"version conflict: {manifest.name} is registered as both "
                    f"{by_name[manifest.name].version} and {manifest.version}"
                )
            by_name.setdefault(manifest.name, manifest)
        issues = self.check_all(by_name.values())
        if issues:
            raise DependencyError("; ".join(issues))

        order: list[str] = []
        visiting: list[str] = []
        done: set[str] = set()

        def visit(name: str) -> None:
            if name in done:
                return
            if name in visiting:
                cycle = visiting[visiting.index(name):] + [name]
                raise DependencyCycleError("dependency cycle: " + " -> ".join(cycle))
            visiting.append(name)
            manifest = by_name[name]
            for dep in dict(manifest.dependencies or {}):
                if dep in by_name:
                    visit(dep)
            visiting.pop()
            done.add(name)
            order.append(name)

        for name in by_name:
            visit(name)
        return order

    def install_order(self, manifests: Iterable[Any]) -> list[Any]:
        """Like :meth:`resolve` but returns manifest objects in install order."""
        items = {m.name: m for m in manifests}
        return [items[name] for name in self.resolve(items.values())]


__all__ = [
    "parse_version",
    "compare_versions",
    "satisfies",
    "validate_spec",
    "DependencyCheck",
    "DependencyResolution",
    "check_plugin_dependencies",
    "check_version_conflict",
    "resolve_dependencies",
    "DependencyResolver",
]
