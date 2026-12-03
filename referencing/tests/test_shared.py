"""
Tests for resolving against a private registry with a shared one behind it.

See `Registry.resolver`'s ``shared`` and ``imports`` arguments.
"""

import pytest

from referencing import Registry, Resource, exceptions
from referencing.jsonschema import DRAFT201909, DRAFT202012
from referencing.tests.test_core import ID_AND_CHILDREN, blow_up
import referencing.jsonschema


def private_resolver_importing(shared_pairs=(), private_pairs=(), **kwargs):
    """
    Create a private resolver importing from a shared registry.
    """
    shared = Registry().with_resources(shared_pairs)
    private = Registry().with_resources(private_pairs)
    imports = tuple(kwargs.pop("imports", ()))
    return private.resolver(shared=shared, imports=imports, **kwargs)


class TestValidation:
    def test_imports_without_shared_registry(self):
        with pytest.raises(ValueError, match="shared"):
            Registry().resolver(imports=("http://example.com/imported",))

    def test_import_with_fragment(self):
        with pytest.raises(ValueError, match="fragment"):
            Registry().resolver(
                shared=Registry(),
                imports=("http://example.com/imported#fragment",),
            )

    def test_import_with_empty_fragment_is_normalized(self):
        """
        An empty fragment is equivalent to no fragment at all.
        """
        resource = Resource.opaque({"foo": "bar"})
        shared = Registry().with_resource("http://example.com/a", resource)
        resolver = Registry().resolver(
            shared=shared,
            imports=("http://example.com/a#",),
        )
        resolved = resolver.lookup("http://example.com/a")
        assert resolved.contents == resource.contents

    @pytest.mark.parametrize(
        "uri",
        ["example.com/relative", "/absolute/path", "../relative", "foo"],
    )
    def test_non_absolute_import(self, uri):
        with pytest.raises(ValueError, match="absolute"):
            Registry().resolver(shared=Registry(), imports=(uri,))

    def test_urn_imports_are_absolute(self):
        resource = Resource.opaque({"foo": "bar"})
        shared = Registry().with_resource("urn:example:imported", resource)
        resolver = Registry().resolver(
            shared=shared,
            imports=("urn:example:imported",),
        )
        assert resolver.lookup("urn:example:imported").contents == {
            "foo": "bar",
        }

    def test_no_arguments_resolves_normally(self):
        resource = Resource.opaque({"foo": "bar"})
        registry = Registry().with_resource("http://example.com/a", resource)
        resolver = registry.resolver()
        assert resolver.lookup("http://example.com/a").contents == {
            "foo": "bar",
        }

    def test_shared_registry_without_imports_is_unreachable(self):
        shared = Registry().with_resource(
            "http://example.com/a",
            Resource.opaque({"foo": "bar"}),
        )
        resolver = Registry().resolver(shared=shared)
        with pytest.raises(exceptions.Unresolvable):
            resolver.lookup("http://example.com/a")


class TestLayerSelection:
    def test_imported_uri_resolves_to_shared_layer(self):
        """
        The same URI may be defined on both sides; imports win.
        """
        uri = "http://example.com/imported"
        resolver = private_resolver_importing(
            shared_pairs=[(uri, Resource.opaque({"side": "shared"}))],
            private_pairs=[(uri, Resource.opaque({"side": "private"}))],
            imports=(uri,),
        )
        assert resolver.lookup(uri).contents == {"side": "shared"}

    def test_non_imported_uri_resolves_to_private_layer(self):
        uri = "http://example.com/not-imported"
        resolver = private_resolver_importing(
            shared_pairs=[(uri, Resource.opaque({"side": "shared"}))],
            private_pairs=[(uri, Resource.opaque({"side": "private"}))],
            imports=("http://example.com/something-else",),
        )
        assert resolver.lookup(uri).contents == {"side": "private"}

    def test_relative_reference_is_expanded_before_matching_imports(self):
        uri = "http://example.com/shared/entry"
        resolver = private_resolver_importing(
            base_uri="http://example.com/private/root",
            shared_pairs=[(uri, Resource.opaque({"side": "shared"}))],
            private_pairs=[(uri, Resource.opaque({"side": "private"}))],
            imports=(uri,),
        )
        assert resolver.lookup("../shared/entry").contents == {
            "side": "shared",
        }

    def test_empty_reference_stays_in_current_layer(self):
        uri = "http://example.com/imported"
        resolver = private_resolver_importing(
            base_uri=uri,
            shared_pairs=[(uri, Resource.opaque({"side": "shared"}))],
            private_pairs=[(uri, Resource.opaque({"side": "private"}))],
            imports=(uri,),
        )
        assert resolver.lookup("").contents == {"side": "private"}

    def test_pure_fragment_stays_in_current_layer(self):
        uri = "http://example.com/imported"
        resolver = private_resolver_importing(
            base_uri=uri,
            shared_pairs=[(uri, Resource.opaque({"side": "shared"}))],
            private_pairs=[(uri, Resource.opaque({"side": "private"}))],
            imports=(uri,),
        )
        assert resolver.lookup("#").contents == {"side": "private"}
        assert resolver.lookup("#/side").contents == "private"

    def test_fragments_stay_in_shared_layer_once_entered(self):
        uri = "http://example.com/imported"
        resolver = private_resolver_importing(
            shared_pairs=[(uri, Resource.opaque({"side": "shared"}))],
            private_pairs=[(uri, Resource.opaque({"side": "private"}))],
            imports=(uri,),
        )
        resolved = resolver.lookup(uri)
        assert resolved.resolver.lookup("#").contents == {"side": "shared"}

    def test_shared_layer_is_used_for_the_rest_of_the_chain(self):
        """
        Once in the shared layer, even non-imported URIs resolve there.
        """
        imported = "http://example.com/imported"
        other = "http://example.com/not-imported"
        resolver = private_resolver_importing(
            shared_pairs=[
                (imported, Resource.opaque({"side": "shared"})),
                (other, Resource.opaque({"also": "shared"})),
            ],
            private_pairs=[(other, Resource.opaque({"also": "private"}))],
            imports=(imported,),
        )
        resolved = resolver.lookup(imported)
        assert resolved.resolver.lookup(other).contents == {"also": "shared"}

    def test_shared_layer_does_not_fall_back_to_private(self):
        imported = "http://example.com/imported"
        private_only = "http://example.com/private-only"
        resolver = private_resolver_importing(
            shared_pairs=[(imported, Resource.opaque({"side": "shared"}))],
            private_pairs=[(private_only, Resource.opaque({"x": 1}))],
            imports=(imported,),
        )
        resolved = resolver.lookup(imported)
        with pytest.raises(exceptions.Unresolvable):
            resolved.resolver.lookup(private_only)

    def test_private_layer_does_not_fall_back_to_shared(self):
        shared_only = "http://example.com/shared-only"
        resolver = private_resolver_importing(
            shared_pairs=[(shared_only, Resource.opaque({"x": 1}))],
            imports=("http://example.com/imported",),
        )
        with pytest.raises(exceptions.Unresolvable):
            resolver.lookup(shared_only)

    def test_failed_shared_lookup_does_not_fall_back_to_private(self):
        """
        An imported URI which fails to resolve in the shared layer is
        unresolvable, even if the private registry contains it.
        """
        uri = "http://example.com/imported"
        shared = Registry(retrieve=blow_up)
        private = Registry().with_resource(
            uri,
            Resource.opaque({"side": "private"}),
        )
        resolver = private.resolver(shared=shared, imports=(uri,))
        with pytest.raises(exceptions.Unresolvable):
            resolver.lookup(uri)

    def test_failed_private_lookup_does_not_fall_back_to_shared(self):
        uri = "http://example.com/not-imported"
        shared = Registry().with_resource(
            uri,
            Resource.opaque({"side": "shared"}),
        )
        private = Registry(retrieve=blow_up)
        resolver = private.resolver(
            shared=shared,
            imports=("http://example.com/imported",),
        )
        with pytest.raises(exceptions.Unresolvable):
            resolver.lookup(uri)


class TestLayerContents:
    """
    Registered URIs, lazily-discovered aliases, anchors and retrieval
    callbacks are all those of the selected layer.
    """

    def test_subresources_are_discovered_in_the_shared_layer(self):
        root = ID_AND_CHILDREN.create_resource(
            {
                "ID": "http://example.com/shared/",
                "children": [{"ID": "child", "foo": 12}],
            },
        )
        shared = root @ Registry()
        private = Registry(retrieve=blow_up)
        resolver = private.resolver(
            shared=shared,
            imports=("http://example.com/shared/",),
        )
        resolved = resolver.lookup("http://example.com/shared/")
        child = resolved.resolver.lookup("child")
        assert child.contents == {"ID": "child", "foo": 12}

    def test_lazily_discovered_aliases_resolve_in_the_shared_layer(self):
        resource = ID_AND_CHILDREN.create_resource(
            {"ID": "http://example.com/shared/canonical", "foo": 12},
        )
        shared = Registry().with_resource("urn:example:shared-alias", resource)
        resolver = Registry().resolver(
            shared=shared,
            imports=("urn:example:shared-alias",),
        )
        resolved = resolver.lookup("urn:example:shared-alias")
        assert resolved.contents == resource.contents
        # The canonical ID the resource declares for itself is
        # discoverable from the shared layer, though it was never
        # registered nor imported explicitly.
        aliased = resolved.resolver.lookup(
            "http://example.com/shared/canonical",
        )
        assert aliased.contents == resource.contents

    def test_lazily_discovered_aliases_are_not_visible_privately(self):
        resource = ID_AND_CHILDREN.create_resource(
            {"ID": "http://example.com/shared/canonical", "foo": 12},
        )
        shared = Registry().with_resource("urn:example:shared-alias", resource)
        resolver = Registry().resolver(
            shared=shared,
            imports=("urn:example:shared-alias",),
        )
        with pytest.raises(exceptions.Unresolvable):
            resolver.lookup("http://example.com/shared/canonical")

    def test_anchors_resolve_in_the_shared_layer(self):
        uri = "http://example.com/imported"
        shared = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"anchors": {"foo": "shared"}}),
        )
        private = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"anchors": {"foo": "private"}}),
        )
        resolver = private.resolver(shared=shared, imports=(uri,))
        assert resolver.lookup(uri + "#foo").contents == "shared"

    def test_anchors_resolve_in_the_private_layer(self):
        uri = "http://example.com/not-imported"
        shared = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"anchors": {"foo": "shared"}}),
        )
        private = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"anchors": {"foo": "private"}}),
        )
        resolver = private.resolver(
            shared=shared,
            imports=("http://example.com/imported",),
        )
        assert resolver.lookup(uri + "#foo").contents == "private"

    def test_missing_anchor_uses_the_shared_layer_only(self):
        uri = "http://example.com/imported"
        shared = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"anchors": {}}),
        )
        private = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"anchors": {"foo": "private"}}),
        )
        resolver = private.resolver(shared=shared, imports=(uri,))
        with pytest.raises(exceptions.NoSuchAnchor):
            resolver.lookup(uri + "#foo")

    def test_invalid_fragment_uses_the_shared_layer_only(self):
        uri = "http://example.com/imported"
        shared = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"foo": {"bar": 12}}),
        )
        private = Registry().with_resource(
            uri,
            ID_AND_CHILDREN.create_resource({"foo": {"bar": 34}}),
        )
        resolver = private.resolver(shared=shared, imports=(uri,))
        assert resolver.lookup(uri + "#/foo/bar").contents == 12
        with pytest.raises(exceptions.InvalidAnchor):
            resolver.lookup(uri + "#foo/bar")

    def test_retrieval_callback_of_the_selected_layer_is_used(self):
        calls = []

        def private_retrieve(uri):
            calls.append(("private", uri))
            return Resource.opaque({"side": "private"})

        def shared_retrieve(uri):
            calls.append(("shared", uri))
            return Resource.opaque({"side": "shared"})

        shared = Registry(retrieve=shared_retrieve)
        private = Registry(retrieve=private_retrieve)
        resolver = private.resolver(
            shared=shared,
            imports=("http://example.com/imported",),
        )

        resolved = resolver.lookup("http://example.com/imported")
        assert resolved.contents == {"side": "shared"}

        resolved = resolver.lookup("http://example.com/not-imported")
        assert resolved.contents == {"side": "private"}

        assert calls == [
            ("shared", "http://example.com/imported"),
            ("private", "http://example.com/not-imported"),
        ]

    def test_retrieval_errors_keep_their_original_exceptions(self):
        def retrieve(uri):
            raise RuntimeError("Oh no!")

        shared = Registry(retrieve=retrieve)
        resolver = Registry().resolver(
            shared=shared,
            imports=("http://example.com/imported",),
        )
        with pytest.raises(exceptions.Unresolvable) as e:
            resolver.lookup("http://example.com/imported")
        assert isinstance(e.value.__cause__, exceptions.Unretrievable)


class TestResolutionChains:
    def test_retrieved_resources_are_reused_along_a_chain(self):
        """
        Retrieving the same URI twice along one chain retrieves once.
        """
        uri = "http://example.com/imported"
        once = [Resource.opaque({"foo": "bar"})]

        def retrieve(uri):
            return once.pop()

        shared = Registry(retrieve=retrieve)
        resolver = Registry().resolver(shared=shared, imports=(uri,))

        resolved = resolver.lookup(uri)
        assert resolved.contents == {"foo": "bar"}
        again = resolved.resolver.lookup(uri)
        assert again.contents == {"foo": "bar"}

    def test_retrieved_resources_are_reused_along_a_private_chain(self):
        uri = "http://example.com/not-imported"
        once = [Resource.opaque({"foo": "bar"})]

        def retrieve(uri):
            return once.pop()

        private = Registry(retrieve=retrieve)
        resolver = private.resolver(
            shared=Registry(retrieve=blow_up),
            imports=("http://example.com/imported",),
        )

        resolved = resolver.lookup(uri)
        assert resolved.contents == {"foo": "bar"}
        again = resolved.resolver.lookup(uri)
        assert again.contents == {"foo": "bar"}

    def test_original_registries_keep_their_views(self):
        uri = "http://example.com/imported"
        resource = Resource.opaque({"foo": "bar"})
        shared = Registry(retrieve=lambda _: resource)
        private = Registry()
        resolver = private.resolver(shared=shared, imports=(uri,))

        resolved = resolver.lookup(uri)
        assert resolved.contents == {"foo": "bar"}

        # The retrieval above affected the resolution chain, not the
        # registries the caller still holds.
        assert uri not in shared
        assert len(private) == 0

        # And the caller's resolver is still usable, starting a fresh
        # chain which retrieves again.
        again = resolver.lookup(uri)
        assert again.contents == {"foo": "bar"}

    def test_parallel_chains_keep_their_own_views(self):
        uri = "http://example.com/imported"
        calls = []

        def retrieve(uri):
            calls.append(uri)
            return Resource.opaque({"foo": "bar"})

        shared = Registry(retrieve=retrieve)
        resolver = Registry().resolver(shared=shared, imports=(uri,))

        first = resolver.lookup(uri)
        second = resolver.lookup(uri)
        assert calls == [uri, uri]

        # Each chain though reuses its own retrieved resource.
        assert first.resolver.lookup(uri).contents == {"foo": "bar"}
        assert second.resolver.lookup(uri).contents == {"foo": "bar"}
        assert calls == [uri, uri]

    def test_pointer_into_subresource_keeps_the_shared_layer(self):
        """
        Walking a pointer into a subresource with an ID changes the base
        URI but not the layer being resolved against.
        """
        root = ID_AND_CHILDREN.create_resource(
            {
                "ID": "http://example.com/shared/",
                "children": [
                    {
                        "ID": "child/",
                        "children": [{"ID": "grandchild", "side": "shared"}],
                    },
                ],
            },
        )
        shared = root @ Registry()
        decoy = ID_AND_CHILDREN.create_resource(
            {"ID": "http://example.com/shared/child/grandchild"},
        )
        private = decoy @ Registry()
        resolver = private.resolver(
            shared=shared,
            imports=("http://example.com/shared/",),
        )

        first = resolver.lookup("http://example.com/shared/")
        second = first.resolver.lookup("#/children/0")
        third = second.resolver.lookup("grandchild")
        assert third.contents == {"ID": "grandchild", "side": "shared"}

    def test_pointer_into_subresource_keeps_the_private_layer(self):
        root = ID_AND_CHILDREN.create_resource(
            {
                "ID": "http://example.com/private/",
                "children": [
                    {
                        "ID": "child/",
                        "children": [{"ID": "grandchild", "side": "private"}],
                    },
                ],
            },
        )
        private = root @ Registry()
        imported = ID_AND_CHILDREN.create_resource(
            {"ID": "http://example.com/shared/entry"},
        )
        shared = imported @ Registry()
        resolver = private.resolver(
            shared=shared,
            imports=("http://example.com/shared/entry",),
        )

        first = resolver.lookup("http://example.com/private/")
        second = first.resolver.lookup("#/children/0")
        third = second.resolver.lookup("grandchild")
        assert third.contents == {"ID": "grandchild", "side": "private"}

        # The private layer still imports later along the chain.
        fourth = third.resolver.lookup("http://example.com/shared/entry")
        assert fourth.contents == imported.contents


class TestDynamicAnchorAcrossLayers:
    """
    Draft 2020-12 dynamic anchors search the current layer only.
    """

    TRUE = DRAFT202012.create_resource(True)
    SHARED_ROOT = DRAFT202012.create_resource(
        {
            "$id": "http://example.com/shared/",
            "$dynamicAnchor": "fooAnchor",
            "$defs": {
                "foo": {
                    "$id": "foo",
                    "$dynamicAnchor": "fooAnchor",
                    "$defs": {
                        "bar": True,
                        "baz": {"$dynamicAnchor": "fooAnchor"},
                    },
                },
            },
        },
    )
    SHARED = Registry().with_resources(
        [
            ("http://example.com/shared/", SHARED_ROOT),
            ("http://example.com/shared/foo/", TRUE),
            ("http://example.com/shared/foo/bar", SHARED_ROOT),
        ],
    )

    def test_private_scopes_do_not_participate(self):
        private_root = DRAFT202012.create_resource(
            {
                "$id": "http://example.com/private/",
                "$dynamicAnchor": "fooAnchor",
            },
        )
        private = private_root @ Registry()
        resolver = private.resolver(
            base_uri="http://example.com/private/",
            shared=self.SHARED,
            imports=("http://example.com/shared/",),
        )

        first = resolver.lookup("#")
        assert first.contents == private_root.contents

        second = first.resolver.lookup("http://example.com/shared/")
        third = second.resolver.lookup("foo/")
        fourth = third.resolver.lookup("bar")

        # The dynamic anchor resolves to the outermost *shared* scope;
        # the private root we passed through does not participate.
        resolved = fourth.resolver.lookup("#fooAnchor")
        assert resolved.contents == self.SHARED_ROOT.contents

    def test_upstream_scope_base_uri_is_used_for_further_references(self):
        """
        When an outer scope's anchor wins, further relative references
        resolve against that scope's base URI -- even when the schema
        containing the anchor has no ``$id`` of its own.
        """
        outer = DRAFT202012.create_resource(
            {"$dynamicAnchor": "fooAnchor", "side": "outer"},
        )
        inner = DRAFT202012.create_resource(
            {
                "$id": "http://example.com/shared/inner/",
                "$dynamicAnchor": "fooAnchor",
            },
        )
        sibling = DRAFT202012.create_resource({"side": "sibling"})
        shared = Registry().with_resources(
            [
                ("http://example.com/shared/outer/", outer),
                ("http://example.com/shared/inner/", inner),
                ("http://example.com/shared/outer/sibling", sibling),
            ],
        )
        resolver = Registry().resolver(
            shared=shared,
            imports=("http://example.com/shared/outer/",),
        )

        first = resolver.lookup("http://example.com/shared/outer/")
        second = first.resolver.lookup("../inner/")
        resolved = second.resolver.lookup("#fooAnchor")
        assert resolved.contents == outer.contents

        # The outer scope won, so relative references start from there.
        assert resolved.resolver.lookup("sibling").contents == {
            "side": "sibling",
        }


class TestRecursiveRefAcrossLayers:
    """
    Draft 2019-09 recursive references search the current layer only.
    """

    TRUE = DRAFT201909.create_resource(True)
    SHARED_ROOT = DRAFT201909.create_resource(
        {
            "$id": "http://example.com/shared/",
            "$recursiveAnchor": True,
            "$defs": {
                "foo": {
                    "$id": "foo",
                    "$recursiveAnchor": True,
                    "$defs": {
                        "bar": True,
                        "baz": {
                            "$recursiveAnchor": True,
                            "$anchor": "fooAnchor",
                        },
                    },
                },
            },
        },
    )
    SHARED = Registry().with_resources(
        [
            ("http://example.com/shared/", SHARED_ROOT),
            ("http://example.com/shared/foo/", TRUE),
            ("http://example.com/shared/foo/bar", SHARED_ROOT),
        ],
    )

    def test_private_scopes_do_not_participate(self):
        private_root = DRAFT201909.create_resource(
            {"$id": "http://example.com/private", "$recursiveAnchor": True},
        )
        private = private_root @ Registry()
        resolver = private.resolver(
            base_uri="http://example.com/private",
            shared=self.SHARED,
            imports=("http://example.com/shared/",),
        )

        first = resolver.lookup("#")
        assert first.contents == private_root.contents

        second = first.resolver.lookup("http://example.com/shared/")
        third = second.resolver.lookup("foo/")
        fourth = third.resolver.lookup("bar")

        resolved = referencing.jsonschema.lookup_recursive_ref(
            resolver=fourth.resolver,
        )
        assert resolved.contents == self.SHARED_ROOT.contents
