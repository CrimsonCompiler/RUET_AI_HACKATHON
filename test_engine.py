import copy
import json
import unittest

from engine import EngineError, NightWatch


class EngineTests(unittest.TestCase):
    def setUp(self):
        with open("Night_Watch_Night_0.json", encoding="utf-8") as f:
            self.night = json.load(f)

    def test_night_zero_delivery_order(self):
        engine = NightWatch()
        for delivery in self.night["deliveries"]:
            status, body = engine.decide_with_status(delivery["event"])
            self.assertEqual(status, delivery["status"])
            expected = copy.deepcopy(delivery["body"])
            expected.pop("explanation", None)
            body.pop("explanation", None)
            self.assertEqual(body, expected)

    def test_duplicate_is_idempotent(self):
        engine = NightWatch()
        engine.decide(self.night["deliveries"][0]["event"])
        event = self.night["deliveries"][1]["event"]
        first = engine.decide_with_status(event)
        second = engine.decide_with_status(copy.deepcopy(event))
        self.assertEqual(first, second)

        changed = copy.deepcopy(event)
        changed["success"] = not changed["success"]
        with self.assertRaises(EngineError) as ctx:
            engine.decide(changed)
        self.assertEqual(ctx.exception.code, "PAYLOAD_MISMATCH")

    def test_compile_failure_is_422_and_consumes_sequence(self):
        engine = NightWatch()
        start = copy.deepcopy(self.night["deliveries"][0]["event"])
        start["session_id"] = "S-BAD"
        start["config"]["rules"]["rules"][0]["text"] = "not a valid rule"
        self.assertEqual(engine.decide_with_status(start)[0], 422)
        duplicate = engine.decide_with_status(copy.deepcopy(start))
        self.assertEqual(duplicate[0], 422)


if __name__ == "__main__":
    unittest.main()
