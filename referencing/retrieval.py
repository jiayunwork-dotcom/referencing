"""
Helpers related to (dynamic) resource retrieval.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Any, Generic
from urllib.parse import urljoin, urlparse
import json
import threading

try:
    from typing_extensions import TypeVar
except ImportError:  # pragma: no cover
    from typing import TypeVar

from referencing import Resource, exceptions
from referencing.typing import D

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from referencing.typing import URI, Retrieve

#: A serialized document (e.g. a JSON string)
_T = TypeVar("_T", default=str)


def _validate_revocable_uri(uri: URI) -> URI:
    """
    Ensure a URI passed to `RevocableRetriever.revoke` is valid.

    That is, that it is absolute and fragmentless.
    """
    if "#" in uri:
        raise ValueError(  # noqa: TRY003
            f"Revoked URIs must not contain fragments: {uri!r}.",
        )
    if not urlparse(uri).scheme:
        raise ValueError(  # noqa: TRY003
            f"Revoked URIs must be absolute URIs. Got: {uri!r}.",
        )
    return uri


def _walk(
    resource: Resource[Any],
    uri: URI,
) -> Iterable[tuple[URI, Resource[Any]]]:
    """
    Walk a document, pairing each resource with the URI it is known by.

    This mirrors `Registry.crawl`: a resource's ``$id`` is joined against
    its base URI, and subresources inherit the resulting base URI.
    """
    stack = [(uri, resource)]
    while stack:
        base, each = stack.pop()
        id_ = each.id()
        if id_ is not None:
            base = urljoin(base, id_)
        yield base, each
        stack.extend((base, sub) for sub in each.subresources())


def _uri_names(resource: Resource[Any], uri: URI) -> frozenset[URI]:
    """
    The URIs under which a resource and its subresources are known.
    """
    return frozenset(base for base, _ in _walk(resource, uri))


def _contents_within(
    resource: Resource[Any],
    uri: URI,
) -> dict[int, Any]:
    """
    The identities which identify a document and its subresources.

    This includes the `Resource` objects themselves (which registries
    store verbatim, at least for the root) as well as the contents of each
    resource -- the latter allowing subresources re-created while crawling
    to still be recognized, since their contents are not re-created.
    """
    found: dict[int, Any] = {}
    for _, each in _walk(resource, uri):
        found[id(each)] = each
        contents = each.contents
        if isinstance(contents, (dict, list)):
            found[id(contents)] = contents  # type: ignore[reportUnknownArgumentType]
    return found


class _Revoked:
    """
    An immutable snapshot of the revocation state of a retriever.

    ``contents`` maps identities of revoked documents' contents to the
    objects themselves, keeping them alive so their identities are never
    reused by unrelated documents.
    """

    __slots__ = ("_keepalive", "contents", "names")

    def __init__(
        self,
        names: frozenset[URI],
        contents: dict[int, Any],
    ) -> None:
        self.names = names
        self.contents = contents
        self._keepalive = tuple(contents.values())

    def contains(self, resource: Resource[Any]) -> bool:
        """
        Whether the given resource is (part of) a revoked document.
        """
        identity = id(resource)
        contents = id(resource.contents)
        return identity in self.contents or contents in self.contents


class _Revocation:
    """
    The (thread-safe) revocation state shared by a `RevocableRetriever`.
    """

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self._state = _Revoked(names=frozenset(), contents={})
        self._documents: dict[URI, _Revoked] = {}

    def state(self) -> _Revoked:
        return self._state

    def register(self, address: URI, resource: Resource[Any]) -> bool:
        """
        Record what a document fetched from an address exposes.

        Returns whether the document is already revoked, in which case it
        must not be handed back.
        """
        document = _Revoked(
            names=_uri_names(resource, address) | {address},
            contents=_contents_within(resource, address),
        )
        with self.lock:
            self._documents[address] = document
            state = self._state
            return bool(
                document.names & state.names
                or set(document.contents) & set(state.contents),
            )

    def revoke(self, uri: URI) -> None:
        with self.lock:
            names = self._state.names | {uri}
            contents = dict(self._state.contents)
            changed = True
            while changed:
                changed = False
                for document in self._documents.values():
                    if (
                        document.names & names
                        or set(document.contents) & set(contents)
                    ) and (
                        document.names - names
                        or set(document.contents) - set(contents)
                    ):
                        names = names | document.names
                        contents.update(document.contents)
                        changed = True
            self._state = _Revoked(
                names=frozenset(names),
                contents=contents,
            )


class RevocableRetriever(Generic[D]):
    r"""
    A resource retriever whose fetched documents may later be revoked.

    Pass an instance to a `Registry` as its ``retrieve`` argument, and give
    it a callable which, for a URI, returns the document at that address as
    JSON text.
    The text is deserialized and turned into a resource (defaulting to
    draft 2020-12 when the document does not identify a dialect).

    Calling `revoke` on the retriever revokes the document retrieved from
    the given address, as well as every name that document exposes (its
    ``$id``\\ s, nested resources, and anchors).
    After revocation, both existing and newly-created registries, as well
    as resolvers created from them, will raise
    `referencing.exceptions.RevokedResource` when any of those are looked
    up, rather than falling back to retrieval again.
    Resources which were registered manually, or obtained via a different
    retriever, are unaffected, and values which were already retrieved
    remain valid.

    Revocation works even if a retrieval is still in flight: the results of
    such a retrieval are discarded rather than inserted into a registry.

    Examples
    --------

    .. testcode::

        from referencing import Registry, exceptions
        import referencing.retrieval


        documents = {
            "urn:example:root": '''
                {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "$id": "urn:example:root",
                    "$defs": {
                        "child": {
                            "$id": "urn:example:child",
                            "$anchor": "child"
                        }
                    }
                }
            ''',
        }

        source = referencing.retrieval.RevocableRetriever(
            documents.__getitem__,
        )
        registry = Registry(retrieve=source)

        retrieved = registry.get_or_retrieve("urn:example:root")
        print(retrieved.value.contents["$id"])
        registry = retrieved.registry.crawl()
        print(registry.contents("urn:example:child"))

        source.revoke("urn:example:root")

        for uri in ["urn:example:root", "urn:example:child"]:
            try:
                registry.contents(uri)
            except exceptions.RevokedResource as error:
                print(error)

    .. testoutput::

        urn:example:root
        {'$id': 'urn:example:child', '$anchor': 'child'}
        'urn:example:root' has been revoked.
        'urn:example:child' has been revoked.

    """

    def __init__(self, fetch: Callable[[URI], str]) -> None:
        self._fetch = fetch
        self._revocation = _Revocation()

    @property
    def _revoked(self) -> _Revoked:
        return self._revocation.state()

    @property
    def _revocation_lock(self) -> threading.RLock:
        return self._revocation.lock

    def __call__(self, uri: URI) -> Resource[D]:
        """
        Retrieve and construct the resource at the given URI.
        """
        # Imported lazily to avoid importing jsonschema for users who
        # only need the rest of this module.
        from referencing.jsonschema import DRAFT202012

        contents = json.loads(self._fetch(uri))
        resource = Resource.from_contents(
            contents,
            default_specification=DRAFT202012,
        )
        if self._revocation.register(uri, resource):
            raise exceptions.RevokedResource(ref=uri)
        return resource

    def revoke(self, uri: URI) -> None:
        r"""
        Revoke the document retrieved from the given URI.

        Revoking is idempotent, and revoking a name which a document
        exposes (e.g. one of its ``$id``\\ s) revokes that document too.

        Raises:

            `ValueError`

                if the URI is not absolute or contains a fragment

        """
        self._revocation.revoke(_validate_revocable_uri(uri))


def to_cached_resource(
    cache: Callable[[Retrieve[D]], Retrieve[D]] | None = None,
    loads: Callable[[_T], D] = json.loads,
    from_contents: Callable[[D], Resource[D]] = Resource.from_contents,
) -> Callable[[Callable[[URI], _T]], Retrieve[D]]:
    """
    Create a retriever which caches its return values from a simpler callable.

    Takes a function which returns things like serialized JSON (strings) and
    returns something suitable for passing to `Registry` as a retrieve
    function.

    This decorator both reduces a small bit of boilerplate for a common case
    (deserializing JSON from strings and creating `Resource` objects from the
    result) as well as makes the probable need for caching a bit easier.
    Retrievers which otherwise do expensive operations (like hitting the
    network) might otherwise be called repeatedly.

    Examples
    --------

    .. testcode::

        from referencing import Registry
        from referencing.typing import URI
        import referencing.retrieval


        @referencing.retrieval.to_cached_resource()
        def retrieve(uri: URI):
            print(f"Retrieved {uri}")

            # Normally, go get some expensive JSON from the network, a file ...
            return '''
                {
                    "$schema": "https://json-schema.org/draft/2020-12/schema",
                    "foo": "bar"
                }
            '''

        one = Registry(retrieve=retrieve).get_or_retrieve("urn:example:foo")
        print(one.value.contents["foo"])

        # Retrieving the same URI again reuses the same value (and thus doesn't
        # print another retrieval message here)
        two = Registry(retrieve=retrieve).get_or_retrieve("urn:example:foo")
        print(two.value.contents["foo"])

    .. testoutput::

        Retrieved urn:example:foo
        bar
        bar

    """
    if cache is None:
        cache = lru_cache(maxsize=None)

    def decorator(retrieve: Callable[[URI], _T]):
        @cache
        def cached_retrieve(uri: URI):
            response = retrieve(uri)
            contents = loads(response)
            return from_contents(contents)

        return cached_retrieve

    return decorator
