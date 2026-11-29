"""Metaformat v0 experimental semantic-fact engine.

Small, deliberately non-standardized substrate:
raw records + sparse relation sets -> attributable semantic facts.

No external dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Any, Callable, Iterable
import hashlib
import json
import re
from datetime import datetime, timezone


INHERITED_RELATIONS = {
    "origin",
    "modality",
    "affords",
    "authority_ref",
    "identity_by",
    "observed_at_by",
    "context",
}


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_id(value: Any) -> str:
    raw = canonical_json(value).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def parse_path(path: str) -> tuple[str, ...]:
    if path in ("", "/"):
        return ()
    if not path.startswith("/"):
        raise ValueError(f"absolute path required: {path!r}")
    return tuple(part for part in path.split("/") if part)


def display_path(path: tuple[str, ...]) -> str:
    return "/" + "/".join(path) if path else "/"


def resolve_path(base: tuple[str, ...], ref: str) -> tuple[str, ...]:
    """Resolve a filesystem-like ref against a possibly-wildcard base path."""
    if ref.startswith("/"):
        return parse_path(ref)

    out = list(base)
    for atom in ref.split("/"):
        if atom in ("", "."):
            continue
        if atom == "..":
            if not out:
                raise ValueError(f"cannot resolve {ref!r} above root")
            out.pop()
        else:
            out.append(atom)
    return tuple(out)


@dataclass(frozen=True)
class Locus:
    context: str
    path: tuple[str, ...]

    @classmethod
    def from_strings(cls, context: str, path: str) -> "Locus":
        return cls(context=context, path=parse_path(path))

    def resolve(self, ref: str) -> "Locus":
        return Locus(self.context, resolve_path(self.path, ref))

    def __str__(self) -> str:
        return f"{self.context}:{display_path(self.path)}"


@dataclass(frozen=True)
class ResolvedRelation:
    name: str
    value: Any
    relation_set_id: str
    pattern: tuple[str, ...]


@dataclass
class SemanticFact:
    subject: str | None
    concept: str
    raw_value: Any
    value: Any
    unit: str | None
    locus: Locus
    origin: Any = None
    modality: Any = None
    observed_at: Any = None
    captured_at: Any = None
    affords: Any = None
    authority_ref: Any = None
    derivation: dict[str, Any] = field(default_factory=dict)

    def coordinate(self) -> tuple[str | None, str]:
        return (self.subject, self.concept)

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["locus"] = {
            "context": self.locus.context,
            "path": display_path(self.locus.path),
        }
        return out


class NormalizerRegistry:
    def __init__(self) -> None:
        self._funcs: dict[str, Callable[[Any], Any]] = {}

    def register(self, name: str, fn: Callable[[Any], Any]) -> None:
        self._funcs[name] = fn

    def apply(self, name: str | None, value: Any) -> Any:
        if not name:
            return value
        if name not in self._funcs:
            raise KeyError(f"unknown normalizer: {name}")
        return self._funcs[name](value)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._funcs))


NORMALIZERS = NormalizerRegistry()


def _to_int(value: Any) -> int | None:
    if value in (None, "", "[not set]"):
        return None
    return int(value)


def _active_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    s = str(value).strip().lower()
    if s in {"active", "running", "true", "yes", "1"}:
        return True
    if s in {"inactive", "dead", "false", "no", "0"}:
        return False
    if s in {"unknown", "not_applicable", "not-applicable", ""}:
        return None
    return None


_SYSTEMCTL_PROBE_RE = re.compile(
    r"(?:^|\s)systemctl\s+--user\s+is-active\s+([^\s;]+)"
)


def _systemctl_probe_to_unit(value: Any) -> str | None:
    if not value:
        return None
    m = _SYSTEMCTL_PROBE_RE.search(str(value))
    return m.group(1) if m else None


NORMALIZERS.register("to:int", _to_int)
NORMALIZERS.register("runtime:active-bool", _active_bool)
NORMALIZERS.register("systemctl-probe:unit-id", _systemctl_probe_to_unit)


def _unix_to_iso(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat().replace("+00:00", "Z")


NORMALIZERS.register("time:unix-to-iso", _unix_to_iso)


def seal_relation_set(relation_set: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with a content ID over all fields except any prior id."""
    body = {k: v for k, v in relation_set.items() if k != "id"}
    out = dict(body)
    out["id"] = content_id(body)
    return out


def expand_relation_set(relation_set: dict[str, Any]) -> list[ResolvedRelation]:
    rs = seal_relation_set(relation_set)
    base = parse_path(rs["base"]["path"])
    rows: list[ResolvedRelation] = []
    for ref, relations in rs.get("relations", {}).items():
        pattern = resolve_path(base, ref)
        for relation in relations:
            if not isinstance(relation, (list, tuple)) or len(relation) != 2:
                raise ValueError(f"relation must be [name, value], got {relation!r}")
            name, value = relation
            rows.append(
                ResolvedRelation(
                    name=str(name),
                    value=value,
                    relation_set_id=rs["id"],
                    pattern=pattern,
                )
            )
    return rows


def _atom_matches(pattern_atom: str, concrete_atom: str) -> bool:
    return pattern_atom == "*" or pattern_atom == concrete_atom


def path_matches(
    pattern: tuple[str, ...],
    concrete: tuple[str, ...],
    *,
    prefix: bool = False,
) -> bool:
    if prefix:
        if len(pattern) > len(concrete):
            return False
    elif len(pattern) != len(concrete):
        return False

    return all(
        _atom_matches(p, c)
        for p, c in zip(pattern, concrete)
    )


def concrete_prefix_for_pattern(
    pattern: tuple[str, ...],
    concrete: tuple[str, ...],
) -> tuple[str, ...]:
    if not path_matches(pattern, concrete, prefix=True):
        raise ValueError("pattern is not a prefix match")
    return concrete[: len(pattern)]


def walk_nodes(value: Any, path: tuple[str, ...] = ()) -> Iterable[tuple[tuple[str, ...], Any]]:
    yield path, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from walk_nodes(child, path + (str(key),))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk_nodes(child, path + (str(index),))


def get_at_path(value: Any, path: tuple[str, ...]) -> Any:
    cur = value
    for atom in path:
        if isinstance(cur, list):
            cur = cur[int(atom)]
        elif isinstance(cur, dict):
            cur = cur[atom]
        else:
            raise KeyError(display_path(path))
    return cur


def relations_for_path(
    relations: list[ResolvedRelation],
    path: tuple[str, ...],
) -> list[ResolvedRelation]:
    out: list[ResolvedRelation] = []
    for rel in relations:
        if rel.name in INHERITED_RELATIONS:
            if path_matches(rel.pattern, path, prefix=True):
                out.append(rel)
        elif path_matches(rel.pattern, path, prefix=False):
            out.append(rel)
    return out


def _values(rels: Iterable[ResolvedRelation], name: str) -> list[Any]:
    return [r.value for r in rels if r.name == name]


def _most_specific_relation(
    relations: list[ResolvedRelation],
    path: tuple[str, ...],
    name: str,
) -> ResolvedRelation | None:
    candidates = [
        r
        for r in relations
        if r.name == name and path_matches(r.pattern, path, prefix=True)
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda r: len(r.pattern), reverse=True)
    return candidates[0]


def _most_specific_identity_relation(
    relations: list[ResolvedRelation],
    path: tuple[str, ...],
) -> ResolvedRelation | None:
    return _most_specific_relation(relations, path, "identity_by")


def _value_from_pointer_relation(
    raw: Any,
    relation: ResolvedRelation | None,
    concrete_path: tuple[str, ...],
    normalizers: NormalizerRegistry,
) -> Any:
    if relation is None:
        return None
    spec = relation.value
    if isinstance(spec, str):
        spec = {"path": spec}
    if not isinstance(spec, dict) or "path" not in spec:
        raise ValueError(f"pointer relation expects string or mapping with path: {spec!r}")
    base = concrete_prefix_for_pattern(relation.pattern, concrete_path)
    target_path = resolve_path(base, spec["path"])
    try:
        value = get_at_path(raw, target_path)
    except (KeyError, IndexError, ValueError, TypeError):
        return None
    return normalizers.apply(spec.get("normalize"), value)


def _subject_from_identity(
    raw: Any,
    relation: ResolvedRelation | None,
    concrete_path: tuple[str, ...],
    normalizers: NormalizerRegistry,
) -> str | None:
    if relation is None:
        return None

    spec = relation.value
    if isinstance(spec, str):
        spec = {"path": spec}
    if not isinstance(spec, dict) or "path" not in spec:
        raise ValueError(f"identity_by expects string or mapping with path: {spec!r}")

    base = concrete_prefix_for_pattern(relation.pattern, concrete_path)
    identity_path = resolve_path(base, spec["path"])
    try:
        identity = get_at_path(raw, identity_path)
    except (KeyError, IndexError, ValueError, TypeError):
        return None

    identity = normalizers.apply(spec.get("normalize"), identity)
    if identity in (None, ""):
        return None
    prefix = spec.get("prefix", "")
    return f"{prefix}{identity}"


def emit_facts(
    raw: Any,
    relation_sets: Iterable[dict[str, Any]],
    *,
    context: str,
    normalizers: NormalizerRegistry = NORMALIZERS,
    observed_at: Any = None,
    captured_at: Any = None,
) -> list[SemanticFact]:
    """Emit attributed semantic facts for every node carrying an exact means relation."""
    expanded: list[ResolvedRelation] = []
    relation_set_ids: list[str] = []

    for rs in relation_sets:
        sealed = seal_relation_set(rs)
        if sealed["base"]["context"] != context:
            continue
        relation_set_ids.append(sealed["id"])
        expanded.extend(expand_relation_set(sealed))

    facts: list[SemanticFact] = []

    for path, raw_value in walk_nodes(raw):
        applicable = relations_for_path(expanded, path)
        means = [
            r for r in applicable
            if r.name == "means" and path_matches(r.pattern, path)
        ]
        if not means:
            continue

        exact = [r for r in applicable if path_matches(r.pattern, path)]
        normalizer_names = _values(exact, "normalize")
        unit_values = _values(exact, "unit")

        normalized = raw_value
        applied_normalizers: list[str] = []
        for normalizer_name in normalizer_names:
            normalized = normalizers.apply(str(normalizer_name), normalized)
            applied_normalizers.append(str(normalizer_name))

        identity_relation = _most_specific_identity_relation(expanded, path)
        subject = _subject_from_identity(
            raw, identity_relation, path, normalizers
        )
        observed_relation = _most_specific_relation(expanded, path, "observed_at_by")
        fact_observed_at = _value_from_pointer_relation(
            raw, observed_relation, path, normalizers
        )
        if fact_observed_at is None:
            fact_observed_at = observed_at if observed_at is not None else captured_at

        origins = _values(applicable, "origin")
        modalities = _values(applicable, "modality")
        affordances = _values(applicable, "affords")
        authorities = _values(applicable, "authority_ref")

        relevant_ids = sorted({r.relation_set_id for r in applicable})

        for means_relation in means:
            facts.append(
                SemanticFact(
                    subject=subject,
                    concept=str(means_relation.value),
                    raw_value=raw_value,
                    value=normalized,
                    unit=str(unit_values[-1]) if unit_values else None,
                    locus=Locus(context=context, path=path),
                    origin=origins[-1] if origins else None,
                    modality=modalities[-1] if modalities else None,
                    observed_at=fact_observed_at,
                    captured_at=captured_at,
                    affords=affordances[-1] if affordances else None,
                    authority_ref=authorities[-1] if authorities else None,
                    derivation={
                        "relation_set_ids": relevant_ids,
                        "normalizers": applied_normalizers,
                        "raw_path": display_path(path),
                    },
                )
            )

    return facts


def group_by_coordinate(
    facts: Iterable[SemanticFact],
) -> dict[tuple[str | None, str], list[SemanticFact]]:
    out: dict[tuple[str | None, str], list[SemanticFact]] = {}
    for fact in facts:
        out.setdefault(fact.coordinate(), []).append(fact)
    return out


def join_on_coordinate(
    left: Iterable[SemanticFact],
    right: Iterable[SemanticFact],
) -> list[dict[str, Any]]:
    li = group_by_coordinate(left)
    ri = group_by_coordinate(right)
    rows: list[dict[str, Any]] = []
    for coordinate in sorted(set(li) & set(ri), key=lambda x: (str(x[0]), x[1])):
        for a in li[coordinate]:
            for b in ri[coordinate]:
                rows.append(
                    {
                        "subject": coordinate[0],
                        "concept": coordinate[1],
                        "left": a.value,
                        "right": b.value,
                        "agreement": a.value == b.value,
                        "left_origin": a.origin,
                        "right_origin": b.origin,
                        "left_observed_at": a.observed_at,
                        "right_observed_at": b.observed_at,
                        "left_captured_at": a.captured_at,
                        "right_captured_at": b.captured_at,
                        "left_locus": str(a.locus),
                        "right_locus": str(b.locus),
                    }
                )
    return rows
