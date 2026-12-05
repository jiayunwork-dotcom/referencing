============
Introduction
============

When authoring JSON documents, it is often useful to be able to reference other JSON documents, or to reference subsections of other JSON documents.

This kind of JSON referencing has historically been defined by various specifications, with slightly differing behavior.
The JSON Schema specifications, for instance, define :kw:`$ref` and :kw:`$dynamicRef` keywords to allow schema authors to combine multiple schemas together for reuse or deduplication as part of authoring JSON schemas.

The `referencing <index>` library was written in order to provide a simple, well-behaved and well-tested implementation of JSON reference resolution in a way which can be used across multiple specifications or specification versions.


Core Concepts
-------------

There are 3 main objects to be aware of:

    * `referencing.Registry`, which represents a specific immutable set of resources (either in-memory or retrievable)
    * `referencing.Specification`, which represents a specific specification, such as JSON Schema Draft 7, which can have differing referencing behavior from other specifications or even versions of JSON Schema.
      JSON Schema-specific specifications live in the `referencing.jsonschema` module and are named like `referencing.jsonschema.DRAFT202012`.
    * `referencing.Resource`, which represents a specific resource (often a Python `dict`) *along* with a specific `referencing.Specification` it is to be interpreted under.

As a concrete example, the simple JSON Schema ``{"type": "integer"}`` may be interpreted as a schema under either Draft 2020-12 or Draft 4 of the JSON Schema specification (amongst others); in draft 2020-12, the float ``2.0`` must be considered an integer, whereas in draft 4, it potentially is not.
If you mean the former (i.e. to associate this schema with draft 2020-12), you'd use ``referencing.Resource(contents={"type": "integer"}, specification=referencing.jsonschema.DRAFT202012)``, whereas for the latter you'd use `referencing.jsonschema.DRAFT4`.

A resource may be identified via one or more URIs, either because they identify themselves in a way proscribed by their specification (e.g. an :kw:`$id` keyword in suitable versions of the JSON Schema specification), or simply because you wish to externally associate a URI with the resource, regardless of a specification-specific way to refer to itself.
You could add the aforementioned simple JSON Schema resource to a `referencing.Registry` by creating an empty registry and then identifying it via some URI:

.. testcode::

    from referencing import Registry, Resource
    from referencing.jsonschema import DRAFT202012
    resource = Resource(contents={"type": "integer"}, specification=DRAFT202012)
    registry = Registry().with_resource(uri="http://example.com/my/resource", resource=resource)
    print(registry)

.. testoutput::

   <Registry (1 uncrawled resource)>

.. note::

    `referencing.Registry` is an entirely immutable object.
    All of its methods which add resources to itself return *new* registry objects containing the added resource.

You could also confirm your resource is in the registry if you'd like, via `referencing.Registry.contents`, which will show you the contents of a resource at a given URI:

.. testcode::

   print(registry.contents("http://example.com/my/resource"))

.. testoutput::

   {'type': 'integer'}


Populating Registries
---------------------

There are a few different methods you can use to populate registries with resources.
Which one you want to use depends on things like:

    * do you already have an instance of `referencing.Resource`, or are you creating one out of some loaded JSON?
      If not, does the JSON have some sort of identifier that can be used to determine which specification it belongs to (e.g. the JSON Schema :kw:`$schema` keyword)?
    * does your resource have an internal ID (e.g. the JSON Schema :kw:`$id` keyword)?
    * do you have additional (external) URIs you want to refer to the same resource as well?
    * do you have one resource to add or many?

We'll assume for example's sake that we're dealing with JSON Schema resources for the following examples, and we'll furthermore assume you have some initial `referencing.Registry` to add them to, perhaps an empty one:

.. testcode::

    from referencing import Registry
    initial_registry = Registry()

Recall that registries are immutable, so we'll be "adding" our resources by creating new registries containing the additional resource(s) we add.

In the ideal case, you have a JSON Schema with an internal ID, and which also identifies itself for a specific version of JSON Schema e.g.:

.. code:: json

    {
      "$id": "urn:example:my-schema",
      "$schema": "https://json-schema.org/draft/2020-12/schema",
      "type": "integer"
    }

If you have such a schema in some JSON text, and wish to add a resource to our registry and be able to identify it using its internal ID (``urn:example:my-schema``) you can simply use:

.. testcode::

    import json

    loaded = json.loads(
        """
        {
          "$id": "urn:example:my-schema",
          "$schema": "https://json-schema.org/draft/2020-12/schema",
          "type": "integer"
        }
        """,
    )
    resource = Resource.from_contents(loaded)
    registry = resource @ initial_registry

which will give you a registry with our resource added to it.
Let's check by using `Registry.contents`, which takes a URI and should show us the contents of our resource:

.. testcode::

    print(registry.contents("urn:example:my-schema"))

.. testoutput::

    {'$id': 'urn:example:my-schema', '$schema': 'https://json-schema.org/draft/2020-12/schema', 'type': 'integer'}

If your schema did *not* have a :kw:`$schema` keyword, you'd get an error:

.. testcode::

    another = json.loads(
        """
        {
          "$id": "urn:example:my-second-schema",
          "type": "integer"
        }
        """,
    )
    print(Resource.from_contents(another))

.. testoutput::

    Traceback (most recent call last):
        ...
    referencing.exceptions.CannotDetermineSpecification: {'$id': 'urn:example:my-second-schema', 'type': 'integer'}

which is telling you that the resource you've tried to create is ambiguous -- there's no way to know which version of JSON Schema you intend it to be written for.

You can of course instead directly create a `Resource`, instead of using `Resource.from_contents`, which will allow you to specify which version of JSON Schema you're intending your schema to be written for:

.. testcode::

    import referencing.jsonschema
    second = Resource(contents=another, specification=referencing.jsonschema.DRAFT202012)

and now of course can add it as above:

.. testcode::

    registry = second @ registry
    print(registry.contents("urn:example:my-second-schema"))

.. testoutput::

    {'$id': 'urn:example:my-second-schema', 'type': 'integer'}

As a shorthand, you can also use `Specification.create_resource` to create a `Resource` slightly more tersely.
E.g., an equivalent way to create the above resource is:

.. testcode::

    second_again = referencing.jsonschema.DRAFT202012.create_resource(another)
    print(second_again == second)

.. testoutput::

    True

If your resource doesn't contain an :kw:`$id` keyword, you'll get a different error if you attempt to add it to a registry:

.. testcode::

    third = Resource(
        contents=json.loads("""{"type": "integer"}"""),
        specification=referencing.jsonschema.DRAFT202012,
    )
    registry = third @ registry

.. testoutput::

    Traceback (most recent call last):
        ...
    referencing.exceptions.NoInternalID: Resource(contents={'type': 'integer'}, _specification=<Specification name='draft2020-12'>)

which is now saying that there's no way to add this resource to a registry directly, as it has no ``$id`` -- you must provide whatever URI you intend to use to refer to this resource to be able to add it.

You can do so using `referencing.Registry.with_resource` instead of the `@ operator <referencing.Registry.__rmatmul__>` which we have used thus far, and which takes the explicit URI you wish to use as an argument:

.. testcode::

    registry = registry.with_resource(uri="urn:example:my-third-schema", resource=third)

which now allows us to use the URI we associated with our third resource to retrieve it:

.. testcode::

    print(registry.contents("urn:example:my-third-schema"))

.. testoutput::

    {'type': 'integer'}

If you have more than one resource to add, you can use `Registry.with_resources` (with an ``s``) to add many at once, or, if they meet the criteria to use ``@``, you can use ``[one, two, three] @ registry`` to add all three resources at once.

You may also want to have a look at `Registry.with_contents` for a further method to add resources to a registry without constructing a `Resource` object yourself.


Dynamically Retrieving Resources
--------------------------------

Sometimes one wishes to dynamically retrieve or construct `Resource`\ s which *don't* already live in-memory within a `Registry`.
This might be resources retrieved dynamically from a database, from files somewhere on disk, from some arbitrary place over the internet, or from the like.
We'll refer to such resources not present in-memory as *external resources*.

The ``retrieve`` argument to ``Registry`` objects can be used to configure a callable which will be used anytime a requested URI is *not* present in the registry, thereby allowing you to retrieve it from whichever location it lives in.
Here's an example of automatically retrieving external references by downloading them via :httpx:`httpx </>`, illustrated by then automatically retrieving one of the JSON Schema metaschemas from the network:

.. code:: python

    from referencing import Registry, Resource
    import httpx


    def retrieve_via_httpx(uri):
        response = httpx.get(uri)
        return Resource.from_contents(response.json())


    registry = Registry(retrieve=retrieve_via_httpx)
    resolver = registry.resolver()
    print(resolver.lookup("https://json-schema.org/draft/2020-12/schema"))

.. note::

    In the case of JSON Schema, the specifications generally discourage implementations from automatically retrieving these sorts of external resources over the network due to potential security implications.
    See :kw:`schema-references` in particular.

    `referencing` will of course therefore not do any such thing automatically, and this section generally assumes that you have personally considered the security implications for your own use case.

Caching
^^^^^^^

A common concern in these situations is also to *cache* the resulting resource such that repeated lookups of the same URI do not repeatedly call your retrieval function and thereby make network calls, hit the filesystem, etc.

You are of course free to use whatever caching mechanism is convenient  even if it uses caching functionality entirely unrelated to this library (e.g. one specific to ``httpx`` in the above example, or one using `functools.lru_cache` internally).

Nonetheless, because it is so common to retrieve a JSON string and construct a resource from it, `referencing.retrieval.to_cached_resource` is a decorator which can help.
If you use it, your retrieval callable should return a `str`, not a `Resource`, as the decorator will handle deserializing your response and constructing a `Resource` from it (this is mostly because otherwise, deserialized JSON is generally not hashable if it ends up being a Python `dict`).

The above example would be written:


.. code:: python

    from referencing import Registry, Resource
    import httpx
    import referencing.retrieval


    @referencing.retrieval.to_cached_resource()
    def cached_retrieve_via_httpx(uri):
        return httpx.get(uri).text


    registry = Registry(retrieve=cached_retrieve_via_httpx)
    resolver = registry.resolver()
    print(resolver.lookup("https://json-schema.org/draft/2020-12/schema"))

It is otherwise functionally equivalent to the above, other than that retrieval will not repeatedly make a web request.


Sharing Resources Across Registries
-----------------------------------

Sometimes a number of otherwise-independent projects each maintain their own `referencing.Registry`, but all of them also rely on a common, *shared* set of resources -- e.g. a reviewed set of schemas whose entry points every project imports, whilst each project remains free to define its own private resources, even under URIs which also exist in the shared set.

`referencing.Registry.resolver` supports this workflow via its ``shared`` and ``imports`` arguments.
The former is another `referencing.Registry` containing the shared resources, and the latter is a collection of absolute URIs (without fragments) which are to be imported from it:

.. testcode::

    from referencing import Registry, Resource

    shared = Registry().with_resource(
        uri="https://example.com/schemas/reviewed",
        resource=Resource.opaque(contents={"reviewed": True}),
    )
    private = Registry().with_resource(
        uri="https://example.com/schemas/reviewed",
        resource=Resource.opaque(contents={"private": True}),
    )
    resolver = private.resolver(
        shared=shared,
        imports=("https://example.com/schemas/reviewed",),
    )

References to imported URIs resolve against the shared registry, even when the private registry contains a resource under the very same URI:

.. testcode::

    print(resolver.lookup("https://example.com/schemas/reviewed").contents)

.. testoutput::

    {'reviewed': True}

References to any other URI resolve against the private registry as usual:

.. testcode::

    private = private.with_resource(
        uri="https://example.com/schemas/mine",
        resource=Resource.opaque(contents={"mine": True}),
    )
    resolver = private.resolver(
        shared=shared,
        imports=("https://example.com/schemas/reviewed",),
    )
    print(resolver.lookup("https://example.com/schemas/mine").contents)

.. testoutput::

    {'mine': True}

Empty references and plain fragments always stay within the registry currently being resolved against, as do all references looked up before any imported URI is encountered.
Once a reference *does* resolve to an imported URI, the rest of that resolution chain -- including any further URIs, even ones which were never imported -- resolves against the shared registry alone:

.. testcode::

    resolved = resolver.lookup("https://example.com/schemas/reviewed")
    print(resolved.resolver.lookup("https://example.com/schemas/mine"))

.. testoutput::

    Traceback (most recent call last):
        ...
    referencing.exceptions.Unresolvable: https://example.com/schemas/mine

The two registries never fall back to one another: a URI which cannot be found (or retrieved) in the registry selected for it is simply unresolvable, even if the other registry happens to contain it.
Registered resources, lazily-discovered subresources and aliases, anchors, and any ``retrieve`` callback are all consulted on the selected registry only, and resources retrieved along one resolution chain are reused within that chain alone.
Both registries, as well as any resolver you hold onto, remain immutable throughout, so parallel resolution chains each keep their own view.

Imported URIs must be absolute and must not contain fragments, and providing them without a shared registry is an error:

.. testcode::

    private.resolver(imports=("https://example.com/schemas/reviewed",))

.. testoutput::

    Traceback (most recent call last):
        ...
    ValueError: Cannot declare imports without providing a shared registry.


Strictly Combining Registries
-----------------------------

When each team maintains its own Draft 2020-12 schemas in a separate `Registry` and the registries are only merged at release time, the default `Registry.combine` is a last-wins merge: a URI defined in several registries ends up with whichever definition was merged last, and resource bodies and anchors are merged independently.  It is therefore possible for the body at a URI to come from one schema while the anchors discovered under that URI come from another.

Pass ``strict=True`` to `Registry.combine` to merge with whole-namespace conflict checking:

.. testcode::

    from referencing import Registry, exceptions
    from referencing.jsonschema import DRAFT202012

    DIALECT = "https://json-schema.org/draft/2020-12/schema"

    def schema(**keywords):
        return DRAFT202012.create_resource({"$schema": DIALECT, **keywords})

    order = "https://example.com/schemas/order"
    platform = Registry().with_resource(
        order,
        schema(**{"$id": order, "type": "object"}),
    )
    catalog = Registry().with_resource(
        order,
        schema(**{"$id": order, "type": "object"}),
    )

    merged = platform.combine(catalog, strict=True)
    print(merged.contents(order)["type"])

.. testoutput::

    object

Omitting ``strict``, or passing ``strict=False``, keeps the historical last-wins behavior exactly.

Both the address a resource was registered under and the resource's own ``$id`` count as resource addresses, and a subschema's relative ``$id`` is expanded against the base URI of the resource containing it.  Two resources which occupy the same fragmentless URI may be shared only when their JSON values *and* JSON types are identical (so e.g. ``True`` and ``1`` are different definitions).  Otherwise the merged registry records a `referencing.exceptions.RegistryConflict` for that address:

.. testcode::

    invoice = "https://example.com/schemas/invoice"
    sales = Registry().with_resource(
        invoice,
        schema(**{"$id": invoice, "type": "object"}),
    )
    billing = Registry().with_resource(
        invoice,
        schema(**{"$id": invoice, "type": "string"}),
    )
    merged = sales.combine(billing, strict=True)

    try:
        merged.contents(invoice)
    except exceptions.RegistryConflict as error:
        print(error)

.. testoutput::

    Strict registry merge conflict at 'https://example.com/schemas/invoice': two incompatible resources or anchors claim the same address.

Conflicts are reported lazily: `Registry.combine` still returns a registry, but every way of reaching a conflicting name raises the same exception -- `Registry.contents`, `Registry.get_or_retrieve`, `Registry.anchor`, and `Resolver.lookup`, including a JSON Pointer that walks into a conflicting subresource and a conflicting ``$dynamicAnchor`` found while searching the dynamic scope.  Non-conflicting targets remain fully usable, combining never calls a retrieval callback, and the conclusion is independent of the order in which registries are combined and of whether any input was crawled beforehand.

Anchors are checked as well: two content-different subschemas which declare the same ``$anchor`` or ``$dynamicAnchor`` under one base URI conflict even when those subschemas have no ``$id`` of their own; identical anchor declarations are shared.

Strict checking also applies to documents fetched on demand along a resolution chain.  If a retrieved document exposes a resource or anchor which conflicts with a definition already in the chain, the call raises `referencing.exceptions.RegistryConflict` and the entire document -- every new address and anchor it brings -- is discarded atomically.  The registry and resolver already held by the caller, as well as the original combined inputs, keep their previous definitions; a successful retrieval only extends the registry (and resolver) returned by that call, so parallel resolution chains keep their own views:

.. testcode::

    root = "https://example.com/schemas/root"
    base = Registry().with_resource(
        root,
        schema(**{"$id": root, "version": 1}),
    )
    strict = base.combine(
        Registry(retrieve=lambda uri: schema(**{"$id": root, "version": 2})),
        strict=True,
    )

    try:
        strict.get_or_retrieve("https://example.com/schemas/fetched")
    except exceptions.RegistryConflict as error:
        print(error.ref)

    print(strict.contents(root)["version"])

.. testoutput::

    https://example.com/schemas/root
    1
