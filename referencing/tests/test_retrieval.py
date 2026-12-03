from functools import lru_cache
import json
import threading

import pytest

from referencing import Registry, Resource, exceptions
from referencing.jsonschema import DRAFT202012
from referencing.retrieval import RevocableRetriever, to_cached_resource

DIALECT = "https://json-schema.org/draft/2020-12/schema"


def document(**extra):
    return {"$schema": DIALECT, **extra}


class TestRevocableRetriever:
    def test_fetch_transforms_json_into_draft_2020_12_resource(self):
        document = {"$schema": DIALECT, "foo": "bar"}
        source = RevocableRetriever(lambda uri: json.dumps(document))

        registry = Registry(retrieve=source)
        got = registry.get_or_retrieve("urn:example:foo")

        expected = DRAFT202012.create_resource(document)
        assert got.value == expected
        assert got.value._specification == DRAFT202012

    def test_defaults_to_draft_2020_12(self):
        schema = {"foo": "bar"}
        source = RevocableRetriever(lambda uri: json.dumps(schema))

        got = Registry(retrieve=source).get_or_retrieve("urn:example:foo")
        assert got.value._specification == DRAFT202012

    def test_revoke_returns_none_and_is_idempotent(self):
        source = RevocableRetriever(lambda uri: "{}")
        assert source.revoke("urn:example:foo") is None
        assert source.revoke("urn:example:foo") is None

    @pytest.mark.parametrize(
        "uri",
        [
            "urn:example:foo#bar",
            "http://example.com/foo#",
            "urn:example:foo#/",
        ],
    )
    def test_revoking_a_uri_with_a_fragment_is_an_error(self, uri):
        source = RevocableRetriever(lambda uri: "{}")
        with pytest.raises(ValueError, match="fragment"):
            source.revoke(uri)

    @pytest.mark.parametrize(
        "uri",
        ["/absolute/path", "../relative", "foo", "example.com/foo"],
    )
    def test_revoking_a_non_absolute_uri_is_an_error(self, uri):
        source = RevocableRetriever(lambda uri: "{}")
        with pytest.raises(ValueError, match="absolute"):
            source.revoke(uri)

    def test_revoked_uri_is_no_longer_retrievable(self):
        source = RevocableRetriever(lambda uri: json.dumps(document()))
        registry = Registry(retrieve=source)

        got = registry.get_or_retrieve("urn:example:foo")
        source.revoke("urn:example:foo")

        with pytest.raises(exceptions.RevokedResource):
            got.registry.get_or_retrieve("urn:example:foo")

    def test_revoked_uri_is_not_fetched_again(self):
        calls = []

        def fetch(uri):
            calls.append(uri)
            return json.dumps(document())

        source = RevocableRetriever(fetch)
        registry = Registry(retrieve=source)
        registry.get_or_retrieve("urn:example:foo")
        source.revoke("urn:example:foo")

        with pytest.raises(exceptions.RevokedResource):
            Registry(retrieve=source).get_or_retrieve("urn:example:foo")
        assert calls == ["urn:example:foo"]

    def test_other_documents_remain_retrievable(self):
        documents = {
            "urn:example:one": json.dumps(document(foo=1)),
            "urn:example:two": json.dumps(document(foo=2)),
        }
        source = RevocableRetriever(documents.__getitem__)
        registry = Registry(retrieve=source)

        registry.get_or_retrieve("urn:example:one")
        registry.get_or_retrieve("urn:example:two")
        source.revoke("urn:example:one")

        got = Registry(retrieve=source).get_or_retrieve("urn:example:two")
        assert got.value.contents["foo"] == 2

    def test_manually_registered_resources_still_work(self):
        source = RevocableRetriever(
            lambda uri: pytest.fail("should not fetch"),
        )
        resource = DRAFT202012.create_resource(document(foo="bar"))
        registry = Registry(retrieve=source).with_resource(
            "urn:example:foo",
            resource,
        )
        registry.get_or_retrieve("urn:example:foo")
        assert registry.contents("urn:example:foo")["foo"] == "bar"

    def test_new_registry_with_a_different_alias_is_still_revoked(self):
        schema = document(**{"$id": "urn:example:canonical"})
        source = RevocableRetriever(lambda uri: json.dumps(schema))
        Registry(retrieve=source).get_or_retrieve("urn:example:alias")
        source.revoke("urn:example:canonical")

        with pytest.raises(exceptions.RevokedResource):
            Registry(retrieve=source).get_or_retrieve("urn:example:other")


class TestRevokedAliasesAndAnchors:
    SCHEMA = document(
        **{
            "$id": "http://example.com/root",
            "$anchor": "rootAnchor",
            "$defs": {
                "child": {
                    "$id": "http://example.com/child",
                    "$anchor": "childAnchor",
                    "$defs": {"nested": {"$anchor": "nestedAnchor"}},
                },
            },
        },
    )

    def registry(self):
        def fetch(uri):
            if uri == "http://example.com/root":
                return json.dumps(self.SCHEMA)
            raise exceptions.NoSuchResource(ref=uri)

        source = RevocableRetriever(fetch)
        got = Registry(retrieve=source).get_or_retrieve(
            "http://example.com/root",
        )
        # The fetch fallback is exercised by retrieving an unknown URI.
        with pytest.raises(exceptions.NoSuchResource):
            got.registry.get_or_retrieve("http://example.com/unknown")
        return got.registry.crawl(), source

    def test_ids_and_subresources_are_revoked(self):
        registry, source = self.registry()
        source.revoke("http://example.com/root")

        for uri in [
            "http://example.com/root",
            "http://example.com/child",
        ]:
            with pytest.raises(exceptions.RevokedResource):
                registry.contents(uri)

    def test_anchors_are_revoked(self):
        registry, source = self.registry()
        resolver = registry.resolver(base_uri="http://example.com/root")
        assert resolver.lookup("#rootAnchor").contents["$id"] == (
            "http://example.com/root"
        )

        source.revoke("http://example.com/root")
        with pytest.raises(exceptions.RevokedResource):
            resolver.lookup("#rootAnchor")
        with pytest.raises(exceptions.RevokedResource):
            resolver.lookup("http://example.com/child#childAnchor")

    def test_anchor_on_a_new_registry_is_revoked(self):
        source = RevocableRetriever(lambda uri: json.dumps(self.SCHEMA))
        Registry(retrieve=source).get_or_retrieve("http://example.com/root")
        source.revoke("http://example.com/child")

        with pytest.raises(exceptions.RevokedResource):
            (
                Registry(retrieve=source)
                .get_or_retrieve("http://example.com/root")
                .registry.anchor("http://example.com/child", "childAnchor")
            )

    def test_revoked_by_anchor_name_does_not_resurrect(self):
        registry, source = self.registry()
        source.revoke("http://example.com/child")

        with pytest.raises(exceptions.RevokedResource):
            registry.contents("http://example.com/child")

    def test_revoking_an_alias_revokes_the_canonical_document(self):
        registry, source = self.registry()
        source.revoke("http://example.com/child")

        with pytest.raises(exceptions.RevokedResource):
            registry.contents("http://example.com/root")

    def test_other_resources_are_unaffected(self):
        registry, source = self.registry()
        other = DRAFT202012.create_resource(document(foo="other"))
        registry = registry.with_resource("http://example.com/other", other)
        source.revoke("http://example.com/root")

        assert registry.contents("http://example.com/other")["foo"] == "other"

    def test_already_handed_out_contents_are_unchanged(self):
        registry, source = self.registry()
        got = registry.get_or_retrieve("http://example.com/root")

        source.revoke("http://example.com/root")

        assert got.value.contents["$id"] == "http://example.com/root"

    def test_manually_replacing_a_revoked_resource_unrevokes_the_name(self):
        registry, source = self.registry()
        source.revoke("http://example.com/root")

        replacement = DRAFT202012.create_resource(document(foo="new"))
        registry = registry.with_resource(
            "http://example.com/root",
            replacement,
        )
        assert registry.contents("http://example.com/root")["foo"] == "new"

    def test_another_retriever_is_unaffected(self):
        _, source = self.registry()
        source.revoke("http://example.com/root")

        other = RevocableRetriever(lambda uri: json.dumps(self.SCHEMA))
        got = Registry(retrieve=other).get_or_retrieve(
            "http://example.com/root",
        )
        assert got.value.contents["$id"] == "http://example.com/root"

    def test_scalar_documents_can_be_retrieved_and_revoked(self):
        source = RevocableRetriever(lambda uri: "true")
        got = Registry(retrieve=source).get_or_retrieve("urn:example:true")
        assert got.value.contents is True

        source.revoke("urn:example:true")
        with pytest.raises(exceptions.RevokedResource):
            got.registry.contents("urn:example:true")

    def test_scalar_subresources_are_ignored_when_tracking_contents(self):
        schema = document(
            **{"$defs": {"true": True, "false": False}},
        )
        source = RevocableRetriever(lambda uri: json.dumps(schema))
        got = Registry(retrieve=source).get_or_retrieve("urn:example:foo")
        source.revoke("urn:example:foo")

        with pytest.raises(exceptions.RevokedResource):
            got.registry.contents("urn:example:foo")

    def test_lookup_of_a_bool_resource_is_checked(self):
        resource = DRAFT202012.create_resource(True)
        registry = Registry().with_resource("urn:example:true", resource)
        assert registry.contents("urn:example:true") is True

    def test_anchor_of_an_unrevoked_resource_still_resolves(self):
        registry, source = self.registry()
        replacement = DRAFT202012.create_resource(
            document(**{"$anchor": "other"}, foo="new"),
        )
        registry = registry.with_resource(
            "http://example.com/other",
            replacement,
        )
        source.revoke("http://example.com/root")

        anchor = registry.anchor("http://example.com/other", "other").value
        assert anchor.resource == replacement

    def test_resolver_lookup_raises_revoked_resource(self):
        registry, source = self.registry()
        resolver = registry.resolver(base_uri="http://example.com/root")
        source.revoke("http://example.com/root")

        with pytest.raises(exceptions.RevokedResource):
            resolver.lookup("http://example.com/child")
        with pytest.raises(exceptions.RevokedResource):
            registry.anchor("http://example.com/root", "rootAnchor")


class TestRevokedResourceException:
    def test_is_unresolvable(self):
        assert issubclass(exceptions.RevokedResource, exceptions.Unresolvable)

    def test_equality_and_hashing(self):
        one = exceptions.RevokedResource("urn:example:foo")
        two = exceptions.RevokedResource("urn:example:foo")
        assert one == two
        assert hash(one) == hash(two)
        assert exceptions.RevokedResource("urn:other") != one

    def test_string(self):
        error = exceptions.RevokedResource("urn:example:foo")
        assert str(error) == "'urn:example:foo' has been revoked."


class TestConcurrentRevocation:
    def test_revoke_returns_while_a_fetch_is_in_flight(self):
        started = threading.Event()
        proceed = threading.Event()

        def fetch(uri):
            started.set()
            proceed.wait(10)
            return json.dumps(document(foo="late"))

        source = RevocableRetriever(fetch)
        registry = Registry(retrieve=source)
        results = {}

        def retrieve():
            try:
                results["got"] = registry.get_or_retrieve("urn:example:foo")
            except exceptions.RevokedResource as error:
                results["error"] = error

        thread = threading.Thread(target=retrieve)
        thread.start()
        assert started.wait(10)

        source.revoke("urn:example:foo")
        proceed.set()
        thread.join(10)

        assert isinstance(results["error"], exceptions.RevokedResource)

    def test_late_text_does_not_enter_the_registry(self):
        started = threading.Event()
        proceed = threading.Event()

        def fetch(uri):
            started.set()
            proceed.wait(10)
            return json.dumps(document(foo="late"))

        source = RevocableRetriever(fetch)
        registry = Registry(retrieve=source)
        results = {}

        def retrieve():
            try:
                results["got"] = registry.get_or_retrieve("urn:example:foo")
            except exceptions.RevokedResource as error:
                results["error"] = error

        thread = threading.Thread(target=retrieve)
        thread.start()
        assert started.wait(10)

        source.revoke("urn:example:foo")
        proceed.set()
        thread.join(10)

        assert "got" not in results
        with pytest.raises(exceptions.RevokedResource):
            registry.get_or_retrieve("urn:example:foo")



class TestToCachedResource:
    def test_it_caches_retrieved_resources(self):
        contents = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
        stack = [json.dumps(contents)]

        @to_cached_resource()
        def retrieve(uri):
            return stack.pop()

        registry = Registry(retrieve=retrieve)

        expected = Resource.from_contents(contents)

        got = registry.get_or_retrieve("urn:example:schema")
        assert got.value == expected

        # And a second time we get the same value.
        again = registry.get_or_retrieve("urn:example:schema")
        assert again.value is got.value

    def test_custom_loader(self):
        contents = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
        stack = [json.dumps(contents)[::-1]]

        @to_cached_resource(loads=lambda s: json.loads(s[::-1]))
        def retrieve(uri):
            return stack.pop()

        registry = Registry(retrieve=retrieve)

        expected = Resource.from_contents(contents)

        got = registry.get_or_retrieve("urn:example:schema")
        assert got.value == expected

        # And a second time we get the same value.
        again = registry.get_or_retrieve("urn:example:schema")
        assert again.value is got.value

    def test_custom_from_contents(self):
        contents = {}
        stack = [json.dumps(contents)]

        @to_cached_resource(from_contents=DRAFT202012.create_resource)
        def retrieve(uri):
            return stack.pop()

        registry = Registry(retrieve=retrieve)

        expected = DRAFT202012.create_resource(contents)

        got = registry.get_or_retrieve("urn:example:schema")
        assert got.value == expected

        # And a second time we get the same value.
        again = registry.get_or_retrieve("urn:example:schema")
        assert again.value is got.value

    def test_custom_cache(self):
        schema = {"$schema": "https://json-schema.org/draft/2020-12/schema"}
        mapping = {
            "urn:example:1": dict(schema, foo=1),
            "urn:example:2": dict(schema, foo=2),
            "urn:example:3": dict(schema, foo=3),
        }

        resources = {
            uri: Resource.from_contents(contents)
            for uri, contents in mapping.items()
        }

        @to_cached_resource(cache=lru_cache(maxsize=2))
        def retrieve(uri):
            return json.dumps(mapping.pop(uri))

        registry = Registry(retrieve=retrieve)

        got = registry.get_or_retrieve("urn:example:1")
        assert got.value == resources["urn:example:1"]
        assert registry.get_or_retrieve("urn:example:1").value is got.value
        assert registry.get_or_retrieve("urn:example:1").value is got.value

        got = registry.get_or_retrieve("urn:example:2")
        assert got.value == resources["urn:example:2"]
        assert registry.get_or_retrieve("urn:example:2").value is got.value
        assert registry.get_or_retrieve("urn:example:2").value is got.value

        # This still succeeds, but evicts the first URI
        got = registry.get_or_retrieve("urn:example:3")
        assert got.value == resources["urn:example:3"]
        assert registry.get_or_retrieve("urn:example:3").value is got.value
        assert registry.get_or_retrieve("urn:example:3").value is got.value

        # And now this fails (as we popped the value out of `mapping`)
        with pytest.raises(exceptions.Unretrievable):
            registry.get_or_retrieve("urn:example:1")
