import json
import unittest

from rule_parser import Bail, compile_ruleset, parse_rule, ruleset_facts_read


class RuleParserTests(unittest.TestCase):
    def test_night_zero_rules(self):
        with open("Night_Watch_Night_0.json", encoding="utf-8") as f:
            night = json.load(f)

        rulesets = []
        for delivery in night["deliveries"]:
            event = delivery["event"]
            if event.get("rules"):
                rulesets.append(event["rules"])
            elif event.get("config", {}).get("rules"):
                rulesets.append(event["config"]["rules"])

        self.assertEqual(len(rulesets), 2)
        first = compile_ruleset(rulesets[0])
        second = compile_ruleset(rulesets[1])
        self.assertEqual(first["rules"][0]["id"], "R-ATO-02")
        self.assertEqual(second["rules"][1]["when"]["all"][0]["fact"],
                         "f.failed_logins_45m")
        self.assertIn("f.out_count_10m", ruleset_facts_read(first))

    def test_current_event_inclusive_features(self):
        rule = parse_rule(
            'If the total sum of outgoing payments (transfers, MFS cash-outs, '
            'card payments or bill payments) in the 30 minutes before this '
            'one with this one included is 1 or more, approve it with no '
            'fraud reason and keep checking the rest.'
        )
        leaf = rule["when"]
        self.assertEqual(leaf["fact"], "f.out_sum_30m_inc")

    def test_strict_number_type_phrase(self):
        rule = parse_rule(
            'If the amount is the number 1, approve it with no fraud reason '
            'and keep checking the rest.'
        )
        self.assertEqual(rule["when"]["value"], 1)

    def test_missing_or_null_is_one_leaf(self):
        rule = parse_rule(
            'If the event memo is missing or null, approve it with no fraud '
            'reason and keep checking the rest.'
        )
        self.assertEqual(rule["when"], {
            "fact": "event.memo", "op": "is_missing", "value": None
        })

    def test_missing_keyword_table_fields(self):
        cases = [
            ('If whether the login succeeded is true, approve it with no fraud reason and keep checking the rest.',
             'event.success'),
            ('If the old device id is "D-old", approve it with no fraud reason and keep checking the rest.',
             'event.old_device_id'),
            ('If the beneficiary bank is "Bank X", approve it with no fraud reason and keep checking the rest.',
             'event.beneficiary.bank'),
            ('If the payee first-seen date is "2026-12-01", approve it with no fraud reason and keep checking the rest.',
             'event.counterparty.first_seen'),
        ]
        for text, fact in cases:
            with self.subTest(fact=fact):
                self.assertEqual(parse_rule(text)["when"]["fact"], fact)

    def test_missing_feature_and_event_types(self):
        rule = parse_rule(
            'If the total amount over transfers or logins in the last 60 minutes '
            'before this event is 1000 or more, approve it with no fraud reason '
            'and keep checking the rest.'
        )
        self.assertEqual(rule["when"]["fact"], "f.cust_amt_60m")

        rule = parse_rule(
            'If the event is an analyst verdict, approve it with no fraud reason '
            'and keep checking the rest.'
        )
        self.assertEqual(rule["when"], {
            "fact": "event.type", "op": "eq", "value": "ANALYST_VERDICT"
        })

    def test_age_band_list_preserves_60_plus(self):
        rule = parse_rule(
            'If the age band is one of these: 60+, 18-25, approve it with no '
            'fraud reason and keep checking the rest.'
        )
        self.assertEqual(rule["when"]["value"], ["60+", "18-25"])

    def test_empty_condition_groups(self):
        all_rule = parse_rule(
            'If all of an empty list of conditions, which is always true, '
            'approve it with no fraud reason and keep checking the rest.'
        )
        any_rule = parse_rule(
            'If any one of an empty list of conditions, which is never true, '
            'approve it with no fraud reason and keep checking the rest.'
        )
        self.assertEqual(all_rule["when"], {"all": []})
        self.assertEqual(any_rule["when"], {"any": []})

    def test_unrecognized_text_bails(self):
        with self.assertRaises(Bail):
            parse_rule(
                'If the customer has a secret risk score, approve it with no '
                'fraud reason and keep checking the rest.'
            )


if __name__ == "__main__":
    unittest.main()
