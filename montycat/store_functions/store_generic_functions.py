from ..core.tools import Timestamp, Pointer, Limit
import orjson
import xxhash
from typing import Type, Dict, List, Union, Any
from copy import deepcopy

def convert_custom_key(key: Union[int, str]) -> int:
    """
    Converts a custom key (either an integer or string) into a hash value using xxHash.

    Args:
        key (int | str): The custom key to be hashed.

    Returns:
        int: The xxHash digest of the provided key as an integer.

    This function ensures that any input key, whether integer or string, is consistently
    hashed into a unique integer for use as a custom key in further queries.
    """
    return str(xxhash.xxh32(str(key).encode("utf-8")).intdigest())

def convert_custom_keys(keys: list) -> list:
    """
    Converts a list of custom keys into their hashed equivalents.

    Args:
        keys (list): A list of custom keys to be hashed.

    Returns:
        list: A list of hashed keys as integers.

    This function maps over the provided list of keys and applies `convert_custom_key`
    to each one to ensure they are converted to hashed integers.
    """
    return [convert_custom_key(key) for key in keys]

def handle_pointers_for_update(value: dict) -> dict:
    for k, v in value.items():
        if isinstance(v, Pointer):
            value[k] = v.serialize()
    return value

def convert_custom_keys_values(keys_values: dict) -> dict:
    """
    Converts a dictionary of custom keys and their corresponding values into a new
    dictionary with hashed keys.

    Args:
        keys_values (dict): A dictionary where the keys are custom keys (either
                             integers or strings) and the values are associated values.

    Returns:
        dict: A dictionary where the custom keys have been hashed into integers.

    This function maps over the dictionary and applies `convert_custom_key` to each
    key while leaving the corresponding value unchanged.
    """
    return {convert_custom_key(key): value for key, value in keys_values.items()}

def modify_pointers(value: dict) -> dict:
    """
    Modifies the pointers in the given value dictionary to ensure they are in the correct format.

    Args:
        value (dict): The dictionary containing pointers to be modified.

    Returns:
        dict: The modified dictionary with pointers in the correct format.

    Raises:
        ValueError: If there is an error processing the pointers.
    """
    try:

        for k, v in value.items():
            if isinstance(v, Pointer):
                value[k] = [v.keyspace, v.key]

        if "pointers" in value and isinstance(value["pointers"], dict):
            for k, v in value["pointers"].items():
                keyspace, raw_key = v
                if isinstance(raw_key, int) or (isinstance(raw_key, str) and raw_key.isdigit()):
                    processed_key = str(raw_key)
                else:
                    processed_key = convert_custom_key(raw_key)
                value["pointers"][k] = [keyspace, processed_key]

    except Exception as e:
        raise ValueError(f"Error processing pointers: {e}")

    return value

# Characters the engine treats as blank in a field name.
_BLANK_FIELD_NAME_CHARS = " \t\n\r"
BLANK_FIELD_NAME_ERROR = "Field names must not be empty or whitespace-only"

_CONTAINERS = (dict, list, tuple)

def _has_blank_field_name(value: Any) -> bool:
    """
    Returns True if `value` contains a dict whose field name is empty or made
    only of spaces, tabs, \\n or \\r, at any depth (including dicts inside lists).

    Only field names are checked: empty or blank string VALUES are allowed.
    Used on write paths only, so existing data with such names stays readable.
    """
    # Runs on every write, so the common case stays cheap: a name is only
    # stripped when it starts with whitespace, and only dicts and lists are
    # recursed into (plain values cost no extra call).
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str) and (
                not k or (k[0] in _BLANK_FIELD_NAME_CHARS and not k.strip(_BLANK_FIELD_NAME_CHARS))
            ):
                return True
            if isinstance(v, _CONTAINERS) and _has_blank_field_name(v):
                return True
    elif isinstance(value, (list, tuple)):
        for v in value:
            if isinstance(v, _CONTAINERS) and _has_blank_field_name(v):
                return True
    return False

def normalize_bools(s):
    """
    Normalize Python booleans and None in the given input by converting them to their JSON representation.

    Args:
        s: The input data containing boolean values.

    Returns:
        str: The JSON-encoded string with normalized boolean values.
    """
    return orjson.dumps(s).decode()

def convert_to_binary_query(
    cls: Type,
    command: str = "",
    key: Union[str, None] = None,
    search_criteria: Dict[str, Any] = None,
    value: Dict[str, Any] = None,
    expire_sec: int = 0,
    bulk_values: List[Dict[str, Any]] = None,
    bulk_keys: List[str] = None,
    bulk_keys_values: Dict[str, Any] = None,
    with_pointers: bool = False,
    volumes: List[int] = [],
    latest_volume: bool = False,
    key_included: bool = False,
    pointers_metadata: bool = False,
    limit_output: dict = {},
    order=None,
    schema: Union[str, None] = None,
    semantic_query: Union[str, None] = None,
    min_score: Union[float, None] = None,
    semantic_filter: Union[dict, None] = None,
    semantic_vector: Union[List[float], None] = None,
    semantic_vectors: Dict[str, List[float]] = None,
    semantic_vector_list: List[List[float]] = None,
    wait_for_index: Union[bool, None] = None,
) -> bytes:
    """
    Converts parameters into a binary query format suitable for transmission.

    Args:
        cls: Query class containing connection details and command settings
        key: Single key for the query
        search_criteria: Search filters dictionary
        value: Key-associated value dictionary
        expire_sec: Value expiration time in seconds
        bulk_values: List of values for bulk operations
        bulk_keys: List of keys for bulk operations
        bulk_keys_values: Dictionary of keys and values for bulk operations
        with_pointers: Flag to include pointers
        semantic_vector: Optional precomputed vector for a single write or query
        semantic_vectors: Existing keys mapped to precomputed vectors for bulk updates
        semantic_vector_list: Precomputed vectors paired with bulk values by position

    Returns:
        bytes: Binary-encoded query in appropriate format

    Raises:
        ValueError: If bulk values contain multiple schemas
        ValueError: If a write value (value, bulk_values, bulk_keys_values)
            has an empty or whitespace-only field name at any depth
    """

    # Write values only (insert/update, single and bulk); lookups are not checked.
    if (
        _has_blank_field_name(value)
        or _has_blank_field_name(bulk_values)
        or _has_blank_field_name(list((bulk_keys_values or {}).values()))
    ):
        raise ValueError(BLANK_FIELD_NAME_ERROR)

    search_criteria = search_criteria or {}
    value = value or {}
    bulk_values = bulk_values or []
    bulk_keys = bulk_keys or []
    bulk_keys_values = bulk_keys_values or {}

    if value:
        value = modify_pointers(value)

    if bulk_values:
        schemas = []
        for item in bulk_values:
            if 'schema' in item:
                schemas.extend([item['schema']])
            else:
                schemas.extend([None])

        unique_schemas = set(schemas)
        if len(unique_schemas) > 1:
            raise ValueError("Bulk values should fit only one schema")

        schema = schemas[0] if schemas else None
        bulk_values = [
            modify_pointers({k: v for k, v in item.items() if k != 'schema'})
            for item in bulk_values
        ]

    if bulk_keys_values:
        update_schemas = []
        normalized_bulk_keys_values = {}
        for key, item in bulk_keys_values.items():
            item_copy = deepcopy(item)
            update_schemas.append(item_copy.pop('schema', None))
            normalized_bulk_keys_values[str(key)] = modify_pointers(item_copy)

        unique_update_schemas = set(update_schemas)
        if len(unique_update_schemas) > 1:
            raise ValueError("Bulk values should fit only one schema")
        if update_schemas and update_schemas[0] is not None:
            if schema is not None and schema != update_schemas[0]:
                raise ValueError("Bulk values should fit only one schema")
            schema = update_schemas[0]

        bulk_keys_values = normalized_bulk_keys_values

    if bulk_keys:
        bulk_keys = [str(k) for k in bulk_keys]

    if 'schema' in value:
        schema = value.pop('schema')

    search_criteria = handle_timestamps_and_pointers(search_criteria)
    value = handle_timestamps_and_pointers(value)

    query_dict = {
        "schema": schema,
        "username": cls.username,
        "password": cls.password,
        "keyspace": cls.keyspace,
        "store": cls.store,
        "persistent": cls.persistent,
        "distributed": cls.distributed,
        "limit_output": limit_output,
        "order": order.value if hasattr(order, "value") else order,
        "key": key if key == None else str(key),
        "value": normalize_bools(value),
        "command": command,
        "expire": expire_sec,
        "bulk_values": [normalize_bools(v) for v in bulk_values],
        "bulk_keys": bulk_keys,
        "bulk_keys_values": {k: normalize_bools(v) for k, v in bulk_keys_values.items()},
        # `semantic_search` sends the raw query text (the engine trims it as a
        # plain string); every other command sends a JSON-encoded filter map.
        "search_criteria": semantic_query if semantic_query is not None else normalize_bools(search_criteria),
        "with_pointers": with_pointers,
        "volumes": volumes,
        "latest_volume": latest_volume,
        "key_included": key_included,
        "pointers_metadata": pointers_metadata,
    }

    # Search commands apply min_score to the final mode score before pagination.
    # Omit unset thresholds; the engine defaults the field to None.
    if min_score is not None:
        query_dict["min_score"] = min_score

    # Hybrid metadata pre-filter for `semantic_search` (hard AND constraint,
    # same criteria shape as lookup_keys_where — Timestamp/Pointer supported).
    # Omit when None so the wire is unchanged for existing commands.
    if semantic_filter is not None:
        query_dict["semantic_filter"] = normalize_bools(
            handle_timestamps_and_pointers(semantic_filter)
        )

    if semantic_vector is not None:
        query_dict["semantic_vector"] = semantic_vector
    if semantic_vectors:
        query_dict["semantic_vectors"] = semantic_vectors
    if semantic_vector_list:
        query_dict["semantic_vector_list"] = semantic_vector_list

    # Per-request wait_for_index override for persistent writes; omit when None
    # so the server falls back to its DB-wide default (existing wire unchanged).
    if wait_for_index is not None:
        query_dict["wait_for_index"] = wait_for_index

    return orjson.dumps(query_dict)

def handle_timestamps_and_pointers(search_criteria: dict) -> dict:
    """
    Processes the search criteria to serialize Timestamp and Pointer objects.
    Args:
        search_criteria (dict): The search criteria containing potential Timestamp and Pointer objects.
    Returns:
        dict: The processed search criteria with serialized Timestamp and Pointer objects.
    """
    pointers = {}
    result = {}

    for key, value in search_criteria.items():
        if isinstance(value, Timestamp):
            result[key] = value.serialize()
        elif isinstance(value, Pointer):
            pointers[key] = value.serialize()
        else:
            result[key] = value

    if pointers:
        result['pointers'] = pointers

    return result

def handle_limit(limit: Union[list, int]) -> dict:
    """
    Processes and returns pagination limits for queries based on the provided input.

    Args:
        limit (list | int): The pagination limit, either a list with two values (start, stop)
                             or an integer representing the stop limit.

    Returns:
        dict: A dictionary containing the pagination limits (`start` and `stop`).

    Raises:
        ValueError: If the provided limit is neither a valid list nor a valid integer.

    This function ensures the pagination limits are properly structured and returns
    them in a dictionary format suitable for query processing.
    """
    limit_instance = Limit()
    if isinstance(limit, list):
        if len(limit) == 2:
            limit_instance.start, limit_instance.stop = limit

            if limit_instance.start < 0 or limit_instance.stop < 0 \
            or not isinstance(limit_instance.start, int) \
            or not isinstance(limit_instance.stop, int) \
            or limit_instance.start > limit_instance.stop:
                raise ValueError("Limit should be a list with two positive integers (start, stop) where start less than stop.")

        elif len(limit) == 0:
            limit_instance.start, limit_instance.stop = 0, 0
        else:
            raise ValueError("Limit should be a list with exactly two values (start, stop).")
    elif isinstance(limit, int):
        if limit >= 0:
            limit_instance.start, limit_instance.stop = 0, limit
        else:
            raise ValueError("Limit should be an integer greater than 0.")
    else:
        raise ValueError("Limit should be either a list (with two values) or a positive integer.")
    return limit_instance.serialize()
