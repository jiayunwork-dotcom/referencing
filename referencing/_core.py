from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from enum import Enum
from typing import Any, ClassVar, Generic, Protocol, cast
from urllib.parse import unquote, urldefrag, urljoin, urlparse

from attrs import evolve, field
from rpds import HashTrieMap, HashTrieSet, List

try:
    from typing_extensions import TypeVar
except ImportError:  # pragma: no cover
    from typing import TypeVar

from referencing import exceptions
from referencing._attrs import frozen
from referencing.typing import URI, Anchor as AnchorType, D, Mapping, Retrieve

EMPTY_UNCRAWLED: HashTrieSet[URI] = HashTrieSet()
EMPTY_PREVIOUS_RESOLVERS: List[URI] = List()
EMPTY_IMPORTS: HashTrieSet[URI] = HashTrieSet()


class _Unset(Enum):
    """
    What sillyness...
    """

    SENTINEL = 1


_UNSET = _Unset.SENTINEL


class _MaybeInSubresource(Protocol[D]):
    def __call__(
        self,
        segments: Sequence[int | str],
        resolver: Resolver[D],
        subresource: Resource[D],
    ) -> Resolver[D]: ...


def _detect_or_error(contents: D) -> Specification[D]:
    if not isinstance(contents, Mapping):
        raise exceptions.CannotDetermineSpecification(contents)

    jsonschema_dialect_id = contents.get("$schema")  # type: ignore[reportUnknownMemberType]
    if not isinstance(jsonschema_dialect_id, str):
        raise exceptions.CannotDetermineSpecification(contents)

    from referencing.jsonschema import specification_with

    return specification_with(jsonschema_dialect_id)


def _detect_or_default(
    default: Specification[D],
) -> Callable[[D], Specification[D]]:
    def _detect(contents: D) -> Specification[D]:
        if not isinstance(contents, Mapping):
            return default

        jsonschema_dialect_id = contents.get("$schema")  # type: ignore[reportUnknownMemberType]
        if jsonschema_dialect_id is None:
            return default

        from referencing.jsonschema import specification_with

        return specification_with(
            jsonschema_dialect_id,  # type: ignore[reportUnknownArgumentType]
            default=default,
        )

    return _detect


class _SpecificationDetector:
    def __get__(
        self,
        instance: Specification[D] | None,
        cls: type[Specification[D]],
    ) -> Callable[[D], Specification[D]]:
        if instance is None:
            return _detect_or_error
        else:
            return _detect_or_default(instance)


@frozen
class Specification(Generic[D]):
    """
    A specification which defines referencing behavior.

    The various methods of a `Specification` allow for varying referencing
    behavior across JSON Schema specification versions, etc.
    """

    #: A short human-readable name for the specification, used for debugging.
    name: str

    #: Find the ID of a given document.
    id_of: Callable[[D], URI | None]

    #: Retrieve the subresources of the given document (without traversing into
    #: the subresources themselves).
    subresources_of: Callable[[D], Iterable[D]]

    #: While resolving a JSON pointer, conditionally enter a subresource
    #: (if e.g. we have just entered a keyword whose value is a subresource)
    maybe_in_subresource: _MaybeInSubresource[D]

    #: Retrieve the anchors contained in the given document.
    _anchors_in: Callable[
        [Specification[D], D],
        Iterable[AnchorType[D]],
    ] = field(alias="anchors_in")

    #: An opaque specification where resources have no subresources
    #: nor internal identifiers.
    OPAQUE: ClassVar[Specification[Any]]

    #: Attempt to discern which specification applies to the given contents.
    #:
    #: May be called either as an instance method or as a class method, with
    #: slightly different behavior in the following case:
    #:
    #: Recall that not all contents contains enough internal information about
    #: which specification it is written for -- the JSON Schema ``{}``,
    #: for instance, is valid under many different dialects and may be
    #: interpreted as any one of them.
    #:
    #: When this method is used as an instance method (i.e. called on a
    #: specific specification), that specification is used as the default
    #: if the given contents are unidentifiable.
    #:
    #: On the other hand when called as a class method, an error is raised.
    #:
    #: To reiterate, ``DRAFT202012.detect({})`` will return ``DRAFT202012``
    #: whereas the class method ``Specification.detect({})`` will raise an
    #: error.
    #:
    #: (Note that of course ``DRAFT202012.detect(...)`` may return some other
    #: specification when given a schema which *does* identify as being for
    #: another version).
    #:
    #: Raises:
    #:
    #:     `CannotDetermineSpecification`
    #:
    #:         if the given contents don't have any discernible
    #:         information which could be used to guess which
    #:         specification they identify as
    detect = _SpecificationDetector()

    def __repr__(self) -> str:
        return f"<Specification name={self.name!r}>"

    def anchors_in(self, contents: D):
        """
        Retrieve the anchors contained in the given document.
        """
        return self._anchors_in(self, contents)

    def create_resource(self, contents: D) -> Resource[D]:
        """
        Create a resource which is interpreted using this specification.
        """
        return Resource(contents=contents, specification=self)


Specification.OPAQUE = Specification(
    name="opaque",
    id_of=lambda contents: None,
    subresources_of=lambda contents: [],
    anchors_in=lambda specification, contents: [],
    maybe_in_subresource=lambda segments, resolver, subresource: resolver,
)


@frozen
class Resource(Generic[D]):
    r"""
    A document (deserialized JSON) with a concrete interpretation under a spec.

    In other words, a Python object, along with an instance of `Specification`
    which describes how the document interacts with referencing -- both
    internally (how it refers to other `Resource`\ s) and externally (how it
    should be identified such that it is referenceable by other documents).
    """

    contents: D
    _specification: Specification[D] = field(alias="specification")

    @classmethod
    def from_contents(
        cls,
        contents: D,
        default_specification: (
            type[Specification[D]] | Specification[D]
        ) = Specification,
    ) -> Resource[D]:
        """
        Create a resource guessing which specification applies to the contents.

        Raises:

            `CannotDetermineSpecification`

                if the given contents don't have any discernible
                information which could be used to guess which
                specification they identify as

        """
        specification = default_specification.detect(contents)
        return specification.create_resource(contents=contents)

    @classmethod
    def opaque(cls, contents: D) -> Resource[D]:
        """
        Create an opaque `Resource` -- i.e. one with opaque specification.

        See `Specification.OPAQUE` for details.
        """
        return Specification.OPAQUE.create_resource(contents=contents)

    def id(self) -> URI | None:
        """
        Retrieve this resource's (specification-specific) identifier.
        """
        id = self._specification.id_of(self.contents)
        if id is None:
            return
        return id.rstrip("#")

    def subresources(self) -> Iterable[Resource[D]]:
        """
        Retrieve this resource's subresources.
        """
        return (
            Resource.from_contents(
                each,
                default_specification=self._specification,
            )
            for each in self._specification.subresources_of(self.contents)
        )

    def anchors(self) -> Iterable[AnchorType[D]]:
        """
        Retrieve this resource's (specification-specific) identifier.
        """
        return self._specification.anchors_in(self.contents)

    def pointer(self, pointer: str, resolver: Resolver[D]) -> Resolved[D]:
        """
        Resolve the given JSON pointer.

        Raises:

            `exceptions.PointerToNowhere`

                if the pointer points to a location not present in the document

        """
        if not pointer:
            return Resolved(contents=self.contents, resolver=resolver)

        contents = self.contents
        segments: list[int | str] = []
        for segment in unquote(pointer[1:]).split("/"):
            if isinstance(contents, Sequence):
                segment = int(segment)
            else:
                segment = segment.replace("~1", "/").replace("~0", "~")
            try:
                contents = contents[segment]  # type: ignore[reportUnknownArgumentType]
            except LookupError as lookup_error:
                error = exceptions.PointerToNowhere(ref=pointer, resource=self)
                raise error from lookup_error

            segments.append(segment)
            last = resolver
            resolver = self._specification.maybe_in_subresource(
                segments=segments,
                resolver=resolver,
                subresource=self._specification.create_resource(contents),
            )
            if resolver is not last:
                segments = []
        return Resolved(contents=contents, resolver=resolver)  # type: ignore[reportUnknownArgumentType]


def _fail_to_retrieve(uri: URI):
    raise exceptions.NoSuchResource(ref=uri)


def _validate_imported_uri(uri: URI) -> URI:
    """
    Ensure an imported URI is absolute and fragmentless, normalizing it.
    """
    uri, fragment = urldefrag(uri)
    if fragment:
        raise ValueError(  # noqa: TRY003
            f"Imported URIs must not contain fragments: {uri}#{fragment}.",
        )
    if not urlparse(uri).scheme:
        raise ValueError(  # noqa: TRY003
            f"Imported URIs must be absolute URIs. Got: {uri!r}.",
        )
    return uri


def _json_same(left: Any, right: Any) -> bool:
    """
    Compare two JSON values for equality of both value and JSON type.

    Ordinary Python equality conflates e.g. ``True`` with ``1`` (and
    ``1`` with ``1.0``), which would let two distinct JSON definitions be
    silently shared under one URI.  A strict merge only shares a name when
    the two definitions are the same JSON value *and* the same JSON type,
    compared recursively (JSON objects are unordered).
    """
    if type(left) is not type(right):
        return False
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        left_mapping = cast("Mapping[Any, Any]", left)
        right_mapping = cast("Mapping[Any, Any]", right)
        if left_mapping.keys() != right_mapping.keys():
            return False
        return all(
            _json_same(left_mapping[key], right_mapping[key])
            for key in left_mapping
        )
    if isinstance(left, Sequence) and not isinstance(left, (str, bytes)):
        left_sequence = cast("Sequence[Any]", left)
        right_sequence = cast("Sequence[Any]", right)
        return len(left_sequence) == len(right_sequence) and all(
            _json_same(each_left, each_right)
            for each_left, each_right in zip(left_sequence, right_sequence)
        )
    return left == right


@frozen
class Registry(Mapping[URI, Resource[D]]):
    r"""
    A registry of `Resource`\ s, each identified by their canonical URIs.

    Registries store a collection of in-memory resources, and optionally
    enable additional resources which may be stored elsewhere (e.g. in a
    database, a separate set of files, over the network, etc.).

    They also lazily walk their known resources, looking for subresources
    within them. In other words, subresources contained within any added
    resources will be retrievable via their own IDs (though this discovery of
    subresources will be delayed until necessary).

    Registries are immutable, and their methods return new instances of the
    registry with the additional resources added to them.

    The ``retrieve`` argument can be used to configure retrieval of resources
    dynamically, either over the network, from a database, or the like.
    Pass it a callable which will be called if any URI not present in the
    registry is accessed. It must either return a `Resource` or else raise a
    `NoSuchResource` exception indicating that the resource does not exist
    even according to the retrieval logic.
    """

    _resources: HashTrieMap[URI, Resource[D]] = field(
        default=HashTrieMap(),
        converter=HashTrieMap.convert,  # type: ignore[reportGeneralTypeIssues]
        alias="resources",
    )
    _anchors: HashTrieMap[tuple[URI, str], AnchorType[D]] = HashTrieMap()
    _uncrawled: HashTrieSet[URI] = EMPTY_UNCRAWLED
    _retrieve: Retrieve[D] = field(default=_fail_to_retrieve, alias="retrieve")
    #: Whether additions (e.g. documents fetched along a resolution chain)
    #: must be checked for strict conflicts with the existing namespace.
    _strict: bool = field(default=False, alias="strict")
    #: Fragmentless URIs whose resource definitions conflict in a strict merge.
    _conflicts: HashTrieMap[URI, exceptions.RegistryConflict] = field(
        default=HashTrieMap(),
        alias="conflicts",
    )
    #: ``(base URI, anchor name)`` keys whose anchor definitions conflict.
    _anchor_conflicts: HashTrieMap[
        tuple[URI, str],
        exceptions.RegistryConflict,
    ] = field(default=HashTrieMap(), alias="anchor_conflicts")

    def conflict_for(
        self,
        uri: URI,
    ) -> exceptions.RegistryConflict | None:
        """
        Return the strict-merge conflict recorded for a resource URI.

        Strict merges record conflicts lazily rather than failing `combine`;
        resolution paths which do not go through `Registry.__getitem__`
        (e.g. a JSON Pointer entering a subresource) use this to check an
        address.
        """
        return self._conflicts.get(uri.rstrip("#"))

    def __getitem__(self, uri: URI) -> Resource[D]:
        """
        Return the (already crawled) `Resource` identified by the given URI.
        """
        key = uri.rstrip("#")
        conflict = self.conflict_for(key)
        if conflict is not None:
            raise conflict
        try:
            return self._resources[key]
        except KeyError:
            raise exceptions.NoSuchResource(ref=uri) from None

    def __iter__(self) -> Iterator[URI]:
        """
        Iterate over all crawled URIs in the registry.
        """
        return iter(self._resources)

    def __len__(self) -> int:
        """
        Count the total number of fully crawled resources in this registry.
        """
        return len(self._resources)

    def __rmatmul__(
        self,
        new: Resource[D] | Iterable[Resource[D]],
    ) -> Registry[D]:
        """
        Create a new registry with resource(s) added using their internal IDs.

        Resources must have a internal IDs (e.g. the :kw:`$id` keyword in
        modern JSON Schema versions), otherwise an error will be raised.

        Both a single resource as well as an iterable of resources works, i.e.:

            * ``resource @ registry`` or

            * ``[iterable, of, multiple, resources] @ registry``

        which -- again, assuming the resources have internal IDs -- is
        equivalent to calling `Registry.with_resources` as such:

        .. code:: python

            registry.with_resources(
                (resource.id(), resource) for resource in new_resources
            )

        Raises:

            `NoInternalID`

                if the resource(s) in fact do not have IDs

        """
        if isinstance(new, Resource):
            new = (new,)

        resources = self._resources
        uncrawled = self._uncrawled
        for resource in new:
            id = resource.id()
            if id is None:
                raise exceptions.NoInternalID(resource=resource)
            uncrawled = uncrawled.insert(id)
            resources = resources.insert(id, resource)
        return evolve(self, resources=resources, uncrawled=uncrawled)

    def __repr__(self) -> str:
        size = len(self)
        pluralized = "resource" if size == 1 else "resources"
        if self._uncrawled:
            uncrawled = len(self._uncrawled)
            if uncrawled == size:
                summary = f"uncrawled {pluralized}"
            else:
                summary = f"{pluralized}, {uncrawled} uncrawled"
        else:
            summary = f"{pluralized}"
        return f"<Registry ({size} {summary})>"

    def get_or_retrieve(self, uri: URI) -> Retrieved[D, Resource[D]]:
        """
        Get a resource from the registry, crawling or retrieving if necessary.

        May involve crawling to find the given URI if it is not already known,
        so the returned object is a `Retrieved` object which contains both the
        resource value as well as the registry which ultimately contained it.
        """
        conflict = self.conflict_for(uri)
        if conflict is not None:
            raise conflict

        resource = self._resources.get(uri)
        if resource is not None:
            return Retrieved(registry=self, value=resource)

        registry = self.crawl()
        resource = registry._resources.get(uri)
        if resource is not None:
            return Retrieved(registry=registry, value=resource)

        try:
            resource = registry._retrieve(uri)
        except (
            exceptions.CannotDetermineSpecification,
            exceptions.NoSuchResource,
        ):
            raise
        except Exception as error:
            raise exceptions.Unretrievable(ref=uri) from error
        else:
            if registry._strict:
                conflict = Registry._strict_addition_conflict(
                    registry,
                    uri,
                    resource,
                )
                if conflict is not None:
                    # Discard the fetched document entirely: the registry
                    # returned to callers (and the one held by any resolver)
                    # is unchanged, so none of the document's new addresses
                    # or anchors become available.
                    raise conflict
            registry = registry.with_resource(uri, resource)
            return Retrieved(registry=registry, value=resource)

    def remove(self, uri: URI):
        """
        Return a registry with the resource identified by a given URI removed.
        """
        if uri not in self._resources:
            raise exceptions.NoSuchResource(ref=uri)

        return evolve(
            self,
            resources=self._resources.remove(uri),
            uncrawled=self._uncrawled.discard(uri),
            anchors=HashTrieMap(
                (k, v) for k, v in self._anchors.items() if k[0] != uri
            ),
        )

    def anchor(self, uri: URI, name: str):
        """
        Retrieve a given anchor from a resource which must already be crawled.
        """
        anchor_key = (uri, name)
        conflict = self._anchor_conflicts.get(anchor_key)
        if conflict is not None:
            raise conflict

        value = self._anchors.get(anchor_key)
        if value is not None:
            return Retrieved(value=value, registry=self)

        registry = self.crawl()
        value = registry._anchors.get(anchor_key)
        if value is not None:
            return Retrieved(value=value, registry=registry)

        resource = self[uri]
        canonical_uri = resource.id()
        if canonical_uri is not None:
            canonical_key = (canonical_uri, name)
            conflict = registry._anchor_conflicts.get(canonical_key)
            if conflict is not None:
                raise conflict
            value = registry._anchors.get(canonical_key)
            if value is not None:
                return Retrieved(value=value, registry=registry)

        if "/" in name:
            raise exceptions.InvalidAnchor(
                ref=uri,
                resource=resource,
                anchor=name,
            )
        raise exceptions.NoSuchAnchor(ref=uri, resource=resource, anchor=name)

    def contents(self, uri: URI) -> D:
        """
        Retrieve the (already crawled) contents identified by the given URI.
        """
        return self[uri].contents

    def crawl(self) -> Registry[D]:
        """
        Crawl all added resources, discovering subresources.
        """
        resources = self._resources
        anchors = self._anchors
        uncrawled = [(uri, resources[uri]) for uri in self._uncrawled]
        while uncrawled:
            uri, resource = uncrawled.pop()

            id = resource.id()
            if id is not None:
                uri = urljoin(uri, id)
                resources = resources.insert(uri, resource)
            for each in resource.anchors():
                anchors = anchors.insert((uri, each.name), each)
            uncrawled.extend((uri, each) for each in resource.subresources())
        return evolve(
            self,
            resources=resources,
            anchors=anchors,
            uncrawled=EMPTY_UNCRAWLED,
        )

    def with_resource(self, uri: URI, resource: Resource[D]):
        """
        Add the given `Resource` to the registry, without crawling it.
        """
        return self.with_resources([(uri, resource)])

    def with_resources(
        self,
        pairs: Iterable[tuple[URI, Resource[D]]],
    ) -> Registry[D]:
        r"""
        Add the given `Resource`\ s to the registry, without crawling them.
        """
        resources = self._resources
        uncrawled = self._uncrawled
        for uri, resource in pairs:
            # Empty fragment URIs are equivalent to URIs without the fragment.
            # TODO: Is this true for non JSON Schema resources? Probably not.
            uri = uri.rstrip("#")
            uncrawled = uncrawled.insert(uri)
            resources = resources.insert(uri, resource)
        return evolve(self, resources=resources, uncrawled=uncrawled)

    def with_contents(
        self,
        pairs: Iterable[tuple[URI, D]],
        **kwargs: Any,
    ) -> Registry[D]:
        r"""
        Add the given contents to the registry, autodetecting when necessary.
        """
        return self.with_resources(
            (uri, Resource.from_contents(each, **kwargs))
            for uri, each in pairs
        )

    def combine(
        self,
        *registries: Registry[D],
        strict: bool = False,
    ) -> Registry[D]:
        """
        Combine together one or more other registries, producing a unified one.

        By default (or when ``strict=False``) this is a last-wins merge: the
        mappings of the later registries override those of earlier ones,
        exactly as in previous releases.

        When ``strict=True``, every resource address (both registration URIs
        and declared ``$id`` values, with relative ``$id`` values expanded
        against their enclosing base) and every anchor is compared across
        all of the merged registries.  Two resources may share a fragmentless
        URI only when their JSON contents are identical in value *and* type;
        and two different subschemas may not declare the same ``$anchor`` or
        ``$dynamicAnchor`` under the same base URI -- even when those
        subschemas have no ``$id`` of their own.

        Conflicts are recorded on the returned registry rather than silently
        resolving to one side: every access to a conflicting resource or
        anchor (including through JSON Pointers and dynamic-anchor scope
        lookup) raises `exceptions.RegistryConflict`, whilst non-conflicting
        targets remain fully usable.  The conclusion is independent of the
        order in which registries are combined and of whether any input was
        crawled first.  Combining never invokes a retrieval callback.

        A strict registry also checks documents fetched on demand along a
        resolution chain: a fetched document which introduces a resource or
        anchor conflicting with the definitions already in the chain raises
        `exceptions.RegistryConflict` atomically, and none of the document's
        new addresses or anchors are added.
        """
        if not strict:
            return self._combine_last_wins(registries)

        merged = self._combine_last_wins(registries)
        conflicts, anchor_conflicts = Registry._strict_conflict_maps(
            (self, *registries),
        )
        return evolve(
            merged,
            strict=True,
            conflicts=conflicts,
            anchor_conflicts=anchor_conflicts,
        )

    @staticmethod
    def _expanded_namespace(
        registry: Registry[D],
    ) -> tuple[
        HashTrieMap[URI, Resource[D]],
        HashTrieMap[tuple[URI, str], AnchorType[D]],
    ]:
        """
        Return a registry's fully expanded resource and anchor maps.

        This is exactly the namespace `Registry.crawl` produces
        (registration addresses together with declared ``$id`` values,
        relative ones resolved against their enclosing base, and anchors
        keyed under the base URI of the resource which declares them).
        Crawling never invokes a retrieval callback.
        """
        crawled = registry.crawl()
        return crawled._resources, crawled._anchors

    @staticmethod
    def _strict_conflict_maps(
        registries: Iterable[Registry[D]],
    ) -> tuple[
        HashTrieMap[URI, exceptions.RegistryConflict],
        HashTrieMap[tuple[URI, str], exceptions.RegistryConflict],
    ]:
        """
        Analyze the expanded namespaces of the given registries.

        Returns the conflicts found at resource URIs and at
        ``(URI, name)`` anchor keys.  The result depends only on the union
        of all claims, so it is independent of merge order and of whether
        any input was crawled beforehand.  Equal definitions (same JSON
        value and type) are shared rather than reported.
        """
        resource_claims: dict[URI, list[Resource[D]]] = {}
        anchor_claims: dict[tuple[URI, str], list[AnchorType[D]]] = {}
        for registry in registries:
            resources, anchors = Registry._expanded_namespace(registry)
            for uri, resource in resources.items():
                resource_claims.setdefault(uri, []).append(resource)
            for key, anchor in anchors.items():
                anchor_claims.setdefault(key, []).append(anchor)

        conflicts: HashTrieMap[URI, exceptions.RegistryConflict] = (
            HashTrieMap()
        )
        for uri, claims in resource_claims.items():
            definition = claims[0].contents
            if any(
                not _json_same(definition, each.contents)
                for each in claims[1:]
            ):
                conflicts = conflicts.insert(
                    uri,
                    exceptions.RegistryConflict(ref=uri),
                )

        anchor_conflicts: HashTrieMap[
            tuple[URI, str],
            exceptions.RegistryConflict,
        ] = HashTrieMap()
        for key, claims in anchor_claims.items():
            uri, name = key
            definition = claims[0].resource.contents
            if any(
                not _json_same(definition, each.resource.contents)
                for each in claims[1:]
            ):
                anchor_conflicts = anchor_conflicts.insert(
                    key,
                    exceptions.RegistryConflict(ref=f"{uri}#{name}"),
                )

        return conflicts, anchor_conflicts

    @staticmethod
    def _strict_addition_conflict(
        existing: Registry[D],
        uri: URI,
        resource: Resource[D],
    ) -> exceptions.RegistryConflict | None:
        """
        Check a newly retrieved document against an already-expanded registry.

        The document is expanded on its own (its top-level address ``uri``
        together with every subresource addressed by an ``$id`` and every
        anchor it exposes).  A conflict with any definition already in the
        chain is returned; the caller is responsible for discarding the
        document so that none of its new names become available.
        """
        added_resources, added_anchors = Registry._expanded_namespace(
            Registry[D]().with_resource(uri, resource),
        )
        for added_uri, added_resource in added_resources.items():
            current = existing._resources.get(added_uri)
            if current is not None and not _json_same(
                current.contents,
                added_resource.contents,
            ):
                return exceptions.RegistryConflict(ref=added_uri)

        for key, added_anchor in added_anchors.items():
            current_anchor = existing._anchors.get(key)
            if current_anchor is None:
                continue
            anchor_uri, name = key
            if not _json_same(
                current_anchor.resource.contents,
                added_anchor.resource.contents,
            ):
                return exceptions.RegistryConflict(
                    ref=f"{anchor_uri}#{name}",
                )

        return None

    def _combine_last_wins(
        self,
        registries: tuple[Registry[D], ...],
    ) -> Registry[D]:
        """
        The historical, order-dependent last-wins combination behavior.
        """
        if registries == (self,):
            return self
        resources = self._resources
        anchors = self._anchors
        uncrawled = self._uncrawled
        retrieve = self._retrieve
        for registry in registries:
            resources = resources.update(registry._resources)
            anchors = anchors.update(registry._anchors)
            uncrawled = uncrawled.update(registry._uncrawled)

            if registry._retrieve is not _fail_to_retrieve:
                if registry._retrieve is not retrieve is not _fail_to_retrieve:
                    raise ValueError(  # noqa: TRY003
                        "Cannot combine registries with conflicting retrieval "
                        "functions.",
                    )
                retrieve = registry._retrieve
        return evolve(
            self,
            anchors=anchors,
            resources=resources,
            uncrawled=uncrawled,
            retrieve=retrieve,
        )

    def resolver(
        self,
        base_uri: URI = "",
        *,
        shared: Registry[D] | None = None,
        imports: Iterable[URI] = (),
    ) -> Resolver[D]:
        r"""
        Return a `Resolver` which resolves references against this registry.

        If ``shared`` is provided, it must be another `Registry` whose
        resources are considered *shared* (e.g. a set of reviewed
        resources reused across otherwise-independent registries).
        ``imports`` must then be an iterable of absolute URIs (without
        fragments) which are *imported* from the shared registry:
        references which resolve to one of those URIs are looked up in
        the shared registry rather than in this one, and any further
        references along that resolution chain are resolved against the
        shared registry alone.

        References to any other URI, as well as empty references and
        plain fragments, resolve against this registry as usual, and
        neither registry falls back to the other for URIs it does not
        contain.

        Raises:

            `ValueError`

                if ``imports`` are provided without a shared registry,
                or if an imported URI is not absolute or contains a
                fragment

        """
        imports = tuple(imports)
        if imports:
            if shared is None:
                raise ValueError(  # noqa: TRY003
                    "Cannot declare imports without providing a shared "
                    "registry.",
                )
            imports = HashTrieSet(
                _validate_imported_uri(each) for each in imports
            )
        else:
            imports = EMPTY_IMPORTS
        return Resolver(
            base_uri=base_uri,
            registry=self,
            shared=shared,
            imports=imports,
        )

    def resolver_with_root(self, resource: Resource[D]) -> Resolver[D]:
        """
        Return a `Resolver` with a specific root resource.
        """
        uri = resource.id() or ""
        return Resolver(
            base_uri=uri,
            registry=self.with_resource(uri, resource),
        )


#: An anchor or resource.
AnchorOrResource = TypeVar(
    "AnchorOrResource",
    AnchorType[Any],
    Resource[Any],
    default=Resource[Any],
)


@frozen
class Retrieved(Generic[D, AnchorOrResource]):
    """
    A value retrieved from a `Registry`.
    """

    value: AnchorOrResource
    registry: Registry[D]


@frozen
class Resolved(Generic[D]):
    """
    A reference resolved to its contents by a `Resolver`.
    """

    contents: D
    resolver: Resolver[D]


@frozen
class Resolver(Generic[D]):
    """
    A reference resolver.

    Resolvers help resolve references (including relative ones) by
    pairing a fixed base URI with a `Registry`.

    This object, under normal circumstances, is expected to be used by
    *implementers of libraries* built on top of `referencing` (e.g. JSON Schema
    implementations or other libraries resolving JSON references),
    not directly by end-users populating registries or while writing
    schemas or other resources.

    References are resolved against the base URI, and the combined URI
    is then looked up within the registry.

    The process of resolving a reference may itself involve calculating
    a *new* base URI for future reference resolution (e.g. if an
    intermediate resource sets a new base URI), or may involve encountering
    additional subresources and adding them to a new registry.
    """

    _base_uri: URI = field(alias="base_uri")
    _registry: Registry[D] = field(alias="registry")
    _previous: List[URI] = field(default=List(), repr=False, alias="previous")
    _shared: Registry[D] | None = field(
        default=None,
        repr=False,
        alias="shared",
    )
    _imports: HashTrieSet[URI] = field(
        default=EMPTY_IMPORTS,
        converter=HashTrieSet,
        repr=False,
        alias="imports",
    )

    def lookup(self, ref: URI) -> Resolved[D]:
        """
        Resolve the given reference to the resource it points to.

        If this resolver was created with a shared registry and imports
        (see `Registry.resolver`), references to imported URIs -- and
        all further references along the same resolution chain -- are
        resolved against the shared registry, whilst empty references
        and plain fragments always stay within the current registry.

        Raises:

            `exceptions.Unresolvable`

                or a subclass thereof (see below) if the reference isn't
                resolvable

            `exceptions.NoSuchAnchor`

                if the reference is to a URI where a resource exists but
                contains a plain name fragment which does not exist within
                the resource

            `exceptions.PointerToNowhere`

                if the reference is to a URI where a resource exists but
                contains a JSON pointer to a location within the resource
                that does not exist

        """
        if ref.startswith("#"):
            uri, fragment = self._base_uri, ref[1:]
        else:
            uri, fragment = urldefrag(urljoin(self._base_uri, ref))

        registry = self._registry
        evolve_kwargs: dict[str, Any] = {}
        if (
            self._shared is not None
            and ref
            and not ref.startswith("#")
            and uri in self._imports
        ):
            # The reference is to an imported URI: resolve it against
            # the shared registry, and keep the rest of this resolution
            # chain (including its dynamic scope) within the shared
            # registry as well.
            registry = self._shared
            evolve_kwargs = {
                "imports": EMPTY_IMPORTS,
                "previous": EMPTY_PREVIOUS_RESOLVERS,
                "shared": None,
            }

        try:
            retrieved = registry.get_or_retrieve(uri)
        except exceptions.NoSuchResource:
            raise exceptions.Unresolvable(ref=ref) from None
        except exceptions.Unretrievable as error:
            raise exceptions.Unresolvable(ref=ref) from error

        if fragment.startswith("/"):
            resolver = self._evolve(
                registry=retrieved.registry,
                base_uri=uri,
                **evolve_kwargs,
            )
            return retrieved.value.pointer(pointer=fragment, resolver=resolver)

        if fragment:
            retrieved = retrieved.registry.anchor(uri, fragment)
            resolver = self._evolve(
                registry=retrieved.registry,
                base_uri=uri,
                **evolve_kwargs,
            )
            return retrieved.value.resolve(resolver=resolver)

        resolver = self._evolve(
            registry=retrieved.registry,
            base_uri=uri,
            **evolve_kwargs,
        )
        return Resolved(contents=retrieved.value.contents, resolver=resolver)

    def in_subresource(self, subresource: Resource[D]) -> Resolver[D]:
        """
        Create a resolver for a subresource (which may have a new base URI).
        """
        id = subresource.id()
        if id is None:
            return self
        base_uri = urljoin(self._base_uri, id)
        conflict = self._registry.conflict_for(base_uri)
        if conflict is not None:
            raise conflict
        return evolve(self, base_uri=base_uri)

    def dynamic_scope(self) -> Iterable[tuple[URI, Registry[D]]]:
        """
        In specs with such a notion, return the URIs in the dynamic scope.
        """
        for uri in self._previous:
            yield uri, self._registry

    def _evolve(self, base_uri: URI, **kwargs: Any):
        """
        Evolve, appending to the dynamic scope.
        """
        if "previous" not in kwargs:
            previous = self._previous
            if self._base_uri and (not previous or base_uri != self._base_uri):
                previous = previous.push_front(self._base_uri)
            kwargs["previous"] = previous
        return evolve(self, base_uri=base_uri, **kwargs)


@frozen
class Anchor(Generic[D]):
    """
    A simple anchor in a `Resource`.
    """

    name: str
    resource: Resource[D]

    def resolve(self, resolver: Resolver[D]):
        """
        Return the resource for this anchor.
        """
        return Resolved(contents=self.resource.contents, resolver=resolver)
