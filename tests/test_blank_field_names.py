import unittest
from unittest.mock import AsyncMock, patch

import orjson

from montycat.core.store import Keyspace
from montycat.store_functions.store_generic_functions import (
    BLANK_FIELD_NAME_ERROR,
    _has_blank_field_name,
    convert_to_binary_query,
)


class Query:
    username = password = keyspace = store = ""
    persistent = distributed = False


class BlankFieldNameHelperTests(unittest.TestCase):
    def test_refuses_empty_and_whitespace_names_at_any_depth(self):
        refused = (
            {"": 1},
            {" ": 1},
            {"\t\n\r ": 1},
            {"a": {" ": 1}},
            {"a": [{"": 2}]},
            {"a": [1, [{"b": {"": 3}}]]},
            [{"ok": 1}, {"": 2}],
        )
        for value in refused:
            with self.subTest(value=value):
                self.assertTrue(_has_blank_field_name(value))

    def test_allows_blank_values_and_names_with_content(self):
        allowed = (
            {"a": "", "b": " "},
            {" lead": 1, "a b": 2, "trail ": 3},
            {"a": [{"b": ""}, "", " "]},
            {},
            [],
            "",
            None,
            42,
        )
        for value in allowed:
            with self.subTest(value=value):
                self.assertFalse(_has_blank_field_name(value))


class ConvertToBinaryQueryBlankFieldNameTests(unittest.TestCase):
    def test_rejects_blank_names_in_write_values(self):
        cases = (
            {"command": "insert_value", "value": {"": "v", "key838": "v"}},
            {"command": "update_value", "key": "1", "value": {"a": {" ": 1}}},
            {"command": "insert_bulk", "bulk_values": [{"a": 1}, {"a": [{"": 2}]}]},
            {"command": "update_bulk", "bulk_keys_values": {"1": {"\t": 1}}},
        )
        for kwargs in cases:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(
                ValueError, BLANK_FIELD_NAME_ERROR
            ):
                convert_to_binary_query(Query, **kwargs)

    def test_lookups_on_blank_names_are_not_checked(self):
        query = orjson.loads(
            convert_to_binary_query(
                Query, command="lookup_values", search_criteria={"": "v"}
            )
        )
        self.assertEqual(orjson.loads(query["search_criteria"]), {"": "v"})

    def test_blank_string_values_are_sent(self):
        query = orjson.loads(
            convert_to_binary_query(
                Query, command="insert_value", value={"a": "", " lead": " "}
            )
        )
        self.assertEqual(orjson.loads(query["value"]), {"a": "", " lead": " "})


class WriteMethodBlankFieldNameTests(unittest.IsolatedAsyncioTestCase):
    async def test_write_methods_raise_before_any_network_call(self):
        for keyspace in (Keyspace.InMemory, Keyspace.Persistent):
            calls = (
                lambda: keyspace.insert_value({"": 1}),
                lambda: keyspace.insert_custom_key_value("ck", {"a": {" ": 1}}),
                lambda: keyspace.update_value(key="1", **{"": 1}),
                lambda: keyspace.update_value(custom_key="ck", a=[{"": 2}]),
                lambda: keyspace.insert_bulk([{"a": 1}, {"": 2}]),
                lambda: keyspace.update_bulk(bulk_keys_values={"1": {"": 1}}),
                lambda: keyspace.update_bulk(
                    bulk_custom_keys_values={"ck": {"a": {"\n": 1}}}
                ),
            )
            with patch.object(keyspace, "_run_query", new=AsyncMock()) as run:
                for call in calls:
                    with self.subTest(keyspace=keyspace.__name__), self.assertRaisesRegex(
                        ValueError, BLANK_FIELD_NAME_ERROR
                    ):
                        await call()
                run.assert_not_awaited()

    async def test_reads_with_blank_names_still_reach_the_server(self):
        class Events(Keyspace.Persistent):
            username = password = keyspace = store = ""

        with patch.object(Events, "_run_query", new=AsyncMock(return_value="ok")) as run:
            await Events.lookup_values_where(**{"": "v"})
            run.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
