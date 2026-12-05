"""
Tests for strict (`strict=True`) registry combining and conflict handling.

Strict merging extends the historical last-wins `Registry.combine` with
whole-namespace conflict detection: shared fragmentless URIs must carry
identical JSON values *and* types, and anchors declared under the same base
URI by differing subschemas conflict even when those subschemas have no
``$id``.  Conflicting names are poisoned on the returned registry and every
way of reaching them raises `referencing.exceptions.RegistryConflict`.
"""

from itertools import permutations

from rpds import HashTrieMap
import pytest

from referencing import Anchor, Registry, Resource, exceptions
from referencing.jsonschema import DRAFT202012

DIALECT = "https://json-schema.org/draft/2020-12/schema"

URI = "http://example.com/schemas/root"


def schema(**extra):
    """
    A Draft 2020-12 resource built from a JSON-schema-ish mapping.
    """
    return DRAFT202012.create_resource({"$schema": DIALECT, **extra})


def team_registry(contents, uri=URI, *, crawled=False):
    """
    Build a one-resource registry, optionally crawling it first.
    """
    registry = Registry().with_resource(uri, schema(**contents))
    return registry.crawl() if crawled else registry


class TestStrictCombineSignature:
    def test_default_is_unchanged_last_wins(self):
        first = team_registry({"$id": URI, "side": "first"})
        second = team_registry({"$id": URI, "side": "second"})

        combined = first.combine(second)

        assert combined.contents(URI)["side"] == "second"
        assert combined._strict is False
        assert len(combined._conflicts) == 0
        assert len(combined._anchor_conflicts) == 0

    def test_explicit_false_is_unchanged_last_wins(self):
        first = team_registry({"$id": URI, "side": "first"})
        second = team_registry({"$id": URI, "side": "second"})

        combined = first.combine(second, strict=False)

        assert combined.contents(URI)["side"] == "second"
        assert combined._strict is False

    def test_strict_is_a_keyword_option(self):
        registry = Registry()
        # ``strict`` is only accepted by keyword; extra positional arguments
        # are additional registries to combine.
        combined = registry.combine(strict=True)
        assert combined._strict is True
        assert registry.combine(strict=False)._strict is False

    def test_strict_self_combine_is_strict_and_equal(self):
        registry = team_registry({"$id": URI, "side": "same"})
        combined = registry.combine(registry, strict=True)

        assert combined is not registry
        assert combined._strict is True
        assert combined.contents(URI)["side"] == "same"

    def test_non_strict_self_combine_short_circuits(self):
        registry = Registry({"urn:example": Resource.opaque({"foo": "bar"})})
        assert registry.combine(registry) is registry


class TestResourceUriConflicts:
    def test_different_bodies_at_same_uri_conflict(self):
        first = team_registry({"$id": URI, "value": 1})
        second = team_registry({"$id": URI, "value": 2})

        combined = first.combine(second, strict=True)

        assert combined._conflicts[URI] == exceptions.RegistryConflict(ref=URI)
        with pytest.raises(exceptions.RegistryConflict) as exc_info:
            combined.contents(URI)
        assert exc_info.value.ref == URI
        assert URI in str(exc_info.value)

    @pytest.mark.parametrize(
        "first_value,second_value",
        [
            (1, 2),
            ("a", "b"),
            (True, False),
            (None, 0),
            ({"a": 1}, {"a": 2}),
            ({"a": 1}, {"b": 1}),
            ({"a": 1}, {"a": 1, "b": 2}),
            ([1, 2], [1, 3]),
            ({"a": 1}, [1, 2]),
            (True, 1),  # Python equality would conflate these
            (1, 1.0),  # JSON number types differ in Python's representation
            ("1", 1),
        ],
    )
    def test_value_or_type_mismatch_conflicts(self, first_value, second_value):
        first = Registry().with_resource(
            URI,
            Resource.opaque({"value": first_value}),
        )
        second = Registry().with_resource(
            URI,
            Resource.opaque({"value": second_value}),
        )
        combined = first.combine(second, strict=True)

        with pytest.raises(exceptions.RegistryConflict):
            combined.contents(URI)

    @pytest.mark.parametrize(
        "contents",
        [
            {"value": 1},
            {"value": True},
            {"value": "x"},
            {"value": None},
            {"value": {"nested": [1, 2, True]}},
            [1, "two", False, None],
            True,
            False,
            12,
            "a string",
            None,
        ],
    )
    def test_identical_json_definitions_share(self, contents):
        first = Registry().with_resource(URI, Resource.opaque(contents))
        second = Registry().with_resource(URI, Resource.opaque(contents))

        combined = first.combine(second, strict=True)

        assert len(combined._conflicts) == 0
        assert combined.contents(URI) == contents

    def test_equal_contents_but_distinct_resource_objects_share(self):
        first = team_registry(
            {"$id": URI, "$defs": {"x": {"type": "integer"}}},
        )
        second = team_registry(
            {"$id": URI, "$defs": {"x": {"type": "integer"}}},
        )

        combined = first.combine(second, strict=True)

        assert len(combined._conflicts) == 0
        assert (
            combined.resolver().lookup(URI).contents
            == first._resources[URI].contents
        )

    def test_registration_address_and_id_both_count(self):
        # Team A registers under an alias but declares the canonical URI;
        # team B registers directly at that canonical URI with another body.
        canonical = "http://example.com/canonical"
        first = Registry().with_resource(
            "http://example.com/alias",
            schema(**{"$id": canonical, "side": "a"}),
        )
        second = Registry().with_resource(
            canonical,
            schema(**{"$id": canonical, "side": "b"}),
        )

        combined = first.combine(second, strict=True)

        with pytest.raises(exceptions.RegistryConflict, match=canonical):
            combined.contents(canonical)

    def test_relative_id_is_expanded_against_enclosing_base(self):
        root = "http://example.com/root/"
        child_uri = root + "child"
        first = Registry().with_resource(
            root,
            schema(
                **{
                    "$id": root,
                    "$defs": {
                        "child": {"$id": "child", "v": "a"},
                    },
                },
            ),
        )
        second = Registry().with_resource(
            child_uri,
            schema(**{"$id": child_uri, "v": "b"}),
        )

        combined = first.combine(second, strict=True)

        assert child_uri in combined._conflicts
        with pytest.raises(exceptions.RegistryConflict, match=child_uri):
            combined.contents(child_uri)

    def test_multiple_others_all_compared(self):
        registries = [team_registry({"$id": URI, "n": n}) for n in range(4)]
        combined = registries[0].combine(*registries[1:], strict=True)

        with pytest.raises(exceptions.RegistryConflict):
            combined.contents(URI)

    def test_unrelated_uris_remain_usable(self):
        conflicted = team_registry({"$id": URI, "v": 1})
        other = team_registry(
            {"$id": "http://example.com/other", "ok": True},
            uri="http://example.com/other",
        )
        rival = team_registry({"$id": URI, "v": 2})

        combined = conflicted.combine(other, rival, strict=True)

        assert combined.contents("http://example.com/other") == {
            "$schema": DIALECT,
            "$id": "http://example.com/other",
            "ok": True,
        }
        resolved = combined.resolver().lookup("http://example.com/other")
        assert resolved.contents["ok"] is True


class TestConflictOrderAndCrawlInvariance:
    def test_swap_order_gives_same_conflict(self):
        first = team_registry({"$id": URI, "v": "a"})
        second = team_registry({"$id": URI, "v": "b"})

        one = first.combine(second, strict=True)
        two = second.combine(first, strict=True)

        assert set(one._conflicts) == {URI}
        assert set(two._conflicts) == {URI}
        with pytest.raises(exceptions.RegistryConflict):
            one.contents(URI)
        with pytest.raises(exceptions.RegistryConflict):
            two.contents(URI)

    def test_all_permutations_of_three_registries(self):
        registries = [
            team_registry({"$id": URI, "n": n}) for n in ("a", "b", "c")
        ]
        for order in permutations(range(3)):
            ordered = [registries[i] for i in order]
            combined = ordered[0].combine(*ordered[1:], strict=True)
            assert set(combined._conflicts) == {URI}
            with pytest.raises(exceptions.RegistryConflict):
                combined.get_or_retrieve(URI)

    @pytest.mark.parametrize("crawl_first", [0, 1, 2])
    def test_crawling_inputs_before_combine_is_invariant(self, crawl_first):
        first = team_registry({"$id": URI, "v": "a"})
        second = team_registry({"$id": URI, "v": "b"})
        if crawl_first >= 1:
            first = first.crawl()
        if crawl_first >= 2:
            second = second.crawl()

        combined = first.combine(second, strict=True)

        with pytest.raises(exceptions.RegistryConflict):
            combined.contents(URI)

    def test_crawling_the_combined_registry_keeps_conflicts(self):
        first = team_registry({"$id": URI, "v": "a"})
        second = team_registry({"$id": URI, "v": "b"})
        combined = first.combine(second, strict=True)
        crawled = combined.crawl()

        assert crawled._conflicts is combined._conflicts
        with pytest.raises(exceptions.RegistryConflict):
            crawled.contents(URI)

    def test_analysis_does_not_call_retrieve_callbacks(self):
        calls = []

        def retrieve(uri):
            calls.append(uri)
            raise AssertionError("combine must not retrieve")

        first = Registry(retrieve=retrieve).with_resource(
            URI,
            schema(**{"$id": URI, "v": "a"}),
        )
        second = Registry(retrieve=retrieve).with_resource(
            URI,
            schema(**{"$id": URI, "v": "b"}),
        )

        combined = first.combine(second, strict=True)

        assert calls == []
        # Access to a known conflict raises without fetching.
        with pytest.raises(exceptions.RegistryConflict):
            combined.contents(URI)
        assert calls == []
        # And an unrelated, non-conflicting address is simply absent rather
        # than fetched during the merge or conflict analysis.
        with pytest.raises(exceptions.NoSuchResource):
            combined.contents("http://example.com/never-registered")
        assert calls == []


class TestConflictAccessPaths:
    def test_contents_raises(self):
        combined = self._conflicted()
        with pytest.raises(exceptions.RegistryConflict):
            combined.contents(URI)

    def test_get_or_retrieve_raises(self):
        combined = self._conflicted()
        with pytest.raises(exceptions.RegistryConflict):
            combined.get_or_retrieve(URI)

    def test_getitem_raises(self):
        combined = self._conflicted()
        with pytest.raises(exceptions.RegistryConflict):
            combined[URI]

    def test_resolver_lookup_fragmentless_raises(self):
        combined = self._conflicted()
        resolver = combined.resolver()
        with pytest.raises(exceptions.RegistryConflict):
            resolver.lookup(URI)

    def test_resolver_lookup_empty_reference_raises(self):
        combined = self._conflicted()
        resolver = combined.resolver(base_uri=URI)
        with pytest.raises(exceptions.RegistryConflict):
            resolver.lookup("")

    def test_anchor_on_resource_conflict_raises(self):
        combined = self._conflicted()
        with pytest.raises(exceptions.RegistryConflict):
            combined.anchor(URI, "anything")

    def test_conflicted_target_never_returns_a_definition(self):
        combined = self._conflicted()
        for call in (
            lambda: combined.contents(URI),
            lambda: combined.get_or_retrieve(URI),
            lambda: combined[URI],
            lambda: combined.anchor(URI, "name"),
            lambda: combined.resolver().lookup(URI),
        ):
            with pytest.raises(exceptions.RegistryConflict):
                call()

    def _conflicted(self):
        first = team_registry({"$id": URI, "v": "a"})
        second = team_registry({"$id": URI, "v": "b"})
        return first.combine(second, strict=True)


class TestAnchorConflicts:
    def test_same_anchor_in_different_subschemas_without_ids(self):
        first = Registry().with_resource(
            URI,
            schema(
                **{
                    "$id": URI,
                    "$defs": {
                        "thing": {"$anchor": "shared", "side": "a"},
                    },
                },
            ),
        )
        second = Registry().with_resource(
            URI,
            schema(
                **{
                    "$id": URI,
                    "$defs": {
                        "thing": {"$anchor": "shared", "side": "b"},
                    },
                },
            ),
        )

        combined = first.combine(second, strict=True)

        key = (URI, "shared")
        assert key in combined._anchor_conflicts
        assert combined._anchor_conflicts[key].ref == f"{URI}#shared"
        with pytest.raises(exceptions.RegistryConflict):
            combined.anchor(URI, "shared")
        with pytest.raises(exceptions.RegistryConflict):
            combined.resolver(base_uri=URI).lookup("#shared")
        with pytest.raises(exceptions.RegistryConflict):
            combined.resolver().lookup(f"{URI}#shared")

    def test_same_dynamic_anchor_in_different_subschemas(self):
        first = Registry().with_resource(
            URI,
            schema(
                **{
                    "$id": URI,
                    "$defs": {
                        "thing": {"$dynamicAnchor": "dyn", "side": "a"},
                    },
                },
            ),
        )
        second = Registry().with_resource(
            URI,
            schema(
                **{
                    "$id": URI,
                    "$defs": {
                        "thing": {"$dynamicAnchor": "dyn", "side": "b"},
                    },
                },
            ),
        )

        combined = first.combine(second, strict=True)

        assert (URI, "dyn") in combined._anchor_conflicts
        with pytest.raises(exceptions.RegistryConflict):
            combined.anchor(URI, "dyn")

    def test_equal_anchor_subschemas_share(self):
        contents = {
            "$id": URI,
            "$defs": {"thing": {"$anchor": "shared", "value": 1}},
        }
        first = Registry().with_resource(URI, schema(**contents))
        second = Registry().with_resource(URI, schema(**contents))

        combined = first.combine(second, strict=True)

        assert len(combined._anchor_conflicts) == 0
        anchor = combined.anchor(URI, "shared")
        assert anchor.value.name == "shared"
        assert anchor.value.resource.contents == contents["$defs"]["thing"]

    def test_different_anchor_names_do_not_conflict(self):
        first = Registry().with_resource(
            URI,
            schema(**{"$id": URI, "$anchor": "only-a", "side": "a"}),
        )
        second = Registry().with_resource(
            URI,
            schema(**{"$id": URI, "$anchor": "only-b", "side": "b"}),
        )

        combined = first.combine(second, strict=True)

        # The root resources themselves differ, so the URI is conflicted;
        # the distinct anchor names are not themselves anchor conflicts.
        assert (URI, "only-a") not in combined._anchor_conflicts
        assert (URI, "only-b") not in combined._anchor_conflicts

    def test_anchor_conflict_is_order_and_crawl_invariant(self):
        def build(side):
            return Registry().with_resource(
                URI,
                schema(
                    **{
                        "$id": URI,
                        "$defs": {
                            "thing": {"$anchor": "shared", "side": side},
                        },
                    },
                ),
            )

        a, b = build("a"), build("b")
        assert set(
            a.combine(b, strict=True)._anchor_conflicts,
        ) == {(URI, "shared")}
        assert set(
            b.combine(a, strict=True)._anchor_conflicts,
        ) == {(URI, "shared")}
        assert set(
            a.crawl().combine(b.crawl(), strict=True)._anchor_conflicts,
        ) == {(URI, "shared")}

    def test_conflicting_anchor_found_in_dynamic_scope_raises(self):
        outer = "http://example.com/dynamic/outer/"
        inner_ref = "foo"
        inner_node = {"$id": inner_ref, "$dynamicAnchor": "foo", "inner": True}
        first = Registry().with_resource(
            outer,
            schema(
                **{
                    "$id": outer,
                    "$dynamicAnchor": "foo",
                    "side": "a",
                    "$defs": {"foo": inner_node},
                },
            ),
        )
        second = Registry().with_resource(
            outer,
            schema(
                **{
                    "$id": outer,
                    "$dynamicAnchor": "foo",
                    "side": "b",
                    "$defs": {"foo": dict(inner_node)},
                },
            ),
        )
        combined = first.combine(second, strict=True)

        # Move from the (conflicted) outer base into the compatible inner
        # subschema; the outer URI is recorded in the dynamic scope.
        resolver = combined.resolver(base_uri=outer)
        inner = resolver.lookup(inner_ref)
        assert list(inner.resolver._previous) == [outer]

        with pytest.raises(exceptions.RegistryConflict, match=outer + "#foo"):
            inner.resolver.lookup("#foo")

    def test_compatible_dynamic_anchor_still_resolves(self):
        outer = "http://example.com/dynamic-ok/outer/"
        document = schema(
            **{
                "$id": outer,
                "$dynamicAnchor": "foo",
                "side": "same",
                "$defs": {"foo": {"$id": "foo", "$dynamicAnchor": "foo"}},
            },
        )
        combined = (
            Registry()
            .with_resource(outer, document)
            .combine(
                Registry().with_resource(outer, document),
                strict=True,
            )
        )

        inner = combined.resolver(base_uri=outer).lookup("foo")
        resolved = inner.resolver.lookup("#foo")

        assert resolved.contents["side"] == "same"

    def test_anchor_conflict_reached_via_registration_alias(self):
        canonical = "http://example.com/canonical/"
        first = Registry().with_resource(
            "http://example.com/alias-a",
            schema(
                **{
                    "$id": canonical,
                    "$defs": {"thing": {"$anchor": "shared", "side": "a"}},
                },
            ),
        )
        second = Registry().with_resource(
            "http://example.com/alias-b",
            schema(
                **{
                    "$id": canonical,
                    "$defs": {"thing": {"$anchor": "shared", "side": "b"}},
                },
            ),
        )
        combined = first.combine(second, strict=True)

        assert (canonical, "shared") in combined._anchor_conflicts
        # The caller asks via a registration alias, but anchor lookup falls
        # back to the resource's canonical ``$id`` and must still reject.
        with pytest.raises(
            exceptions.RegistryConflict,
            match=canonical + "#shared",
        ):
            combined.anchor("http://example.com/alias-a", "shared")


class TestJsonPointerIntoConflictingSubresource:
    def test_pointer_into_conflicting_subresource_raises(self):
        root = "http://example.com/pointer/root/"
        child_uri = root + "child"
        first = Registry().with_resource(
            root,
            schema(
                **{
                    "$id": root,
                    "$defs": {"child": {"$id": "child", "value": "a"}},
                },
            ),
        )
        second = Registry().with_resource(
            child_uri,
            schema(**{"$id": child_uri, "value": "b"}),
        )
        combined = first.combine(second, strict=True)

        with pytest.raises(exceptions.RegistryConflict, match=child_uri):
            combined.resolver().lookup(f"{root}#/$defs/child")

    def test_deep_pointer_through_conflicted_subresource_raises(self):
        root = "http://example.com/pointer/deep/"
        child_uri = root + "child"
        first = Registry().with_resource(
            root,
            schema(
                **{
                    "$id": root,
                    "$defs": {
                        "child": {
                            "$id": "child",
                            "$defs": {"leaf": {"type": "string"}},
                        },
                    },
                },
            ),
        )
        second = Registry().with_resource(
            child_uri,
            schema(
                **{
                    "$id": child_uri,
                    "$defs": {"leaf": {"type": "integer"}},
                },
            ),
        )
        combined = first.combine(second, strict=True)

        with pytest.raises(exceptions.RegistryConflict):
            combined.resolver().lookup(f"{root}#/$defs/child/$defs/leaf")

    def test_pointer_into_non_conflicting_subresource_works(self):
        root = "http://example.com/pointer/ok/"
        combined = (
            Registry()
            .with_resource(
                root,
                schema(
                    **{
                        "$id": root,
                        "$defs": {"child": {"$id": "child", "value": 42}},
                    },
                ),
            )
            .combine(Registry(), strict=True)
        )

        resolved = combined.resolver().lookup(f"{root}#/$defs/child")

        assert resolved.contents == {"$id": "child", "value": 42}
        assert resolved.resolver._base_uri == root + "child"


class TestStrictRetrievalChain:
    def test_conflicting_retrieved_document_raises_atomically(self):
        chain_uri = "http://example.com/chain/root"
        existing = Registry().with_resource(
            chain_uri,
            schema(**{"$id": chain_uri, "value": "old"}),
        )
        fetched = schema(**{"$id": chain_uri, "value": "new"})
        calls = []

        def retrieve(uri):
            calls.append(uri)
            return fetched

        strict = existing.combine(
            Registry(retrieve=retrieve),
            strict=True,
        )

        with pytest.raises(exceptions.RegistryConflict, match=chain_uri):
            strict.get_or_retrieve("http://example.com/fetched")
        assert calls == ["http://example.com/fetched"]

        # The rejected document's address was never added...
        with pytest.raises(exceptions.NoSuchResource):
            strict.contents("http://example.com/fetched")
        # ...and the chain's original definition is untouched.
        assert strict.contents(chain_uri)["value"] == "old"
        assert len(existing) == 1

    def test_conflicting_nested_names_of_retrieved_document_are_rejected(self):
        chain_child = "http://example.com/chain/child"
        existing = Registry().with_resource(
            "http://example.com/chain/root",
            schema(
                **{
                    "$id": "http://example.com/chain/root",
                    "$defs": {"child": {"$id": "child", "value": "old"}},
                },
            ),
        )
        fetched = schema(
            **{
                "$id": "http://example.com/fetch/root",
                "$defs": {
                    "child": {"$id": chain_child, "value": "new"},
                },
            },
        )

        strict = existing.combine(
            Registry(retrieve=lambda uri: fetched),
            strict=True,
        )

        with pytest.raises(exceptions.RegistryConflict, match=chain_child):
            strict.resolver().lookup("http://example.com/fetch/root")

        for uri in ("http://example.com/fetch/root", chain_child):
            with pytest.raises(
                (exceptions.NoSuchResource, exceptions.RegistryConflict),
            ):
                strict.contents(uri)

        # The pre-existing chain target still resolves.
        assert strict.resolver().lookup(chain_child).contents["value"] == "old"

    def test_conflicting_anchor_in_retrieved_document_is_rejected(self):
        existing = Registry().with_resource(
            "http://example.com/chain/",
            schema(
                **{
                    "$id": "http://example.com/chain/",
                    "$defs": {"thing": {"$anchor": "shared", "side": "old"}},
                },
            ),
        )
        fetched = schema(
            **{
                "$id": "http://example.com/fetched/",
                "$defs": {
                    "thing": {
                        "$id": "http://example.com/chain/",
                        "$anchor": "shared",
                        "side": "new",
                    },
                },
            },
        )

        strict = existing.combine(
            Registry(retrieve=lambda uri: fetched),
            strict=True,
        )

        with pytest.raises(exceptions.RegistryConflict):
            strict.get_or_retrieve("http://example.com/fetched/")

    def test_failed_retrieval_leaves_resolver_usable(self):
        chain_uri = "http://example.com/chain/root"
        existing = Registry().with_resource(
            chain_uri,
            schema(**{"$id": chain_uri, "value": "old"}),
        )
        strict = existing.combine(
            Registry(
                retrieve=lambda uri: schema(**{"$id": chain_uri, "v": 2}),
            ),
            strict=True,
        )
        resolver = strict.resolver()

        with pytest.raises(exceptions.RegistryConflict):
            resolver.lookup("http://example.com/new")

        resolved = resolver.lookup(chain_uri)
        assert resolved.contents["value"] == "old"

    def test_successful_retrieval_extends_only_returned_registry(self):
        good = schema(
            **{
                "$id": "http://example.com/fetched/good",
                "fresh": True,
                "$defs": {"child": {"$id": "child", "$anchor": "child"}},
            },
        )
        original = Registry().with_resource(
            "http://example.com/base",
            schema(**{"$id": "http://example.com/base"}),
        )
        strict = original.combine(
            Registry(retrieve=lambda uri: good),
            strict=True,
        )

        retrieved = strict.get_or_retrieve("http://example.com/fetched/good")

        assert retrieved.value.contents["fresh"] is True
        # The returned registry carries the document (and can crawl its
        # relative-id subresource / anchor)...
        crawled = retrieved.registry.crawl()
        assert (
            crawled.contents("http://example.com/fetched/child")["$anchor"]
            == "child"
        )
        assert retrieved.registry.anchor(
            "http://example.com/fetched/child",
            "child",
        ).value.resource.contents == {"$id": "child", "$anchor": "child"}
        # ...while the caller's registries keep their original views.
        assert "http://example.com/fetched/good" not in strict
        assert "http://example.com/fetched/good" not in original
        assert len(original) == 1

    def test_successful_retrieval_extends_resolver_chain(self):
        good = schema(
            **{
                "$id": "http://example.com/chain-good/",
                "$defs": {"child": {"$id": "child", "value": 7}},
            },
        )
        strict = Registry().combine(
            Registry(retrieve=lambda uri: good),
            strict=True,
        )

        resolved = strict.resolver().lookup("http://example.com/chain-good/")
        child = resolved.resolver.lookup("child")

        assert child.contents == {"$id": "child", "value": 7}

    def test_parallel_chains_retrieve_independently(self):
        calls = []
        good = schema(**{"$id": "http://example.com/parallel", "value": 1})

        def retrieve(uri):
            calls.append(uri)
            return good

        strict = Registry().combine(Registry(retrieve=retrieve), strict=True)
        first = strict.resolver().lookup("http://example.com/parallel")
        second = strict.resolver().lookup("http://example.com/parallel")

        assert first.contents == good.contents
        assert second.contents == good.contents
        assert calls == [
            "http://example.com/parallel",
            "http://example.com/parallel",
        ]

        # Each chain reuses its own retrieved document along further hops.
        assert first.resolver.lookup("#").contents == good.contents

    def test_strict_flag_on_plain_registry_guards_retrieval(self):
        chain_uri = "http://example.com/chain/root"
        registry = Registry(
            retrieve=lambda uri: schema(**{"$id": chain_uri, "v": "new"}),
            strict=True,
        ).with_resource(
            chain_uri,
            schema(**{"$id": chain_uri, "v": "old"}),
        )

        # Requesting an address not yet known retrieves a document whose own
        # ``$id`` collides with the existing chain definition.
        with pytest.raises(exceptions.RegistryConflict, match=chain_uri):
            registry.get_or_retrieve("http://example.com/entry")

        # The pre-existing definition is unaffected.
        assert registry.contents(chain_uri)["v"] == "old"

    def test_non_strict_retrieval_remains_last_wins(self):
        existing = Registry().with_resource(
            URI,
            schema(**{"$id": URI, "v": "old"}),
        )
        combined = existing.combine(
            Registry(retrieve=lambda uri: schema(**{"$id": URI, "v": "new"})),
        )

        retrieved = combined.get_or_retrieve("http://example.com/missing")
        # The retrieved document is inserted under the requested address;
        # it does not conflict-check because strict was not requested.
        assert retrieved.value.contents["v"] == "new"


class TestStrictCombineRetrievalFunctions:
    def test_strict_combine_keeps_a_single_retrieve_callback(self):
        def retrieve(uri):  # pragma: no cover
            pass

        first = Registry(retrieve=retrieve).with_resource(
            "http://example.com/1",
            Resource.opaque({}),
        )
        second = Registry().with_resource(
            "http://example.com/2",
            Resource.opaque({}),
        )

        combined = first.combine(second, strict=True)

        assert combined._retrieve is retrieve

    def test_strict_combine_still_rejects_conflicting_retrievers(self):
        def first_retrieve(uri):  # pragma: no cover
            pass

        def second_retrieve(uri):  # pragma: no cover
            pass

        first = Registry(retrieve=first_retrieve).with_resource(
            "http://example.com/1",
            Resource.opaque({}),
        )
        second = Registry(retrieve=second_retrieve).with_resource(
            "http://example.com/2",
            Resource.opaque({}),
        )

        with pytest.raises(ValueError, match="conflict.*retriev"):
            first.combine(second, strict=True)


class TestRegistryConflictException:
    def test_carries_ref(self):
        error = exceptions.RegistryConflict(ref=URI)
        assert error.ref == URI
        assert URI in str(error)

    def test_equality_and_hashing(self):
        assert exceptions.RegistryConflict(ref=URI) == (
            exceptions.RegistryConflict(ref=URI)
        )
        assert hash(exceptions.RegistryConflict(ref=URI)) == hash(
            exceptions.RegistryConflict(ref=URI),
        )
        assert exceptions.RegistryConflict(ref=URI) != (
            exceptions.RegistryConflict(ref="http://example.com/other")
        )
        assert exceptions.RegistryConflict(ref=URI) != RuntimeError(URI)

    def test_is_an_exception(self):
        assert issubclass(exceptions.RegistryConflict, Exception)


class TestStrictAdditionHelper:
    def test_anchor_collision_with_existing_namespace(self):
        uri = "http://example.com/anchor-only"
        old_anchor = Anchor(
            name="foo",
            resource=DRAFT202012.create_resource(
                {"$anchor": "foo", "side": "old"},
            ),
        )
        existing = Registry(
            anchors=HashTrieMap({(uri, "foo"): old_anchor}),
        )
        added = DRAFT202012.create_resource(
            {"$schema": DIALECT, "$anchor": "foo", "side": "new"},
        )

        conflict = Registry._strict_addition_conflict(existing, uri, added)

        assert isinstance(conflict, exceptions.RegistryConflict)
        assert conflict.ref == f"{uri}#foo"

    def test_compatible_anchor_addition_returns_none(self):
        uri = "http://example.com/anchor-ok"
        contents = {"$schema": DIALECT, "$anchor": "foo", "side": "same"}
        existing_anchor = Anchor(
            name="foo",
            resource=DRAFT202012.create_resource(contents),
        )
        existing = Registry(
            anchors=HashTrieMap({(uri, "foo"): existing_anchor}),
        )
        added = DRAFT202012.create_resource(contents)

        assert Registry._strict_addition_conflict(existing, uri, added) is None
