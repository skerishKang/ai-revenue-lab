import copy
import json
import tomllib
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from padiem_auth_client_delta import fingerprints, verify_delta


def dump(obj):
    return json.dumps(obj, sort_keys=True)


def registered_clients():
    config = Path(__file__).resolve().parents[2] / "apps/padiem-auth/wrangler.toml"
    return json.loads(tomllib.loads(config.read_text(encoding="utf-8"))["vars"]["PADIEM_AUTH_CLIENTS"])


def edited_copies(value):
    """Every copy of a JSON value with one character, flag, key or item changed."""
    if isinstance(value, dict):
        for key, item in value.items():
            for changed in edited_copies(item):
                yield {**value, key: changed}
            yield {k: v for k, v in value.items() if k != key}
        yield {**value, "extra": True}
    elif isinstance(value, list):
        for index, item in enumerate(value):
            for changed in edited_copies(item):
                yield [*value[:index], changed, *value[index + 1:]]
            yield [*value[:index], *value[index + 1:]]
        yield [*value, "extra"]
    elif isinstance(value, bool):
        yield not value
    else:
        for index, char in enumerate(value):
            yield value[:index] + ("x" if char != "x" else "z") + value[index + 1:]
        yield value + "x"


class ClientDelta(unittest.TestCase):
    def test_reviewed_edit_passes_and_everything_else_refuses(self):
        live = {"alpha": {"redirect": ["old"], "public": "original"},
                "beta": {"public": "other"},
                "b62-staging": {"id": "b62-staging", "public": "migrated"}}
        reviewed_edit = {"alpha": {"redirect": ["old"], "public": "edited"},
                         "beta": {"public": "other"},
                         "b62-staging": {"id": "b62-staging", "public": "migrated"}}
        self.assertTrue(verify_delta(fingerprints(dump(live)), dump(reviewed_edit), dump(reviewed_edit)))
        for bad in (
            # an added client the reviewed text does not carry, or a removal
            {**reviewed_edit, "extra": {}},
            {"alpha": reviewed_edit["alpha"], "beta": reviewed_edit["beta"]},
            # a changed client that does not match the reviewed target
            {**reviewed_edit, "alpha": {"redirect": ["other"], "public": "edited"}},
            # the reviewed staging client is never touched
            {**reviewed_edit, "b62-staging": {"id": "b62-staging", "public": "changed"}},
        ):
            with self.subTest(case=list(bad)), self.assertRaises(ValueError):
                verify_delta(fingerprints(dump(live)), dump(bad), dump(reviewed_edit))
        # an unchanged candidate always passes
        self.assertTrue(verify_delta(fingerprints(dump(live)), dump(live), dump(reviewed_edit)))
        with self.assertRaises(ValueError):
            verify_delta({}, dump(live), dump(reviewed_edit))

    def test_a_reviewed_new_client_is_added_and_the_served_ones_stay(self):
        reviewed = registered_clients()
        live = {name: entry for name, entry in reviewed.items() if name != "global-classroom"}
        self.assertEqual(set(live), {"lovetree-4-0", "b62", "b62-staging", "b61"})
        served = fingerprints(dump(live))
        self.assertTrue(verify_delta(served, dump(reviewed), dump(reviewed)))
        # The addition never excuses another change in the same update.
        for name in live:
            removed = {k: v for k, v in reviewed.items() if k != name}
            with self.subTest(removed=name), self.assertRaises(ValueError):
                verify_delta(served, dump(removed), dump(removed))
            changed = {**reviewed, name: {**reviewed[name], "extra": True}}
            with self.subTest(changed=name), self.assertRaises(ValueError):
                verify_delta(served, dump(changed), dump(reviewed))
        # b62-staging stays untouched even when the reviewed text asks for it.
        touched = {**reviewed, "b62-staging": {**reviewed["b62-staging"], "extra": True}}
        with self.assertRaises(ValueError):
            verify_delta(served, dump(touched), dump(touched))
        without_staging = fingerprints(dump({k: v for k, v in live.items() if k != "b62-staging"}))
        with self.assertRaises(ValueError):
            verify_delta(without_staging, dump(reviewed), dump(reviewed))
        # Not in the reviewed text at all.
        with self.assertRaises(ValueError):
            verify_delta(served, dump(reviewed), dump(live))
        # Once served, taking it out again is a removal like any other.
        with self.assertRaises(ValueError):
            verify_delta(fingerprints(dump(reviewed)), dump(live), dump(live))

    def test_a_new_client_that_differs_anywhere_from_the_reviewed_text_is_refused(self):
        reviewed = registered_clients()
        served = fingerprints(dump({k: v for k, v in reviewed.items() if k != "global-classroom"}))
        entry = copy.deepcopy(reviewed["global-classroom"])
        count = 0
        for changed in edited_copies(entry):
            count += 1
            with self.assertRaises(ValueError, msg=dump(changed)):
                verify_delta(served, dump({**reviewed, "global-classroom": changed}), dump(reviewed))
        self.assertGreater(count, len(dump(entry)) // 2)
        renamed = {k: v for k, v in reviewed.items() if k != "global-classroom"}
        with self.assertRaises(ValueError):
            verify_delta(served, dump({**renamed, "global-classroom-": entry}), dump(reviewed))

    def test_duplicate_json_key_refused(self):
        with self.assertRaises(ValueError):
            fingerprints('{"a":{},"a":{}}')


if __name__ == "__main__":
    unittest.main()
