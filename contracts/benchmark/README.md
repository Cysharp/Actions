# Benchmark configuration v1

`configuration.schema.json` defines the public configuration shape. All properties are required except `build.*.version`, which is required only for `source: nuget` and forbidden for `source: repository`.

The wire reader also rejects duplicate properties, null, non-UTF-8 input, comments, trailing commas, fractional or exponent number notation, and documents larger than 16 KiB. JSON Schema alone does not enforce these lexical rules. The service separately checks approved catalog combinations, streams × channels ≤ 10000, and total duration plus 300 seconds of preparation and collection against the requested runtime.

Canonical JSON uses decoded property names sorted with ordinal ordering, preserved array order, base-10 integer notation, and no whitespace. Strings are ASCII and are written without unnecessary escapes. The SHA-256 digest uses the canonical UTF-8 bytes, with no BOM or trailing newline. Fixtures include the original document, canonical representation, and digest.

Catalog authorization and resource control are service responsibilities. This contract does not authorize deployment and contains no operational settings.
