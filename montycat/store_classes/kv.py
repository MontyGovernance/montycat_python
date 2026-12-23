from ..core.engine import Engine, send_data
from ..core.tools import Pointer, Timestamp, SearchMode
from ..store_functions.store_generic_functions import \
    handle_limit, convert_to_binary_query, convert_custom_key, \
    convert_custom_keys, convert_custom_keys_values, normalize_bools
from typing import Union, get_args, get_origin
from typing_extensions import deprecated
from types import UnionType
import orjson
import asyncio
import math

class generic_kv:
    store: str = ""
    # Set by connect_engine. Defaults to None so a keyspace used before
    # connecting still resolves the attribute and simply connects per request.
    pool = None
    # Likewise: None coerces to "no TLS", the same default an Engine carries.
    tls_options = None

    @classmethod
    async def subscribe(cls, key: Union[str, None] = None, custom_key: Union[str, None] = None, callback=None, subscription_port: Union[int, None] = None):
        """
        Subscribe to real-time changes for a key or the entire keyspace.
        Works for both in-memory and persistent keyspaces.

        Args:
            key: The key to subscribe to. If None, subscribes to the entire keyspace.
            custom_key: A custom key to subscribe to. Converted to internal format.
            callback: A function called with response data as it is received.
        Returns:
            A tuple of (task, stop_event). Call stop_event.set() to stop the subscription.
            The task finishes when the subscription ends: with None after a stop, or with an
            "Error: ..." string if the connection closed. There is no automatic reconnect:
            subscribe again, then re-read the data, because changes made in between are not
            replayed.
        """
        if not callback:
            raise ValueError("Callback function is not provided")

        if key and custom_key:
            raise ValueError("Provide either key or custom_key, not both.")

        stop_subscription = asyncio.Event()

        query_dict = {
            "subscribe": True,
            "store": cls.store,
            "keyspace": cls.keyspace,
            "key": convert_custom_key(custom_key) if custom_key else key,
            "persistent": cls.persistent,
            "username": cls.username,
            "password": cls.password
        }

        query = orjson.dumps(query_dict)
        task = asyncio.create_task(cls._run_query(query, callback=callback, stop_event=stop_subscription, subscription_port=subscription_port))

        return task, stop_subscription

    @classmethod
    async def _run_query(cls, query: str, callback=None, stop_event: Union[asyncio.Event, None] = None, subscription_port: Union[int, None] = None):
        port = subscription_port if subscription_port else (cls.port + 1 if callback else cls.port)
        return await send_data(cls.host, port, query, callback=callback, stop_event=stop_event, tls=cls.tls_options, pool_config=cls.pool)

    @classmethod
    async def enforce_schema(cls, schema):
        """
        Enforce a specific schema for the store operations.
        Any field that does not match the schema will raise an error.
        Nullable fields are supported.

        Args:
            schema: The schema class to enforce

        Returns:
            bytes: JSON-encoded query for schema enforcement

        Raises:
            ValueError: If no schema is provided
            TypeError: If unsupported field types are encountered
        """
        if not schema:
            raise ValueError("No schema provided for enforcement")

        def parse_type(field_type):

            nullable = False

            origin = get_origin(field_type)
            args = get_args(field_type)

            if origin in (Union, UnionType) and type(None) in args:
                nullable = True
                field_type = next(t for t in args if t is not type(None))
                origin = get_origin(field_type)
                args = get_args(field_type)

            if field_type is str:
                ty = "String"
            elif field_type in (int, float):
                ty = "Number"
            elif field_type is bool:
                ty = "Boolean"

            elif origin is list or field_type is list:
                ty = "Array"
            elif origin is dict or field_type is dict:
                ty = "Object"

            elif field_type is Pointer:
                ty = "Pointer"
            elif field_type is Timestamp:
                ty = "Timestamp"

            else:
                raise TypeError(f"Unsupported field type: {field_type}")

            return [ty, nullable]

        schema_types = {}
        for field, field_type in schema.__annotations__.items():
            schema_types[field] = parse_type(field_type)

        query = orjson.dumps({
            "raw": [
                    "enforce-schema",
                    "store", cls.store,
                    "keyspace", cls.keyspace,
                    "persistent", "y" if cls.persistent else "n",
                    "schema_name", str(schema),
                    "schema_content", normalize_bools(schema_types)
                ],
            "credentials": [cls.username, cls.password]
        })

        return await cls._run_query(query)

    @classmethod
    async def remove_enforced_schema(cls, schema):
        """
        Remove an enforced schema from the store.

        Args:
            schema: The name of the schema to remove. If None, no schema is removed.

        Returns:
            bytes: JSON-encoded query for removing the enforced schema
        """
        if not schema:
            raise ValueError("No schema provided for removal")

        # Server parses positionally: it expects "schema_name" at raw index 7
        # (get_schema_name). Do NOT insert a "distributed" pair here — it would
        # shift schema_name and the server rejects the request as invalid.
        query = orjson.dumps({
            "raw": [
                    "remove-enforced-schema",
                    "store", cls.store,
                    "keyspace", cls.keyspace,
                    "persistent", "y" if cls.persistent else "n",
                    "schema_name", str(schema)
                ],
            "credentials": [cls.username, cls.password]
        })

        return await cls._run_query(query)

    @classmethod
    async def get_value(cls, key: Union[str, None] = None, custom_key: Union[str, None] = None, with_pointers: bool = False, key_included: bool = False, pointers_metadata: bool = False):

        """
        Args:
            key: The key number of the value to retrieve.
            custom_key: The custom key of the value to retrieve.
            with_pointers: A boolean value that determines whether to include pointers (foreign values) in the output.
        Returns:
            The value associated with the key or custom key. Class 'str' if the get operation failed.
        """
        if key and custom_key:
            raise ValueError("Provide either key or custom_key, not both.")

        if custom_key and len(custom_key) > 0:
            key = convert_custom_key(custom_key)

        if not key:
            raise ValueError("No key provided")

        query = convert_to_binary_query(cls, command="get_value", key=key, with_pointers=with_pointers, key_included=key_included, pointers_metadata=pointers_metadata)
        return await cls._run_query(query)

    @classmethod
    async def delete_key(cls, key: Union[str, None] = None, custom_key: Union[str, None] = None, wait_for_index: Union[bool, None] = None):
        """
        Delete a key from the store. If a custom key is provided, it will be converted
        to the appropriate format before deletion.

        Args:
            key (int | str, optional): The key to delete. This can either be an integer or a string.
                                       Default is an empty string, which will be ignored if custom_key is provided.
            custom_key (str, optional): The custom key to delete. This is used if the key provided is a custom key string.
                                       Default is an empty string.
            wait_for_index: Per-request synchronous-index override; None (default) uses the DB-wide default.
                            Applies to persistent keyspaces; in-memory already indexes synchronously.

        Returns:
            bool | str: Returns a boolean indicating success (True) or failure (False),
                        or a string message if the deletion was unsuccessful.
        """
        if key and custom_key:
            raise ValueError("Provide either key or custom_key, not both.")

        if custom_key and len(custom_key) > 0:
            key = convert_custom_key(custom_key)

        if not key:
            raise ValueError("No key provided")

        query = convert_to_binary_query(cls, command="delete_key", key=key, wait_for_index=wait_for_index)
        return await cls._run_query(query)

    @classmethod
    async def delete_bulk(cls, bulk_keys: list = [], bulk_custom_keys: list = [], wait_for_index: Union[bool, None] = None):
        """
        Delete multiple keys in bulk. If custom keys are provided, they are first converted
        to the appropriate format and then appended to the list of keys to be deleted.

        Args:
            bulk_keys (list, optional): A list of keys to delete. Each key can be either an integer or a string.
                                        Default is an empty list.
            bulk_custom_keys (list, optional): A list of custom keys to delete. These keys will be converted to
                                                the appropriate format before being included in the deletion query.
                                                Default is an empty list.

        Returns:
            bool | str: Returns a boolean indicating whether the bulk deletion was successful (True) or not (False).
                        It may also return a string message in case of an error or failure.

        Raises:
            ValueError: If both `bulk_keys` and `bulk_custom_keys` are empty.
        """
        if len(bulk_custom_keys) > 0:
            bulk_custom_keys = convert_custom_keys(bulk_custom_keys)
            bulk_keys = bulk_keys + bulk_custom_keys

        if not bulk_keys:
            raise ValueError("No keys provided for deletion.")

        query = convert_to_binary_query(cls, command="delete_bulk", bulk_keys=bulk_keys, wait_for_index=wait_for_index)
        return await cls._run_query(query)

    @classmethod
    async def get_bulk(
        cls, bulk_keys: list = [], bulk_custom_keys: list = [], limit: list[int] = [], order=None, with_pointers: bool = False, key_included: bool = False, pointers_metadata: bool = False, volumes: list[str] = [], latest_volume: bool = False):
        """
        Retrieve multiple keys in bulk. Custom keys can be converted and added to the bulk retrieval list.
        Additionally, a limit on the number of records to retrieve can be applied, and whether to include pointers
        in the results can be specified.

        Args:
            bulk_keys (list, optional): A list of keys to retrieve. Each key can be either an integer or a string.
                                        Default is an empty list.
            bulk_custom_keys (list, optional): A list of custom keys to retrieve. These keys will be converted
                                                before being included in the bulk retrieval. Default is an empty list.
            limit (list, optional): A list defining the limit on the number of records to return. If empty,
                                     no limit is applied.
            with_pointers (bool, optional): If True, the query will include pointer information with the results.
                                            Default is False.
            key_included (bool, optional): If True, the query will include the keys in the results.
                                           Default is False.
            pointers_metadata (bool, optional): If True, the query will include metadata about pointers in the results.
                                                Default is False.
            volumes (list[str], optional): A list of volumes to retrieve. Default is an empty list.
            latest_volume (bool, optional): If True, the query will retrieve the latest volume. Default is False.

        Returns:
            dict | str: Returns a dictionary of keys and their associated values if successful, or a string
                        message if the retrieval fails or there is an error.

        Raises:
            ValueError: If both `bulk_keys` and `bulk_custom_keys` are empty and neither `volumes` nor `latest_volume` is specified.
        """

        if len(bulk_custom_keys) > 0:
            bulk_custom_keys = convert_custom_keys(bulk_custom_keys)
            bulk_keys = bulk_keys + bulk_custom_keys

        selected_options = sum([
            bool(bulk_keys),
            bool(volumes) or latest_volume or bool(limit and limit != [0, 0]),
        ])

        if selected_options != 1:
            raise ValueError("Please provide keys or volumes/latest volume or limit.")

        query = convert_to_binary_query(cls, command="get_bulk", limit_output=handle_limit(limit), order=order, bulk_keys=bulk_keys, with_pointers=with_pointers, key_included=key_included, pointers_metadata=pointers_metadata, volumes=volumes, latest_volume=latest_volume)
        return await cls._run_query(query)

    @classmethod
    async def update_bulk(cls, bulk_keys_values: dict = {}, bulk_custom_keys_values: dict = {}, vectors: Union[dict, None] = None, custom_vectors: Union[dict, None] = None, wait_for_index: Union[bool, None] = None):
        """
        Update multiple keys in bulk with the provided new values. If custom keys are provided,
        they will be converted before being applied to the bulk update.

        Args:
            bulk_keys_values (dict, optional): A dictionary where the keys are the keys to be updated,
                                                and the values are the new values to assign. Default is an empty dictionary.
            bulk_custom_keys_values (dict, optional): A dictionary of custom keys and their new values to be updated.
                                                      These custom keys will be converted before being included in the update.
                                                      Default is an empty dictionary.
            vectors (dict, optional): Numeric keys mapped to precomputed vectors.
            custom_vectors (dict, optional): Custom keys mapped to precomputed vectors;
                                             keys are converted before transmission.
            wait_for_index (bool, optional): Override for waiting until indexes are updated.

        Returns:
            bool | str: Returns a boolean indicating success (True) or failure (False), or a string error message
                        if the update operation fails.

        Raises:
            ValueError: If neither `bulk_keys_values` nor `bulk_custom_keys_values` is provided.
        """

        if not bulk_keys_values and not bulk_custom_keys_values:
            raise ValueError("No key-value pairs provided for update.")

        if len(bulk_custom_keys_values) > 0:
            bulk_custom_keys_values = convert_custom_keys_values(bulk_custom_keys_values)
            bulk_keys_values = {**bulk_keys_values, **bulk_custom_keys_values}

        semantic_vectors = {**(vectors or {}), **convert_custom_keys_values(custom_vectors or {})}
        query = convert_to_binary_query(cls, command="update_bulk", bulk_keys_values=bulk_keys_values, semantic_vectors=semantic_vectors, wait_for_index=wait_for_index)
        return await cls._run_query(query)

    @classmethod
    async def lookup_keys_where(cls, limit: Union[int, list] = 0, order=None, schema: Union[str, None] = None, **filters):
        """
        Perform a lookup for keys matching the given filters with an optional limit on the number of records returned.

        Args:
            limit (int, optional): The maximum number of results to return. If 0, no limit is applied. Default is 0.
            filters (dict): The filtering criteria for the lookup. These are field-value pairs that the keys should match.

        Returns:
            dict | str: A dictionary of matching keys and their associated values, or a string error message if the query fails.

        Raises:
            ValueError: If no filters are provided.
        """

        query = convert_to_binary_query(cls, command="lookup_keys", limit_output=handle_limit(limit), order=order, search_criteria=filters, schema=str(schema) if schema else None)
        return await cls._run_query(query)

    @classmethod
    async def lookup_values_where(cls, limit: Union[int, list] = 0, order=None, with_pointers: bool = False, key_included: bool = False, pointers_metadata: bool = False, schema: Union[str, None] = None, **filters):
        """
        Perform a lookup for values matching the given filters, with options to apply a limit and include pointer information.

        Args:
            limit (int, optional): The maximum number of results to return. If 0, no limit is applied. Default is 0.
            with_pointers (bool, optional): If True, the query will include pointers in the result. Default is False.
            key_included (bool, optional): If True, the query will include the keys in the result. Default is False.
            pointers_metadata (bool, optional): If True, the query will include metadata about the pointers. Default is False.
            filters (dict): The filtering criteria for the lookup. These are field-value pairs that the values should match.

        Returns:
            dict | str: A dictionary of matching values and their associated keys, or a string error message if the query fails.

        Raises:
            ValueError: If no filters are provided.
        """

        query = convert_to_binary_query(cls, command="lookup_values", limit_output=handle_limit(limit), order=order, search_criteria=filters, with_pointers=with_pointers, key_included=key_included, pointers_metadata=pointers_metadata, schema=str(schema) if schema else None)
        return await cls._run_query(query)

    @classmethod
    async def _semantic_search(cls, query: str, vector: Union[list[float], None], limit: Union[int, list], min_score: Union[float, None], filters: Union[dict, None], with_pointers: bool, key_included: bool, pointers_metadata: bool, mode: SearchMode):
        """Shared core for `semantic_search_get_keys` / `semantic_search_get_values`.

        The server command is the same either way (`semantic_search`); the two
        public methods differ only in which value-inclusion flags they pass, so
        the wire call lives here once.
        """
        if not isinstance(mode, SearchMode):
            raise TypeError("mode must be a SearchMode value.")
        if filters is not None and not filters:
            raise ValueError("Search filters cannot be empty.")
        if (mode != SearchMode.SEMANTIC or vector is None) and (not query or not query.strip()):
            raise ValueError("No query text provided for semantic search.")
        if vector is not None and (not vector or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector)):
            raise ValueError("Semantic vector must contain only finite numbers.")

        query_binary = convert_to_binary_query(
            cls,
            command=f"{mode.value}_search",
            semantic_query=query,
            semantic_vector=vector,
            limit_output=handle_limit(limit),
            min_score=min_score,
            semantic_filter=filters,
            with_pointers=with_pointers,
            key_included=key_included,
            pointers_metadata=pointers_metadata,
        )
        return await cls._run_query(query_binary)

    @classmethod
    async def search_keys(cls, *, query: str, mode: SearchMode = SearchMode.SEMANTIC, filters: Union[dict, None] = None, vector: Union[list[float], None] = None, limit: Union[int, list] = 0, min_score: Union[float, None] = None):
        """Return relevance-ranked keys using semantic, BM25, or hybrid search.

        min_score filters the final mode score before pagination: cosine for
        semantic, BM25 for keyword, normalized RRF in [0, 1] for hybrid.
        Hybrid thresholds apply after fusion, including keyword-only fallback.
        Requires engine support for final-score filtering.
        """
        return await cls._semantic_search(query, vector, limit, min_score, filters, False, False, False, mode)

    @classmethod
    async def search_values(cls, *, query: str, mode: SearchMode = SearchMode.SEMANTIC, filters: Union[dict, None] = None, vector: Union[list[float], None] = None, limit: Union[int, list] = 0, min_score: Union[float, None] = None, with_pointers: bool = False, pointers_metadata: bool = False):
        """Return relevance-ranked values using semantic, BM25, or hybrid search.

        min_score uses the same final-score semantics as search_keys.
        """
        return await cls._semantic_search(query, vector, limit, min_score, filters, with_pointers, True, pointers_metadata, mode)

    @classmethod
    @deprecated("Use search_keys(query=...) instead.", category=None)
    async def semantic_search_get_keys(cls, query: str, vector: Union[list[float], None] = None, limit: Union[int, list] = 0, min_score: Union[float, None] = None):
        """
        Deprecated: use ``search_keys(query=...)``. The original signature and
        semantic-only behavior are preserved for compatibility.

        Semantic (vector similarity) search returning ranked keys only.

        Ranks stored items by how close their embeddings are to the embedding of
        `query` and returns just the matched key and score for each hit — the
        lightweight variant when you only need identity + ranking (e.g. to then
        `get_bulk` a page, or to test membership). Use `semantic_search_get_values`
        when you want the values inline.

        Semantic search must be enabled DB-wide first (see `Engine.enable_semantic_search`).
        The keyspace is embedded in the background as items are written, so results
        reflect whatever has been embedded so far.

        Args:
            query (str): The natural-language query text to embed and search for.
            vector (list[float], optional): A precomputed query vector. When supplied,
                                           server-side text embedding is bypassed and
                                           query may be empty.
            limit (int | list, optional): The maximum number of ranked results to return.
                                          An int is treated as the top-k; a two-item list
                                          [start, stop] paginates the ranked hits. Default 0,
                                          which lets the server apply its default top-k (10).
            min_score (float, optional): Drop hits whose cosine similarity (in [-1, 1]) is
                                         below this value. Default None (no score filter).

        Returns:
            list | str: A list of ranked hits, each `{'__key__': ..., '__score__': ...}`.
                        Returns a string error message if the query fails.

        Raises:
            ValueError: If neither query text nor a valid vector is provided.
        """
        return await cls.search_keys(query=query, vector=vector, limit=limit, min_score=min_score)

    @classmethod
    @deprecated("Use search_values(query=...) instead.", category=None)
    async def semantic_search_get_values(cls, query: str, vector: Union[list[float], None] = None, limit: Union[int, list] = 0, min_score: Union[float, None] = None, with_pointers: bool = False, pointers_metadata: bool = False):
        """
        Deprecated: use ``search_values(query=...)``. The original signature
        and semantic-only behavior are preserved for compatibility.

        Semantic (vector similarity) search returning ranked hits with their values.

        Ranks stored items by how close their embeddings are to the embedding of
        `query` and returns the value inline with each hit — the key is always
        included so every value is tagged with its key. Use
        `semantic_search_get_keys` when you only need keys + scores.

        Semantic search must be enabled DB-wide first (see `Engine.enable_semantic_search`).
        The keyspace is embedded in the background as items are written, so results
        reflect whatever has been embedded so far.

        Args:
            query (str): The natural-language query text to embed and search for.
            vector (list[float], optional): A precomputed query vector. When supplied,
                                           server-side text embedding is bypassed and
                                           query may be empty.
            limit (int | list, optional): The maximum number of ranked results to return.
                                          An int is treated as the top-k; a two-item list
                                          [start, stop] paginates the ranked hits. Default 0,
                                          which lets the server apply its default top-k (10).
            min_score (float, optional): Drop hits whose cosine similarity (in [-1, 1]) is
                                         below this value. Default None (no score filter).
            with_pointers (bool, optional): If True, include pointers (foreign values) in each
                                            returned value. Default False.
            pointers_metadata (bool, optional): If True, include pointer metadata in each
                                                returned value. Default False.

        Returns:
            list | str: A list of ranked hits, each
                        `{'__key__': ..., '__score__': ..., '__value__': ...}` — the same
                        dunder envelope `lookup_values_where(key_included=True)` returns,
                        plus the score. Returns a string error message if the query fails.

        Raises:
            ValueError: If neither query text nor a valid vector is provided.
        """
        return await cls.search_values(query=query, vector=vector, limit=limit, min_score=min_score, with_pointers=with_pointers, pointers_metadata=pointers_metadata)

    @classmethod
    @deprecated("Use search_keys(query=..., filters=...) instead.", category=None)
    async def semantic_search_get_keys_where(cls, query: str, filters: dict, vector: Union[list[float], None] = None, limit: Union[int, list] = 0, min_score: Union[float, None] = None):
        """
        Deprecated: use ``search_keys(query=..., filters=...)``. The original
        signature and semantic-only behavior are preserved for compatibility.

        Hybrid semantic search returning ranked keys only, restricted by a metadata filter.

        Same ranking as `semantic_search_get_keys`, but only items matching `filters`
        are considered — a hard AND constraint through the same criteria stack as
        `lookup_keys_where` (indexed fields, Timestamp, Pointer). Scores stay pure
        cosine; the filter never boosts, it only restricts. A filter matching
        nothing returns `[]`.

        A separate method (not a parameter on `semantic_search_get_keys`) so
        existing integrations keep their exact signature.

        Args:
            query (str): The natural-language query text to embed and search for.
            filters (dict): Metadata criteria, same shape as `lookup_keys_where`.
            vector (list[float], optional): A precomputed query vector. When supplied,
                                           server-side text embedding is bypassed and
                                           query may be empty.
            limit (int | list, optional): The maximum number of ranked results to return.
                                          An int is treated as the top-k; a two-item list
                                          [start, stop] paginates the ranked hits. Default 0,
                                          which lets the server apply its default top-k (10).
            min_score (float, optional): Drop hits whose cosine similarity (in [-1, 1]) is
                                         below this value. Default None (no score filter).

        Returns:
            list | str: A list of ranked hits, each `{'__key__': ..., '__score__': ...}`.
                        Returns a string error message if the query fails.

        Raises:
            ValueError: If neither query text nor a valid vector is provided, or filters are empty.
        """
        if not filters:
            raise ValueError("No filters provided for hybrid semantic search.")
        return await cls.search_keys(query=query, filters=filters, vector=vector, limit=limit, min_score=min_score)

    @classmethod
    @deprecated("Use search_values(query=..., filters=...) instead.", category=None)
    async def semantic_search_get_values_where(cls, query: str, filters: dict, vector: Union[list[float], None] = None, limit: Union[int, list] = 0, min_score: Union[float, None] = None, with_pointers: bool = False, pointers_metadata: bool = False):
        """
        Deprecated: use ``search_values(query=..., filters=...)``. The original
        signature and semantic-only behavior are preserved for compatibility.

        Hybrid semantic search returning ranked hits with their values, restricted by a metadata filter.

        Same ranking as `semantic_search_get_values`, but only items matching `filters`
        are considered — a hard AND constraint through the same criteria stack as
        `lookup_keys_where` (indexed fields, Timestamp, Pointer). Scores stay pure
        cosine; the filter never boosts, it only restricts. A filter matching
        nothing returns `[]`.

        A separate method (not a parameter on `semantic_search_get_values`) so
        existing integrations keep their exact signature.

        Args:
            query (str): The natural-language query text to embed and search for.
            filters (dict): Metadata criteria, same shape as `lookup_keys_where`.
            vector (list[float], optional): A precomputed query vector. When supplied,
                                           server-side text embedding is bypassed and
                                           query may be empty.
            limit (int | list, optional): The maximum number of ranked results to return.
                                          An int is treated as the top-k; a two-item list
                                          [start, stop] paginates the ranked hits. Default 0,
                                          which lets the server apply its default top-k (10).
            min_score (float, optional): Drop hits whose cosine similarity (in [-1, 1]) is
                                         below this value. Default None (no score filter).
            with_pointers (bool, optional): If True, include pointers (foreign values) in each
                                            returned value. Default False.
            pointers_metadata (bool, optional): If True, include pointer metadata in each
                                                returned value. Default False.

        Returns:
            list | str: A list of ranked hits, each
                        `{'__key__': ..., '__score__': ..., '__value__': ...}` — the same
                        dunder envelope `lookup_values_where(key_included=True)` returns,
                        plus the score. Returns a string error message if the query fails.

        Raises:
            ValueError: If neither query text nor a valid vector is provided, or filters are empty.
        """
        if not filters:
            raise ValueError("No filters provided for hybrid semantic search.")
        return await cls.search_values(query=query, filters=filters, vector=vector, limit=limit, min_score=min_score, with_pointers=with_pointers, pointers_metadata=pointers_metadata)

    @classmethod
    async def list_all_depending_keys(cls, key: Union[str, None] = None, custom_key: Union[str, None] = None):
        """
        List all keys that depend on a specified key or custom key.

        This class method generates a query to retrieve all keys that are dependent
        on a given `key` or a `custom_key` if provided. It converts the key into
        the appropriate format and executes the query.

        Parameters:
            key (str | int, optional): The primary key whose dependencies are to be listed.
                Defaults to an empty string.
            custom_key (str, optional): A custom key that can be converted into the
                appropriate format. If provided, it overrides the `key` parameter.

        Returns:
            Any: The result of executing the query, typically representing the
                dependent keys.

        Raises:
            ValueError: If both `key` and `custom_key` are empty, as one of them
                is required to form a valid query.
        """
        if key and custom_key:
            raise ValueError("Provide either key or custom_key, not both.")

        if custom_key and len(custom_key) > 0:
            key = convert_custom_key(custom_key)

        if not key:
            raise ValueError("No key provided")

        query = convert_to_binary_query(cls, command="list_all_depending_keys", key=key)
        return await cls._run_query(query)

    @classmethod
    async def get_len(cls):
        query = convert_to_binary_query(cls, command="get_len")
        return await cls._run_query(query)

    @classmethod
    def connect_engine(cls, engine: Engine) -> None:
        """
        Establishes a connection to the specified engine, setting the necessary connection details.

        Args:
            cls (type): The class that will hold the connection information.
            engine (Engine): An instance of the Engine class containing connection details.

        This function updates the class with connection attributes such as username,
        password, host, port, and store name.
        """
        cls.username = engine.username
        cls.password = engine.password
        cls.host = engine.host
        cls.port = engine.port
        cls.store = engine.store
        cls.tls = engine.tls
        # The whole TLS configuration travels, not just the on/off flag: a
        # keyspace must trust exactly what its engine was told to trust.
        cls.tls_options = getattr(engine, "tls_options", None)
        # Only the *config* is copied. The pool itself lives in a module-level
        # registry keyed by endpoint and TLS trust configuration, so every
        # keyspace class using the same settings shares a single pool.
        cls.pool = getattr(engine, "pool", None)

    @classmethod
    async def remove_keyspace(cls):

        query = orjson.dumps({
            "raw": [
                    "remove-keyspace",
                    "store", cls.store,
                    "keyspace", cls.keyspace,
                    "persistent", "y" if cls.persistent else "n",
                ],
            "credentials": [cls.username, cls.password]
        })

        return await cls._run_query(query)

    @classmethod
    async def list_all_schemas_in_keyspace(cls):
        query = convert_to_binary_query(cls, command="list_all_schemas_in_keyspace")
        return await cls._run_query(query)

    @classmethod
    def show_properties(cls):
        """
        Displays the properties of the store associated with the provided class settings.

        Args:
            cls (type): The class containing the configuration details for the store.

        This function sets the class to perform a "show_properties" command and sends
        a query to retrieve the store's properties.
        """
        return cls.__dict__
