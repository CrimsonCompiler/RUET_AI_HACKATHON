# Night Watch — Test Plan (Unit, API/System, End-to-End)

**Project:** BYTE CITY AI Hackathon · RUET CSE Fest 2K27 · Mission 01  
**Target:** A deployed HTTP service exposing `GET /health` and `POST /decide`  
**Sources of truth:**

1. `problem_set/Night_Watch_Problem_Statement.pdf` (cited below as **PS §n**)
2. `problem_set/Night_Watch_Rule_Language.pdf` (cited as **RL §n**)
3. `problem_set/Night_Watch_Night_0.json` (practice night **P-03**, cited as **N0**)

> This document is a test **plan**, not an implementation. It defines what to test, the expected result for each case, the oracle rules, the test data to build, and the order to run everything in. The only executable artifact currently included is the Night 0 replay harness (`tests/e2e/replay_night.py`).

---

## 0. What is under test

| Component | Responsibility | Spec |
|---|---|---|
| HTTP contract | `/health`, `/decide`, status codes, JSON bodies, 8 s limit | PS §5, §8.4, §12 |
| Request validation | JSON parsing, required fields, types, enums, timestamps, unknown types/sessions/accounts | PS §7, §8.4 |
| Session/order engine | per-`session_id` state, seq ordering, out-of-order buffering, gap timeout, stale seq, isolation | PS §6, §7.2 |
| Idempotency | duplicate seq returns the exact first response, even after rule updates | PS §6 |
| Rule compiler | English rule text → `{when, then, stop}` AST | RL §1.1–1.7 |
| Rule evaluator | priority, stop/continue, default, operators, missing facts | RL §1.2–1.5 |
| Fact/feature engine | every `event.*`, built-in fact, and `f.*` feature in the keyword table; facts echoed in responses | RL §1.5–1.6, §2 |
| Decision pipeline | money-in, frozen, funds, rules, hold capacity, freeze, apply/store | PS §10.2 |
| Ledger | available balance, reservations, debits, credits, internal transfers | PS §10.1 |
| Holds & verdicts | per-hour capacity, FRAUD/LEGIT, release/capture, confirmed fraudster | PS §10.3–10.4 |
| Freeze | permanent for the night; later money-out declined; money-in still credited | PS §10.5 |
| Reliability | health readiness, latency, concurrency, deterministic answers | PS §12, §11 |

**Out of scope:** frontend, TLS certificate quality, hosting provider internals, explanation-video content. (`explanation` is required on money events but is **not scored**, PS §8.2.)

---

## 1. Test strategy at a glance

Use a five-layer pyramid. Each layer catches a different class of defect and gives fast feedback.

| Layer | Test IDs | Scope | Speed | Proves |
|---|---|---|---|---|
| L1 Unit | RC, OP, MIS, EVAL, FACT, BIN, FEAT, PIPE, LEDG, HOLD, VERD, FRZ, ORD, IDEM | Pure compiler/evaluator/features/pipeline/session functions, no HTTP | milliseconds | Exact rule semantics and money math |
| L2 Component | ORD, IDEM, ISO | Session engine with a fake transport/clock | fast | Ordering, buffering, gaps, duplicate cache, isolation |
| L3 API/System | API, VAL, CMP, RESP | Real HTTP app, in-process or localhost | seconds | Contract, validation, error codes, statuses |
| L4 End-to-End | E2E-001 … E2E-014 | A running service, complete recorded/synthetic nights | tens of seconds | Grader-like behavior and scoring outcomes |
| L5 Reliability / non-functional | CONC, REL, E2E-005/014 | 30-request bursts, multiple concurrent nights, latency, cold start | minutes | Concurrency, uptime readiness, determinism |

### 1.1 Two oracles

1. **Recorded golden oracle** — N0 gives the exact expected status/body for seven deliveries. Use it verbatim for E2E-001. Never edit the golden file; compare against it.
2. **Spec-derived oracle** — for everything the recorded night does not cover, hand-compute the expected result from PS/RL. For features, the expected value must be computable by hand from the history and the keyword-table definition. Do **not** generate expected values with the implementation under test (that is a tautology); use a small independent reference calculation or hand arithmetic.

Because hidden nights use other accounts/rules/thresholds (PS §14), every rule engine test must be generated from the keyword table, not from N0 only.

---

## 2. Quality gates / exit criteria

The build is **not shippable** unless all of these pass:

| Gate | Criterion |
|---|---|
| G1 Health | `GET /health` returns HTTP 200 `{"status":"ok"}` within 90 s of first call (PS §5, §12). |
| G2 Night 0 | `python tests/e2e/replay_night.py --base-url <url>` reports **7/7 deliveries matched**, all fields, all facts. |
| G3 Validation | 100 % of the `VAL-*` catalog matches the expected status **and** error code; no invalid event changes state or consumes a seq. |
| G4 Rules | 100 % of `RC-001 … RC-020` compile to the expected AST; all `OP/MIS/EVAL` cases pass. |
| G5 Facts | Every keyword in Appendix B is covered by at least one `BIN-*`/`FEAT-*` test, including window boundaries and current-event inclusion. |
| G6 Money | Pipeline/ledger/hold/verdict/freeze suites pass; no path can make available balance negative; every approved/held/captured taka is traceable. |
| G7 Ordering | Out-of-order wave returns the same per-seq answers as ordered delivery; gap expiry produces `409 STALE_SEQ` for the late copy; no request exceeds 8 s. |
| G8 Idempotency | Re-sending any stored seq returns the exact first status/body, including after `RULES_UPDATE` and after later events changed state. |
| G9 Concurrency | 10 concurrent sessions × ~30-event bursts complete with no cross-session contamination; p100 < 8 s. |
| G10 Isolation | Same customer/account/seq IDs in two sessions do not leak state; freeze, holds, confirmed-fraud, counters and duplicate cache are per session. |
| G11 Determinism | Replaying a night with a fresh session ID yields identical per-seq responses; permuting delivery order within waves yields identical per-seq responses. |
| G12 Deployed smoke | G1 + G2 + a small validation probe pass against the **deployed HTTPS base URL** before submission lock. |

Stop-the-line rule: a failure in G2, G6, or G8 blocks deployment; a failure in G4/G5 is a correctness bug that will cost rule/fact marks.

---

## 3. Oracle and comparison rules

These rules must be encoded once in a shared `assert_response()` helper and reused by every API/E2E test.

### 3.1 Status and body

| Situation | Comparison |
|---|---|
| HTTP 200 | Compare `decision`, `reason_codes`, `matched_rules`, `actions`, `balance_after` (if expected), `facts` (every expected key/value). Ignore `explanation`; ignore extra JSON keys. |
| HTTP 400/409/422 | Compare status **and** `body["error"]` exactly (`PS §8.4`). |
| Any other status, non-JSON body, timeout, unreachable | Test fails; the grader fails every check on that event (`PS §5.1`). |

### 3.2 Field-level rules

- `decision`: exact uppercase enum. `APPROVE` for money-in; `APPROVE/HOLD/DECLINE` for money-out; `ACK` for every non-money event (`PS §8.2`).
- `reason_codes`: array; **order matters**; from matched rules, or exactly one system code from the pipeline; `["NONE"]` when nothing to report.
- `matched_rules`: rule ids in evaluation order; `[]` when no rule matched or the rule engine was not reached.
- `actions`: `[]`, or exactly one `{"type":"FREEZE","account_id":"..."}` (`PS §10.2` step 6).
- `balance_after`: available balance after the event, **money events only**; omit or `null` otherwise (`PS §8.2`). A test that expects an integer must fail on `null` and vice versa.
- `facts`: every built-in fact and feature read by an **enabled** rule of the **live** ruleset, for this event. Missing value → JSON `null`. Do **not** include `event.*` fields, facts of disabled rules, or facts of rules not in the live ruleset. Names not in the keyword table are not graded (`PS §8.2`, RL §1.6).
- `explanation`: required on every money event but not scored; tests must not compare its text. Presence can be asserted.
- Non-money event: the correct body is exactly
  `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}`
  (`PS §8.2`). `facts` may be omitted or `{}`.
- Duplicate: compare **complete** first response body to the duplicate response body (including `explanation`, if the service produces one), not to the golden oracle.

### 3.3 Error precedence

The grader guarantees **one problem per invalid event** (`PS §8.4`). Test data must therefore isolate a single defect. Where two defects are present, do not assert a precedence that the spec does not state. The recommended internal order is: JSON parse → envelope required fields → field types/enums → known type → known session → known account → duplicate/payload-mismatch → stale seq. Record this order in code comments; add ambiguous combinations as exploratory tests (AMB list, §11).

---

## 4. Environments, fixtures and data design

### 4.1 Environments

| Env | Use |
|---|---|
| Unit | In-process calls to pure functions; fake/monotonic clock for gap tests; no sockets. |
| Local API | App served on `127.0.0.1` (FastAPI `TestClient` or `uvicorn`), full HTTP stack, real JSON. |
| Local E2E | `tests/e2e/replay_night.py` + synthetic nights against local server. |
| Deployed E2E | Same harness against the public HTTPS base URL; run after every deploy and at T-10 min. |
| Soak | 10 sessions concurrently, 30-request bursts, repeated replays; run for 10–15 min. |

### 4.2 Fixtures to create

```
tests/
  conftest.py                      # assert_response, http client, session factory, clock
  fixtures/
    base_session_start.json        # one account A-1, C-1, balance 100000, empty rules
    night0.json                    # copy of problem_set/Night_Watch_Night_0.json (frozen)
    night_ato.json                 # E2E-006 fixture
    night_mule.json                # E2E-007 fixture
    night_card.json                # E2E-008 fixture
    night_holds.json               # E2E-010 fixture
  cases/
    rule_compilation_cases.json    # RC-001..RC-020 (included)
    api_validation_cases.json      # or the table in §6.3 encoded as JSON
```

### 4.3 Data conventions

- Every synthetic night gets a **globally unique** `session_id` (e.g., `S-TEST-<uuid>`); clean up/abandon state after the test. Never reuse a session id across scenarios expecting a fresh night.
- Use at least two accounts and two customers so isolation and internal transfers are testable.
- Timestamps are always `YYYY-MM-DDTHH:MM:SS+06:00`, whole seconds, Bangladesh time (`PS §7.2`). Use helper functions; never hand-type timestamps in dozens of places.
- Put `seq` in strictly increasing order with `ts`; vary `received_at` independently (including large delays and earlier-than-`ts` impossible values are **not** sent).
- The customer profile is immutable within a night and each customer owns exactly one account (`PS §7.5`).
- For out-of-order/gap tests, shorten `gap_timeout_ms` in the fixture (e.g., 100–200 ms) for fast unit/component tests; keep at least one E2E night with the real `1500 ms` to validate the contract.
- Keep money amounts as integers, include boundary values 0/1, `amount == available`, `amount == available + 1`, huge 64-bit values (RL §1.4: numbers may exceed 32 bits).

### 4.4 Night 0 fixture trace

| Delivery index | seq | type | wave | Expected |
|---|---|---|---|---|
| 0 | 1 | SESSION_START | seq | ACK |
| 1 | 2 | LOGIN (fail) | seq | ACK |
| 2 | 3 | LOGIN (fail) | ooo block 0 | ACK |
| 3 | 4 | SIM_SWAP | ooo block 0 | ACK |
| 4 | 5 | RULES_UPDATE | seq | ACK |
| 5 | 6 | TRANSFER 15000 | seq | **HOLD**, `ACCOUNT_TAKEOVER`, `["R-ATO-03"]`, balance 65000, facts `{f.mins_since_sim_swap:15, counterparty.is_new:true, f.out_count_10m:0, f.failed_logins_45m:2}` |
| 6 | 7 | SESSION_END | seq | ACK |

- `waves[0].order = [4, 3]`: within block 0 the grader sends **seq 4 before seq 3**, at most 100 ms apart (`PS §6.2`). The replay harness implements this.
- `saved_reference = saved_if_answered = -22500.0`: informational for the recorded night; the API does not expose saved Taka. Compute the metric in the E2E consequence tests from labelled fraud/legit events.

---

## 5. Unit test plan

### 5.1 Rule compiler (`RC-*`)

Use `tests/cases/rule_compilation_cases.json`. For each case, call `compile_rule(rule.text)` and deep-compare the AST with `expected`. Then evaluate the compiled rule against a table of fact maps (true/false/missing) and compare with hand-computed results.

| ID | Focus | Expected |
|---|---|---|
| RC-001 | N0 R-1 ATO-02 | `all[mins_since_sim_swap lte 60, counterparty.is_new eq true, any[amount gte 50000, out_count_10m gte 1]]`, DECLINE/ACCOUNT_TAKEOVER, freeze true, stop true |
| RC-002 | N0 R-2 ATO-02 (reworded) | Same AST as RC-001 |
| RC-003 | N0 R-2 ATO-03 | `all[failed_logins_45m gte 2, mins_since_sim_swap lte 60]`, HOLD/ACCOUNT_TAKEOVER, freeze false, stop false |
| RC-004 | gte, DECLINE without freeze | stop true, freeze false |
| RC-005 | `in` with enum list | `["STUDENT","ELDERLY"]` |
| RC-006 | `neq`, APPROVE/NONE | continue |
| RC-007 | `is_missing` | `event.memo` |
| RC-008 | `not` over `all` | nested AST |
| RC-009 | `contains_any` with quoted values | `["Cash","bonus"]` |
| RC-010 | `either … or …` → `any`, `lt`, `neq` | nested AST |
| RC-011 | `all of these` | nested AST |
| RC-012 | `any one of these`, feature facts | nested AST |
| RC-013 | empty `in` list | false leaf |
| RC-014 | empty `all` | true leaf |
| RC-015 | boolean vs number type mismatch | `eq 1` on boolean fact (must never match) |
| RC-016 | `first_seen_days lte 30` | built-in fact |
| RC-017 | `mins_since_beneficiary_add lte 10` | built-in fact |
| RC-018 | `is none of these` → `not_in` | list |
| RC-019 | APPROVE/NONE outcome words, continue | `["NONE"]` behavior |
| RC-020 | `gt`, DECLINE no freeze | continue |

Additional compiler tests:

| ID | Case | Expected |
|---|---|---|
| RC-101 | Outcome said first, condition last (“Decline it … when …”) | Same AST as equivalent condition-first text |
| RC-102 | Two sentences, same rule | Same AST |
| RC-103 | `both … and …` nested inside `either … or …` | Nested `any[all[...], ...]` |
| RC-104 | Up to 5 nesting levels | Compiles; 6-level input is out of contract (exploratory) |
| RC-105 | Rule mentions a term the keyword table does not define | Compiles to a fact name; evaluation treats it as **missing**, never as `422` (RL §1.1, §1.6 item 5) |
| RC-106 | `enabled: false` | Compiles but evaluator skips it entirely; its facts are not echoed |
| RC-107 | Freeze omitted on a DECLINE rule | `freeze: false` |
| RC-108 | Freeze said on a non-DECLINE rule | Out of contract; compiler should not set an illegal freeze (exploratory) |
| RC-109 | Priority tie by id ascending code-point | e.g. `R-10` is evaluated before `R-2` |
| RC-110 | Same rule text, different wording, same meaning | ASTs are equivalent and produce identical decisions |
| RC-111 | Compiler failure injection | Endpoint returns `422 COMPILATION_FAILED` for `SESSION_START`/`RULES_UPDATE`; other types never 422 |
| RC-112 | Compile twice | Deterministic AST (no hidden mutable state) |

**422 behavior tests (RL §1.8):**

| ID | Setup | Expected |
|---|---|---|
| CMP-001 | `SESSION_START` whose ruleset compiler is forced to fail | `422 {"error":"COMPILATION_FAILED"}`; event takes its seq’s turn; duplicate of that seq gets the same 422 |
| CMP-002 | After CMP-001, next money-out reaches a night with no rules | Uses the submitted ruleset’s `default`; night still has config + accounts; money-in/step 2/step 3 still work |
| CMP-003 | `RULES_UPDATE` compiler failure | 422; previous ruleset remains in force |
| CMP-004 | Injection failure on a non-`SESSION_START`/`RULES_UPDATE` type | Must never return 422 (not allowed by PS §5.1); return the normal event response |
| CMP-005 | Duplicate of failed update | Same 422; no state change on the duplicate |

### 5.2 Operators (`OP-*`)

RL §1.4 is a small, exact algebra. Table-drive every operator against each JSON type.

| ID | Operator | Cases |
|---|---|---|
| OP-001 | `eq`/`neq` | strings case-sensitive and untrimmed; numbers; booleans; null; different types never equal; `neq` on missing is **false** |
| OP-002 | `gt/gte/lt/lte` | integer boundaries exactly at, ±1; fact must be a number; boolean is not a number; string `"5"` is not a number; huge >32-bit integers |
| OP-003 | `in`/`not_in` | present/absent; mixed-type elements never equal; empty array → `in` false, `not_in` true; missing fact → both false |
| OP-004 | `contains_any` | NFC normalization both sides; case-insensitive; substring; empty string element matches any present string; empty array false; non-string fact false; Bangla text preserved |
| OP-005 | `is_missing` | missing key, explicit null, empty string `""` is **present** (so false), zero/false are present |
| OP-006 | `not` | negates child exactly; `not(missing-leaf)` is true by design (RL §1.4 warning box) |
| OP-007 | `all` / `any` | empty `all` true; empty `any` false; short-circuit irrelevant to result but assert no exceptions |
| OP-008 | Type strictness | `counterparty.is_new eq 1` never matches; `"7000"` string vs 7000 number never matches |
| OP-009 | No errors | No operator ever raises; unknown fact is missing; malformed fact type simply makes leaf false |

### 5.3 Missing facts, types and unknown keywords (`MIS-*`)

| ID | Case | Expected |
|---|---|---|
| MIS-001 | Fact absent for this event type (e.g. `merchant.category` on TRANSFER) | Missing; every operator except `is_missing` is false |
| MIS-002 | Fact explicitly `null` (`memo`, `first_seen`, `counterparty.confirmed_fraud` before any verdict) | Same as missing |
| MIS-003 | Fact present but wrong type for the operator | Leaf false, no exception |
| MIS-004 | Unknown keyword (not in table) | Missing |
| MIS-005 | Surrounding `not` over a missing leaf | True (intended) |
| MIS-006 | Empty string | Present, not missing |
| MIS-007 | `0` and `false` | Present, not missing |

### 5.4 Evaluation order, stop, default (`EVAL-*`)

| ID | Case | Expected |
|---|---|---|
| EVAL-001 | Rules with priorities 10, 20, 30 | Evaluated ascending; `matched_rules` in that order |
| EVAL-002 | Priority tie | Ascending id code-point order |
| EVAL-003 | No rule matches | `default.decision`, `default.reason`, `matched_rules: []` |
| EVAL-004 | Enabled rule matches and `stop: true` | Later rules are not evaluated; later rules’ outcomes do not change the response |
| EVAL-005 | Stop rule does **not** match | No effect; evaluation continues |
| EVAL-006 | Non-stop rule matches, later rule does not | First rule’s outcome stands |
| EVAL-007 | Multiple non-stop rules match | **AMB-01** (see §11): record the chosen semantics (assumed: last match wins; `matched_rules` lists all matches in order; `reason_codes` reflects matched rules in order). Lock this with a test after the oracle is confirmed. |
| EVAL-008 | Disabled rule with the highest priority | Skipped completely; no match, no fact read, no effect |
| EVAL-009 | Default reason NONE | `reason_codes: ["NONE"]` when no match |
| EVAL-010 | Rule outcome is APPROVE with reason NONE | `reason_codes` contains NONE, not a fraud family |
| EVAL-011 | Rules update replaces the ruleset | Only the new ruleset is used; old ids are not matched |
| EVAL-012 | New rule reads a feature first used tonight | It sees all earlier valid non-duplicate events, including those processed under older rulesets (RL §1.6 item 2) |

### 5.5 Facts echoed in responses (`FACT-*`)

| ID | Case | Expected |
|---|---|---|
| FACT-001 | Ruleset reads three facts | `facts` contains exactly those keys, values computed for this event |
| FACT-002 | Rule reads a missing built-in (e.g. `counterparty.is_new` on MFS_CASHOUT) | Key present with `null` |
| FACT-003 | `event.amount` used in a rule | `facts` must **not** echo `event.amount` (PS §8.2) |
| FACT-004 | Disabled rule reads a feature | That feature is not in `facts` |
| FACT-005 | Two enabled rules read the same fact | One key, one value |
| FACT-006 | Rule engine not reached (money-in, frozen, insufficient funds) | `facts` is `{}` or omitted |
| FACT-007 | Undefined keyword used | Echo `null` or omit; never invent a value |
| FACT-008 | Rule stops before a later enabled rule that reads a feature | **AMB-02**: spec says “every … fact that an enabled rule of the live ruleset reads”; test the literal reading (include it) and flag if the reference differs |
| FACT-009 | Facts after `RULES_UPDATE` | Only the live ruleset’s enabled rules contribute |
| FACT-010 | Duplicate of a money event | Same `facts` object as the first answer, even if rules changed later |

### 5.6 Built-in facts (`BIN-*`)

| ID | Fact | Cases |
|---|---|---|
| BIN-001 | `account.balance` | Available (after reservations) just before a money-out; missing on money-in/non-money; money-out only |
| BIN-002 | `txn.hour` | Dhaka hour 0–23 at 23:59 and 00:00 boundaries; missing on non-money; money-out only |
| BIN-003 | `txn.geo_is_home` | Exact, case-sensitive match; false when different; missing when event has no `geo` (e.g. BILL_PAY, SALARY_CREDIT) |
| BIN-004 | `txn.amount_pct_of_monthly_avg` | `floor(amount*100/max(1,avg_monthly_out))`; avg 0 → max(1); exact 50 %; floor of 33.33; huge positive ints; money-out only |
| BIN-005 | `counterparty.is_new` | true iff `first_seen is null`; false when a date; missing on every non-TRANSFER |
| BIN-006 | `counterparty.first_seen_days` | Calendar days in Dhaka; missing when `first_seen` null; TRANSFER only |
| BIN-007 | `counterparty.confirmed_fraud` | false initially; true after FRAUD verdict on any earlier transfer to that payee; per session; missing on non-TRANSFER |
| BIN-008 | `counterparty.mins_since_beneficiary_add` | Last `BENEFICIARY_ADD` of same customer + same payee; full minutes floor; missing if never; TRANSFER only; add after the transfer ts cannot count |

### 5.7 Features (`FEAT-*`) — full keyword matrix

Every feature needs: (a) a unit test with the exact history/expected value, (b) a lower/upper window boundary test, (c) a wrong-key test, (d) a current-event inclusion/exclusion test, (e) an empty-value test.

| Feature | Event types counted | Key | Window | Current counts? | Empty |
|---|---|---|---|---|---|
| `f.agents_90m` | MFS_CASHOUT | account_id | 90 m | yes | 0 |
| `f.bills_20m` | BILL_PAY | account_id | 20 m | no | 0 |
| `f.card_30m` | CARD_TXN | card_id | 30 m | no | 0 |
| `f.card_cnt_5m` | CARD_TXN | card_id | 5 m | no | 0 |
| `f.card_count_10m` | CARD_TXN | card_id | 10 m | no | 0 |
| `f.card_max_120m` | CARD_TXN | card_id | 120 m | yes | missing |
| `f.card_max_30m` | CARD_TXN | card_id | 30 m | no | missing |
| `f.card_txn_15m` | CARD_TXN | card_id | 15 m | no | 0 |
| `f.cash_count_60m` | MFS_CASHOUT | customer.id | 60 m | no | 0 |
| `f.cash_max_45m` | MFS_CASHOUT | account_id | 45 m | no | missing |
| `f.cashouts_10m` | MFS_CASHOUT | account_id | 10 m | no | 0 |
| `f.cp_senders_30m` | TRANSFER | counterparty.account_id | 30 m | yes | 0 |
| `f.cust_amt_60m` | TRANSFER, LOGIN | customer.id | 60 m | no | 0 |
| `f.dev_big_60m` | TRANSFER, MFS_CASHOUT amount ≥ 10000 | device_id | 60 m | no | 0 |
| `f.dev_fail_30m` | LOGIN success=false | device_id | 30 m | no | 0 |
| `f.dev_people_60m` | LOGIN, TRANSFER | device_id | 60 m | no | 0 |
| `f.devices_60m` | LOGIN | customer.id | 60 m | no | 0 |
| `f.failed_25m` | LOGIN success=false | customer.id | 25 m | no | 0 |
| `f.failed_logins_{20,30,45,60}m` | LOGIN success=false | customer.id | 20/30/45/60 m | no | 0 |
| `f.last_memo` | TRANSFER (latest earlier) | account_id | — | no | missing |
| `f.last_out_memo` | TRANSFER, MFS_CASHOUT (latest) | account_id | — | no | missing |
| `f.last_reset_method` | PASSWORD_RESET (latest) | customer.id | — | no | missing |
| `f.mins_since_device_change` | DEVICE_CHANGE (latest) | customer.id | — | no | missing |
| `f.mins_since_fail` | LOGIN success=false (latest) | customer.id | — | no | missing |
| `f.mins_since_login` | LOGIN success=true (latest) | customer.id | — | no | missing |
| `f.mins_since_out` | TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY (latest) | account_id | — | no | missing |
| `f.mins_since_reset` | PASSWORD_RESET (latest) | customer.id | — | no | missing |
| `f.mins_since_sim_swap` | SIM_SWAP (latest) | customer.id | — | no | missing |
| `f.new_device` | DEVICE_CHANGE (latest) | customer.id | — | no | missing |
| `f.out_cnt_60m` | 4 money-out types | account_id | 60 m | no | 0 |
| `f.out_count_{10,15,20,25,30}m` | 4 money-out types | account_id | 10/15/20/25/30 m | no | 0 |
| `f.out_new_sum_90m` | TRANSFER with `first_seen` null | account_id | 90 m | no | 0 |
| `f.out_sum_30m_inc` | 4 money-out types | account_id | 30 m | yes | 0 |
| `f.out_sum_{15,30,60,90}m` | 4 money-out types | account_id | 15/30/60/90 m | no | 0 |
| `f.payers_60m` | TRANSFER | counterparty.account_id | 60 m | no | 0 |
| `f.senders_15m` | TRANSFER | counterparty.account_id | 15 m | yes | 0 |
| `f.senders_to_cp_60m` | TRANSFER | counterparty.account_id | 60 m | yes | 0 |
| `f.small_card_10m` | CARD_TXN amount ≤ 100 | card_id | 10 m | no | 0 |
| `f.tr_max_60m` | TRANSFER | account_id | 60 m | no | missing |

Feature semantics to test once, globally:

| ID | Rule | Test |
|---|---|---|
| FEAT-001 | History = every valid, non-duplicate **processed** event in seq order, whatever its decision | Include approved, held, declined, and non-money events in history; assert they count. |
| FEAT-002 | Lost/invalid/duplicate events are not history | Drop a seq, send a duplicate, assert counts exclude both. |
| FEAT-003 | A feature sees all earlier events, including before the rule first read it | Add events, then `RULES_UPDATE` introducing a feature, assert it sees pre-update history. |
| FEAT-004 | Same key required; current event with no key → feature missing | e.g. `f.card_*` on a TRANSFER, or `f.senders_*` on a transfer without counterparty (not possible in contract); use event type mismatch. |
| FEAT-005 | Past event with no key never counts | e.g. LOGIN without `device_id` in `f.dev_*` (only if contract admits an absent optional; otherwise use a different key mismatch). |
| FEAT-006 | Window `[t−W, t]`, both ends included | Event exactly at `t−W` counts; one second earlier does not. |
| FEAT-007 | “Minutes since” floors | 59.9 s → 0; 60 s → 1; 119 s → 1. |
| FEAT-008 | Distinct counts treat different JSON types as different values | e.g. `agent_id` `"1"` vs `1` if such data can be crafted; otherwise test strings only and document. |
| FEAT-009 | Empty → 0 vs missing | Max/min/latest features are missing; counts are 0. |
| FEAT-010 | Sum skips events without `amount` | `f.cust_amt_60m` includes LOGIN events but adds nothing for them. |
| FEAT-011 | `f.out_new_sum_90m` only TRANSFERs with missing/null `first_seen` | Mix new and known payees; assert only new sums. |
| FEAT-012 | Current event counts only where the table says so | `f.out_sum_30m_inc`, `f.card_max_120m`, `f.agents_90m`, `f.cp_senders_30m`, `f.senders_15m`, `f.senders_to_cp_60m` include current; all others exclude. |
| FEAT-013 | Current event not in history but counted by “current counts” features only if it qualifies | Wrong type/key/filter current event does not count. |
| FEAT-014 | `f.last_memo`/`f.last_out_memo`/`f.last_reset_method` pick the latest **earlier** event; missing if that event has no memo/method | Test latest event with null memo → missing, not an older memo. |
| FEAT-015 | `f.new_device` picks the latest device change | Two changes; assert newest. |
| FEAT-016 | Features are computed only when the rule engine is reached | Frozen/insufficient/money-in responses must not compute or echo features. |
| FEAT-017 | Timezone | All windows/calendar calculations use Asia/Dhaka (UTC+06:00), never the host timezone. |
| FEAT-018 | Arrival order irrelevant | Same history delivered out of order yields the same feature values in seq order. |

### 5.8 Pipeline and ledger (`PIPE-*`, `LEDG-*`)

| ID | Setup | Expected |
|---|---|---|
| PIPE-001 | SALARY_CREDIT into normal account | APPROVE, `["NONE"]`, credit, `balance_after`, no rules/facts |
| PIPE-002 | SALARY_CREDIT / REMITTANCE_IN into **frozen** account | APPROVE, credit; freeze never blocks money-in |
| PIPE-003 | Money-out from frozen account | DECLINE `["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`, balance unchanged, facts absent |
| PIPE-004 | available < amount | DECLINE `["INSUFFICIENT_FUNDS"]`, no rule evaluation, matched/actions empty, balance unchanged |
| PIPE-005 | available == amount | Passes step 3; proceeds to rules |
| PIPE-006 | Rule says HOLD with capacity available | Decision HOLD, reserve amount, available decreases, `balance_after` shows available |
| PIPE-007 | Rule says DECLINE | No money effect |
| PIPE-008 | Rule says APPROVE | Debit amount |
| PIPE-009 | Rule engine not reached | No `facts`; `matched_rules: []` |
| PIPE-010 | Steps 2/3 response | Stored under seq like any response; duplicate returns it |
| PIPE-011 | Step order | 1 → 2 → 3 → 4 → 5 → 6 → 7; a step that responds ends the pipeline except 5–7 always follow 4 |
| PIPE-012 | Hold capacity converts HOLD → APPROVE | Reason is exactly `["HOLD_CAPACITY_EXCEEDED"]`; decision APPROVE; `matched_rules` unchanged; debit amount; capacity **not** consumed |
| PIPE-013 | Final DECLINE + matched DECLINE rule has freeze | `actions: [{"type":"FREEZE","account_id":...}]`; account frozen |
| PIPE-014 | Final HOLD but a matched DECLINE rule has freeze | No freeze (freeze only when final decision is DECLINE) |
| PIPE-015 | Two matched rules, one freeze true | Actions ambiguous if final decision HOLD; test with final DECLINE |
| PIPE-016 | Approval of INTERNAL transfer | Receiver A- account credited immediately |
| PIPE-017 | Hold of INTERNAL transfer | Receiver not credited until LEGIT verdict |
| PIPE-018 | Multiple accounts | Each balance tracked independently |

Ledger invariants (property tests over random valid nights):

| ID | Invariant |
|---|---|
| LEDG-001 | For every account, `opening_balance + credits − approved_debits − captured_holds = available + reserved` at every seq. |
| LEDG-002 | Available balance never becomes negative through any path. |
| LEDG-003 | DECLINE never changes any balance (except an internal receiver, which is not credited on decline). |
| LEDG-004 | HOLD reserves exactly once; repeated duplicate does not re-reserve. |
| LEDG-005 | FRAUD release restores exactly the reserved amount once; repeated verdict changes nothing. |
| LEDG-006 | LEGIT capture never refunds and never double-debits; internal receiver is credited once. |
| LEDG-007 | A capacity-converted HOLD becomes an APPROVE debit, never both a debit and a reservation. |
| LEDG-008 | Credits are applied even when the account is frozen. |
| LEDG-009 | Sum of all customer balances + reserved equals the night’s money supply (no money created/destroyed by internal transfers). |
| LEDG-010 | `balance_after` equals the account’s available balance immediately after the event. |

### 5.9 Holds, capacity, verdicts, freeze (`HOLD-*`, `VERD-*`, `FRZ-*`)

| ID | Case | Expected |
|---|---|---|
| HOLD-001 | `hold_capacity_per_hour = 1`, first HOLD at 22:10 | Final HOLD, consumes the hour’s capacity |
| HOLD-002 | Second HOLD at 22:20 same session | Converted to APPROVE, reason `["HOLD_CAPACITY_EXCEEDED"]`, matched unchanged, amount debited, no capacity consumed |
| HOLD-003 | HOLD at 22:59 and 23:01 | Separate Dhaka hours; each gets capacity |
| HOLD-004 | Capacity after verdict | Resolving a hold does not return capacity in the same hour |
| HOLD-005 | Capacity shared across accounts in one session | Yes (per session + hour) |
| HOLD-006 | Capacity per session, not global | Two sessions each have their own capacity |
| HOLD-007 | Converted hold | Does not consume capacity; subsequent holds still see full capacity |
| HOLD-008 | Capacity boundary exactly equal to config | The Nth hold is final; N+1 converts |
| VERD-001 | FRAUD on open HOLD transfer | Reserved amount released to sender; available restored; no receiver credit; hold closed |
| VERD-002 | LEGIT on open HOLD transfer | Reservation becomes a final debit; available unchanged; internal receiver credited |
| VERD-003 | FRAUD on open HOLD internal transfer | Sender released; receiver not credited |
| VERD-004 | Verdict on APPROVED event | No money effect |
| VERD-005 | Verdict on DECLINED event | No money effect |
| VERD-006 | Verdict on an already resolved hold | No effect the second time |
| VERD-007 | Verdict referring to a future seq | No effect |
| VERD-008 | Verdict referring to a non-money event | No effect |
| VERD-009 | Verdict referring to a lost/given-up event | No money effect; handle gracefully |
| VERD-010 | Verdict ref_seq missing/not found | No money effect; ACK response (non-money event) |
| VERD-011 | FRAUD verdict on a TRANSFER | Marks `counterparty.account_id` as confirmed fraud for later transfers, whatever the transfer decision was |
| VERD-012 | Repeated FRAUD verdict on same payee | Still true; no further money effect |
| VERD-013 | FRAUD on one payee | Other payees unaffected; per session |
| VERD-014 | LEGIT verdict on a transfer | Does not mark confirmed fraud |
| FRZ-001 | Freeze from DECLINE rule | Later money-out → step 2 `ACCOUNT_FROZEN`; incoming credited |
| FRZ-002 | Freeze lasts rest of night | No unfreeze event; after hours, still frozen |
| FRZ-003 | Freeze action repeated? | Only the decline that triggers it has the action; later declines due to freeze have `actions: []` |
| FRZ-004 | Freeze per account | Other accounts in the same session unaffected |
| FRZ-005 | Freeze per session | Same account id in another session unaffected |
| FRZ-006 | A held event later FRAUD | Does not freeze unless the matched rule was a DECLINE with freeze (HOLD rules cannot freeze) |

### 5.10 Session/order/idempotency (`ORD-*`, `IDEM-*`)

| ID | Case | Expected |
|---|---|---|
| ORD-001 | Events arrive in seq order | Responses in order, state updated once |
| ORD-002 | `N+1` arrives before `N`, within `gap_timeout_ms` | Hold `N+1` up to the timeout; when `N` arrives, process both in seq order; both requests get 200 |
| ORD-003 | `N+1` arrives, `N` never arrives | After `gap_timeout_ms`, give up `N`, process `N+1`; request latency stays < 8 s |
| ORD-004 | Late copy of a given-up seq arrives ≥ 4 s later | `409 STALE_SEQ`; no state change |
| ORD-005 | Event with a seq far ahead, several gaps | Buffer/wait per gap; do not process out of order; do not deadlock |
| ORD-006 | Duplicate while the original is still buffered | Do not process twice; return the eventual first response exactly |
| ORD-007 | `SEQ` lower than `next_seq` and not stored | `409 STALE_SEQ` |
| ORD-008 | `SEQ` lower than `next_seq` and stored | Duplicate → cached response, not STALE_SEQ |
| ORD-009 | `SESSION_START` alone, wait for ACK | No other event for that session is processed before the ACK |
| ORD-010 | `SESSION_END` at seq N | ACK; no later events expected; unresolved holds remain as state (no implicit resolution) |
| ORD-011 | `received_at` deliberately out of order | No effect on ordering, facts or decisions |
| ORD-012 | `ts` strictly increasing with seq | Contract data; service must not substitute `received_at` |
| ORD-013 | Gap timeout configurable per session | Use `config.gap_timeout_ms`, not a hard-coded 1500 |
| ORD-014 | Multiple sessions with gaps concurrently | Per-session buffering; one session’s gap does not block another |
| IDEM-001 | Re-send every stored seq at the end of the night | Exact first status + body for each |
| IDEM-002 | Duplicate after `RULES_UPDATE` | Old response, not re-evaluated with the new rules |
| IDEM-003 | Duplicate after later events changed balances | Old `balance_after`, old `facts`, old `actions` |
| IDEM-004 | Duplicate `SESSION_START` | Cached ACK; must not reset/duplicate accounts |
| IDEM-005 | Duplicate of a 422 (failed start/update) | Same 422 |
| IDEM-006 | Duplicate with same seq but different payload (even one field) | `409 PAYLOAD_MISMATCH`; original response/state unchanged |
| IDEM-007 | Duplicate after analyst verdict/freeze/hold capacity | Still exact first response |
| IDEM-008 | Concurrent duplicate deliveries of the same seq | Only one processing; both callers get the same response |
| IDEM-009 | Duplicate of an invalid 400 event | Invalid events are not stored; a repeat is validated again and returns the same 400 (do not treat as cached) |
| IDEM-010 | Byte-level payload equality vs semantic equality | Define “same payload” as JSON-equal (key order/whitespace irrelevant); document the chosen deep-equality rule and test object key reordering |

### 5.11 Validation internals (`VAL-*`)

These are unit-level checks of the validator, duplicated through HTTP in §6.3.

| ID | Input | Expected |
|---|---|---|
| VAL-001 | `type` not in the 15 known types | `400 UNKNOWN_TYPE` |
| VAL-002 | `amount` 0, negative, 1.5, `"100"`, null | `INVALID_FIELD` (null is `MISSING_FIELD`) |
| VAL-003 | `rail` not one of NPSB/BEFTN/RTGS/INTERNAL | `INVALID_FIELD` |
| VAL-004 | `entry_mode` not ONLINE/POS | `INVALID_FIELD` |
| VAL-005 | `verdict` not FRAUD/LEGIT | `INVALID_FIELD` |
| VAL-006 | `segment` not one of the six; `age_band` not one of the five | `INVALID_FIELD` |
| VAL-007 | `success` not boolean | `INVALID_FIELD` |
| VAL-008 | malformed timestamp (`2026-12-10 22:00:00`, missing offset, milliseconds, wrong offset) | `INVALID_FIELD` |
| VAL-009 | required field absent | `MISSING_FIELD` |
| VAL-010 | required field present as null | `MISSING_FIELD` |
| VAL-011 | `memo` absent or null | Valid (optional) |
| VAL-012 | non-object JSON (`[]`, `"x"`, `42`, `null`) | `MALFORMED_JSON` |
| VAL-013 | invalid JSON syntax | `MALFORMED_JSON` |
| VAL-014 | unknown extra keys anywhere | Ignored; event still valid |
| VAL-015 | `seq` non-integer / ≤ 0 (as far as contract) | `INVALID_FIELD` (exploratory; seq is 1…N) |
| VAL-016 | `account_id` not in `config.accounts` on money event | `UNKNOWN_ACCOUNT` |
| VAL-017 | INTERNAL transfer `counterparty.account_id` not in `config.accounts` | `UNKNOWN_ACCOUNT` |
| VAL-018 | non-INTERNAL counterparty `X-…` | Valid |
| VAL-019 | session id never started | `UNKNOWN_SESSION` |
| VAL-020 | first event for a session is not `SESSION_START` | `UNKNOWN_SESSION` |
| VAL-021 | same seq, different payload | `PAYLOAD_MISMATCH` (409) |
| VAL-022 | seq already given up | `STALE_SEQ` (409) |
| VAL-023 | invalid event | No state change, not stored, does not take its seq’s turn |
| VAL-024 | valid event later reuses the invalid event’s seq | Accepted |
| VAL-025 | error body | Exactly `{"error":"<CODE>"}`; status and code both graded |
| VAL-026 | `SESSION_START` with missing config | `MISSING_FIELD` |
| VAL-027 | `RULES_UPDATE` with missing rules | `MISSING_FIELD` |
| VAL-028 | money event missing `account_id` | `MISSING_FIELD` |
| VAL-029 | TRANSFER missing `counterparty.first_seen` key (value may be null) | `MISSING_FIELD` |
| VAL-030 | `customer` block missing a required field | `MISSING_FIELD` |

---

## 6. API / system test plan

### 6.1 Endpoint contract

| ID | Request | Expected |
|---|---|---|
| API-001 | `GET /health` | 200, `{"status":"ok"}`, JSON content type, no auth |
| API-002 | `POST /decide` with a valid `SESSION_START` | 200, ACK body |
| API-003 | `POST /decide` with every valid event type in turn | 200; money → APPROVE/HOLD/DECLINE; non-money → exact ACK |
| API-004 | `POST /decide` invalid JSON | 400 `MALFORMED_JSON` |
| API-005 | `POST /decide` unsupported `type` | 400 `UNKNOWN_TYPE` |
| API-006 | `POST /decide` for unknown session | 400 `UNKNOWN_SESSION` |
| API-007 | `GET /decide` and `POST /health` | 405 or 404 (not part of the contract); service must not crash |
| API-008 | Response always valid JSON | Parse every response; fail on HTML/text/empty |
| API-009 | Cold start | `/health` ready within 90 s; retry loop tolerated |
| API-010 | Per-request latency | Every `/decide` ≤ 8 s, including events held for a gap; record p50/p95/p99 |

### 6.2 HTTP behaviour to assert

| ID | Case | Expected |
|---|---|---|
| HTTP-001 | Valid body | 200 and field-by-field comparison |
| HTTP-002 | Error expected | Correct 400/409/422 and same code |
| HTTP-003 | A 422 on `SESSION_START` | Night continues with config/accounts and no rules (default only) |
| HTTP-004 | A 422 on `RULES_UPDATE` | Previous ruleset stays |
| HTTP-005 | Any 5xx / non-JSON | Test fails (mirrors grader) |
| HTTP-006 | Timeout > 8 s | Test fails; also assert no money effect for a subsequent duplicate/late copy |
| HTTP-007 | Duplicate request | Exact first response, not a re-decision |

### 6.3 HTTP validation catalog (`VAL-HTTP-*`)

Use a dedicated started session for most cases. **Each case carries exactly one defect** (`PS §8.4`). For missing-field cases, delete exactly one required key.

| ID | Request mutation | Expected status + code |
|---|---|---|
| VAL-HTTP-001 | body `not-json{` | 400 `MALFORMED_JSON` |
| VAL-HTTP-002 | body `[]` | 400 `MALFORMED_JSON` |
| VAL-HTTP-003 | body `"x"` | 400 `MALFORMED_JSON` |
| VAL-HTTP-004 | empty body | 400 `MALFORMED_JSON` |
| VAL-HTTP-005 | remove `session_id` | 400 `MISSING_FIELD` |
| VAL-HTTP-006 | `"session_id": null` | 400 `MISSING_FIELD` |
| VAL-HTTP-007 | remove `seq` | 400 `MISSING_FIELD` |
| VAL-HTTP-008 | `"seq": null` | 400 `MISSING_FIELD` |
| VAL-HTTP-009 | remove `type` | 400 `MISSING_FIELD` |
| VAL-HTTP-010 | remove `ts` | 400 `MISSING_FIELD` |
| VAL-HTTP-011 | remove `received_at` | 400 `MISSING_FIELD` |
| VAL-HTTP-012 | TRANSFER without `amount` | 400 `MISSING_FIELD` |
| VAL-HTTP-013 | TRANSFER without `counterparty.first_seen` key | 400 `MISSING_FIELD` |
| VAL-HTTP-014 | SESSION_START without `config` | 400 `MISSING_FIELD` |
| VAL-HTTP-015 | RULES_UPDATE without `rules` | 400 `MISSING_FIELD` |
| VAL-HTTP-016 | LOGIN without `success` | 400 `MISSING_FIELD` |
| VAL-HTTP-017 | CARD_TXN without `card_id` | 400 `MISSING_FIELD` |
| VAL-HTTP-018 | BENEFICIARY_ADD without `beneficiary` | 400 `MISSING_FIELD` |
| VAL-HTTP-019 | `amount: 0` | 400 `INVALID_FIELD` |
| VAL-HTTP-020 | `amount: -5` | 400 `INVALID_FIELD` |
| VAL-HTTP-021 | `amount: 1.5` | 400 `INVALID_FIELD` |
| VAL-HTTP-022 | `amount: "100"` | 400 `INVALID_FIELD` |
| VAL-HTTP-023 | `rail: "SWIFT"` | 400 `INVALID_FIELD` |
| VAL-HTTP-024 | `ts: "2026-12-10 23:20:00"` | 400 `INVALID_FIELD` |
| VAL-HTTP-025 | `ts: "2026-12-10T23:20:00.123+06:00"` | 400 `INVALID_FIELD` |
| VAL-HTTP-026 | `entry_mode: "ATM"` | 400 `INVALID_FIELD` |
| VAL-HTTP-027 | `verdict: "BAD"` | 400 `INVALID_FIELD` |
| VAL-HTTP-028 | `success: "false"` | 400 `INVALID_FIELD` |
| VAL-HTTP-029 | `segment: "VIP"` | 400 `INVALID_FIELD` |
| VAL-HTTP-030 | `age_band: "70+"` | 400 `INVALID_FIELD` |
| VAL-HTTP-031 | `type: "REFUND"` | 400 `UNKNOWN_TYPE` |
| VAL-HTTP-032 | valid event, unknown `session_id` | 400 `UNKNOWN_SESSION` |
| VAL-HTTP-033 | money event, `account_id: "A-999"` | 400 `UNKNOWN_ACCOUNT` |
| VAL-HTTP-034 | INTERNAL transfer, `counterparty.account_id: "A-999"` | 400 `UNKNOWN_ACCOUNT` |
| VAL-HTTP-035 | re-send stored seq with `amount + 1` | 409 `PAYLOAD_MISMATCH` |
| VAL-HTTP-036 | send a seq after it was given up | 409 `STALE_SEQ` |
| VAL-HTTP-037 | valid event with `memo: null` | 200 (memo optional) |
| VAL-HTTP-038 | valid event with `memo` absent | 200 |
| VAL-HTTP-039 | valid event with unknown extra `{"x":1}` | 200; ignored |
| VAL-HTTP-040 | duplicate of a valid event after rules change | 200; cached body |
| VAL-HTTP-041 | duplicate of failed start/update | 422 `COMPILATION_FAILED` again |
| VAL-HTTP-042 | invalid event followed by a valid event on the same seq | 400 then 200; state only from valid |
| VAL-HTTP-043 | huge amount > 2^31 | accepted or `INSUFFICIENT_FUNDS`; never overflow/500 |
| VAL-HTTP-044 | `account_id` not belonging to the customer | Out of contract; exploratory only (do not gate) |

### 6.4 Response-shape tests

| ID | Case | Expected |
|---|---|---|
| RESP-001 | Money-out reached engine | `balance_after` integer; `facts` object; `explanation` present |
| RESP-002 | Money-in | `balance_after` integer; no rules; `facts` absent/`{}`; reason `["NONE"]` |
| RESP-003 | Frozen/insufficient | `balance_after` unchanged; `matched_rules: []`; `actions: []`; no facts |
| RESP-004 | Non-money event | Exact ACK body; no `balance_after` (or null) |
| RESP-005 | Freeze | `actions` has exactly one FREEZE object with the event account |
| RESP-006 | Hold capacity | `reason_codes == ["HOLD_CAPACITY_EXCEEDED"]`; decision APPROVE; matched preserved |
| RESP-007 | Enum casing | Upper case, underscore; no aliases |
| RESP-008 | `reason_codes` order | Assert order for multi-match cases per AMB-01 |
| RESP-009 | `facts` null vs omitted | Missing value is JSON null; engine-not-reached may omit/{} |
| RESP-010 | No `event.*` echo | Facts keys never start with `event.` |

---

## 7. End-to-end test plan

### 7.1 Harness

`tests/e2e/replay_night.py` is included. It:

1. waits for `/health` (up to 90 s),
2. reads a recorded night JSON,
3. sends `wave:"seq"` deliveries one at a time,
4. sends each `wave:"ooo"` block concurrently/with ≤100 ms stagger in the recorded `order`,
5. compares status/body field by field,
6. optionally re-sends duplicates and asserts the exact first answer,
7. fails on any response taking > 8 s.

Commands:

```bash
# Night 0, exact golden
python tests/e2e/replay_night.py --base-url http://localhost:8000

# Night 0 plus idempotency for every stored seq
python tests/e2e/replay_night.py --base-url http://localhost:8000 --duplicate-seqs all

# Only the money event and the session start
python tests/e2e/replay_night.py --base-url http://localhost:8000 --duplicate-seqs 1,6

# Deployed smoke before lock
python tests/e2e/replay_night.py --base-url https://<deployed-host> --duplicate-seqs 1,5,6 --verbose
```

Synthetic nights use the same recorder format (a `deliveries` array with `event`, `status`, `body`, `wave`), so the harness doubles as the E2E runner for every scenario below. A separate `pytest` wrapper can call the same functions.

### 7.2 E2E-001 — Night 0 exact replay (must pass 7/7)

Precondition: fresh service state (no prior `S-014`).  
Steps: run the harness with the N0 file and no duplicate pass, then with `--duplicate-seqs all`.

Assertions:

- seq 1 `SESSION_START` ACK before anything else is sent.
- ooo block: seq 4 is sent before seq 3, ≤100 ms; both ACK; seq 3 is processed before seq 4 in history.
- seq 5 `RULES_UPDATE` ACK; R-2 now live.
- seq 6 TRANSFER: `HOLD`, `["ACCOUNT_TAKEOVER"]`, `["R-ATO-03"]`, `actions: []`, `balance_after: 65000`, facts exactly the four values.
- seq 7 ACK.
- Duplicate pass: every stored response repeats exactly.
- Record the end-to-end duration and each request’s latency; all < 8 s.

### 7.3 E2E-002 — Idempotency under change

| Step | Expected |
|---|---|
| Process seq 1..N normally | Responses stored |
| `RULES_UPDATE` mid-night, then re-send an earlier money seq | Old decision/reason/facts/balance, not re-evaluated |
| Re-send `SESSION_START` | Cached ACK; no state reset |
| Re-send failed update/start | Same 422 |
| Re-send with one field changed | `409 PAYLOAD_MISMATCH`; original state untouched |
| Concurrent duplicates of the same seq | Same answer to all callers; money effect once |

### 7.4 E2E-003 — Out-of-order waves

For a generated night with several ooo blocks:

1. Run the night in canonical seq order → baseline responses.
2. Run the same events with each block permuted (including reverse) at ≤100 ms stagger → per-seq responses identical to baseline.
3. Assert no response is lost/duplicated and state (balances) matches.
4. Include a block where the first-sent seq is the money event reading features produced by later-in-block events; buffering must produce the same facts.

### 7.5 E2E-004 — Gap timeout, dropped events, late copies

Use a night with `gap_timeout_ms` (real 1500 ms in one test, shortened in the rest).

| Case | Steps | Expected |
|---|---|---|
| Gap filled | Start; send seq 3 while seq 2 is withheld; send seq 2 after ~500 ms | Both 200; seq 2 processed first; state as ordered |
| Gap expired | Start; withhold seq 2; send seq 3; wait > gap timeout | seq 3 processed after ~gap timeout; request < 8 s |
| Late copy | Send seq 2 at least 4 s after seq 3 was answered | `409 STALE_SEQ`; no state change |
| Late copy duplicate? | Re-send the given-up seq twice | Both `409 STALE_SEQ` (it was never stored) |
| End gap | Withhold the penultimate seq; send SESSION_END | Wait gap, give up, process END |
| Multiple gaps | Withhold two seqs; later seqs arrive | Each gap resolved in order; no deadlock; all < 8 s |
| Concurrent sessions | Two sessions each with gaps | Independent; one does not block the other |

### 7.6 E2E-005 — Concurrency and rush hour

| ID | Case | Expected |
|---|---|---|
| CONC-001 | 10 sessions started; send their events interleaved with a 30-worker pool | Every per-seq response equals the single-session baseline; no cross-session state |
| CONC-002 | 30 simultaneous requests across sessions | All complete < 8 s; no 5xx; no lost/duplicated state |
| CONC-003 | Same account, many money-outs in one session, delivered in seq order but concurrently buffered | Processing is serialized by seq; available never negative; approved+held total ≤ opening + credits |
| CONC-004 | Concurrent duplicate + original of the same seq | One money effect; identical answers |
| CONC-005 | Concurrent freezes/verdicts vs transfers | Freeze applies to later-seq events only; no race changes earlier answers |
| CONC-006 | Burst repeat 10× | Stable latency, no memory/state leak (state size proportional to processed events) |

### 7.7 E2E-006 — Account-takeover / freeze / ledger night

Ruleset: decline+freeze when SIM swap ≤60 m, new payee, and (amount ≥ 50000 or `f.out_count_10m` ≥ 1); plus a HOLD rule when `f.failed_logins_45m` ≥ 2 and SIM swap ≤60 m.

| seq | Event | Expected |
|---|---|---|
| 1 | SESSION_START, A-1 balance 80000 | ACK |
| 2 | LOGIN fail | ACK |
| 3 | LOGIN fail | ACK |
| 4 | SIM_SWAP | ACK |
| 5 | RULES_UPDATE R-2 | ACK |
| 6 | TRANSFER 15000 new payee X-1 | HOLD by ATO-03; balance 65000; facts 15/true/0/2 |
| 7 | TRANSFER 50000 new payee X-2 | DECLINE + FREEZE (ATO-02); balance 65000 |
| 8 | SALARY_CREDIT 20000 into frozen A-1 | APPROVE, credit; balance 85000 |
| 9 | MFS_CASHOUT 1000 | DECLINE `ACCOUNT_FROZEN`; balance 85000; no facts/matched |
| 10 | duplicate seq 7 | Exactly the seq-7 DECLINE+FREEZE response, not `ACCOUNT_FROZEN` |

Also assert: freeze action shape; frozen account persists; ledger invariants from §5.8; `saved` computation (fraud stopped 50000, legitimate stopped 0 → saved positive) for the consequence metric.

### 7.8 E2E-007 — Mule chain / payee features

Build transfers from three different accounts to one payee X-9 within 60 minutes.

| Rule under test | Assertion |
|---|---|
| `f.senders_to_cp_60m ≥ 3` (current counts) | 3rd sender matches (current included); 2nd does not |
| `f.payers_60m ≥ 3` (current excluded) | 3rd sender does not match; 4th does |
| `f.cp_senders_30m` | 30-minute boundary and distinct-account count |
| `f.senders_15m` | 15-minute boundary, current included |
| `f.out_new_sum_90m ≥ X` | Only transfers to payees with `first_seen: null` sum; known payee excluded |
| `f.cust_amt_60m` | TRANSFERs + LOGINs of same customer; LOGIN adds no amount |
| `counterparty.confirmed_fraud` | After a FRAUD verdict on any transfer to X-9, later transfer to X-9 has `true` and matches |

Check every response’s `facts` includes exactly the facts read by enabled rules, with hand-computed values.

### 7.9 E2E-008 — Card testing

| Case | Expected |
|---|---|
| Three small card payments (≤100) on C-1 within 10 m | `f.small_card_10m` = 2 on the 3rd (current excluded); 4th sees 3 |
| Rule `f.small_card_10m ≥ 3` | Matches on the 4th, DECLINE `CARD_TESTING` |
| Same amounts on a different card | Not counted |
| Payment at exactly t−10 m | Counted (window inclusive) |
| Payment at t−10 m−1 s | Not counted |
| `f.card_count_10m`, `f.card_cnt_5m`, `f.card_txn_15m` | Counts exclude current; assert values |
| `f.card_max_120m` | Current counts; max includes current amount |
| `f.card_max_30m` | Current excluded |
| Amount 101 | Not “small” |
| `f.small_card_10m` empty | 0, not missing |

### 7.10 E2E-009 — Dormant reactivation and social-engineering scam

Customers: one dormant (account_age_days 2000, last_active_days 400), one elderly (segment ELDERLY), `avg_monthly_out` 30000 and 0.

| Rule | Assertion |
|---|---|
| `account_age_days ≥ 365` and `last_active_days ≥ 90` | HOLD/DECLINE `DORMANT_REACTIVATION` only for the dormant customer |
| `txn.amount_pct_of_monthly_avg` | Hand-compute floor values (e.g. 15000/30000 → 50); avg 0 uses max(1) |
| `txn.geo_is_home` | Geo equal to `home_geo` vs different city |
| `txn.hour` | 22 vs 00 boundary |
| `counterparty.is_new` / `first_seen_days` | Known vs never-paid payee |
| `counterparty.mins_since_beneficiary_add` | Add payee, transfer 10 m later vs 11 m later; missing when never added |
| `f.mins_since_out`, `f.out_count_*`, `f.out_sum_*` | Verify windows around the dormant transfer |

### 7.11 E2E-010 — Holds, capacity, analyst verdicts, internal transfers

Config: `hold_capacity_per_hour: 1`; A-1 50000, A-2 0; rule HOLD all transfers of 10000.

| seq | Event | Expected |
|---|---|---|
| 1 | SESSION_START | ACK |
| 2 | INTERNAL transfer A-1→A-2, 10000, 22:10 | HOLD; A-1 available 40000; A-2 still 0 |
| 3 | INTERNAL transfer A-1→A-2, 10000, 22:20 | Capacity used → APPROVE `HOLD_CAPACITY_EXCEEDED`; A-1 30000; A-2 credited 10000 |
| 4 | ANALYST_VERDICT ref seq 2 LEGIT | Capture 10000; A-1 stays 30000; A-2 credited +10000 (total 20000) |
| 5 | ANALYST_VERDICT ref seq 2 FRAUD (repeat) | No further money effect; A-1/A-2 unchanged |
| 6 | INTERNAL transfer 10000, 22:30 | Capacity still used → APPROVE capacity-exceeded |
| 7 | INTERNAL transfer 10000, 23:01 | New hour → HOLD (capacity reset) |
| 8 | ANALYST_VERDICT ref seq 7 FRAUD | Release 10000; A-1 restored; A-2 not credited |
| 9 | ANALYST_VERDICT ref seq 7 LEGIT (repeat) | No effect |

Separate sub-case: FRAUD on a held internal transfer → sender released, receiver never credited.  
Separate sub-case: FRAUD verdict on an APPROVED/DECLINED transfer → no money effect but marks payee confirmed fraud.

### 7.12 E2E-011 — Freeze and ledger edge cases

| Case | Expected |
|---|---|
| Freeze via rule | Later money-out DECLINE `ACCOUNT_FROZEN`; incoming credits |
| Freeze + internal transfer out | Declined at step 2 before any receiver credit |
| Duplicate of the freezing decline | Cached, same action |
| Freeze + later duplicate money-out | Cached original, not `ACCOUNT_FROZEN` |
| Two accounts, one frozen | Other account unaffected |
| Money-in to frozen account | APPROVE, balance_after reflects credit |
| Ledger invariant after every event | `LEDG-001` holds |

### 7.13 E2E-012 — Isolation

| ID | Case | Expected |
|---|---|---|
| ISO-001 | Two sessions use the same `account_id`, `customer.id`, `seq` numbers and device ids | Independent balances, rules, holds, freezes, counters, duplicate cache |
| ISO-002 | Session A freezes A-1; session B uses A-1 | B unaffected |
| ISO-003 | Session A gets FRAUD verdict on payee X-9; session B transfers to X-9 | B’s `counterparty.confirmed_fraud` is false |
| ISO-004 | Session A exhausts hold capacity; session B holds | B has its own capacity |
| ISO-005 | Same feature name, different history in A and B | Different facts, correct per session |
| ISO-006 | Session A ends; B continues | No shared state/cleanup affects B |
| ISO-007 | Completed session id reused | Must be treated as a fresh unknown/session-start flow according to contract; never leak old state (exploratory—grader uses new ids) |

### 7.14 E2E-013 — Determinism and order invariance

| ID | Case | Expected |
|---|---|---|
| DET-001 | Run the same recorded night twice against fresh sessions (rewrite session_id) | Identical per-seq status/body |
| DET-002 | Same events, different `received_at` values | Identical answers |
| DET-003 | Same events, permuted within ooo blocks | Identical per-seq answers |
| DET-004 | Same events, different concurrent sessions interleaved | Identical to isolated run |
| DET-005 | Repeated full replay against same deployed service | No drift, no state accumulation, stable latency |

### 7.15 E2E-014 — Reliability / readiness

| ID | Case | Expected |
|---|---|---|
| REL-001 | Cold start on free hosting | `/health` 200 within 90 s; replay proceeds |
| REL-002 | Service restart between nights | New sessions work; no required persistence across nights |
| REL-003 | 48-hour uptime (monitor) | External uptime monitor hits `/health` every minute; alert on 2 consecutive failures |
| REL-004 | 30-request burst | No 5xx, all < 8 s |
| REL-005 | Slow event held for gap | Request returns within 8 s, including the wait |
| REL-006 | Malformed flood | Invalid requests do not crash the process or corrupt session state |

---

## 8. Scoring traceability

Every graded field belongs to one dimension (PS §11). Map tests so coverage is visible.

| Dimension (marks) | What it grades | Primary tests |
|---|---|---|
| Facts & features (18) | Every `facts` key/value | BIN-001…008, FEAT-001…018, FACT-001…010, E2E-006…010 |
| Rule engine (14) | decision, reason_codes, matched_rules | RC-001…112, OP, MIS, EVAL, E2E-006…011 |
| Concurrency (12) | correctness under simultaneous nights/requests | CONC-001…006, E2E-005, ISO |
| Out-of-order handling (12) | correct order with late/duplicate/dropped events | ORD-001…014, E2E-003, E2E-004 |
| Consequences / Taka (12) | fraud stopped vs legitimate stopped | E2E-006…011 + saved metric |
| Ledger (10) | balance_after and money effects | PIPE, LEDG, E2E-010/011 |
| Idempotency (9) | duplicate = exact first answer | IDEM-001…010, E2E-002 |
| Validation (7) | status + error code on invalid events | VAL-001…044, API-004…007 |
| Isolation (6) | no state leak between sessions | ORD-014, E2E-012, ISO-001…007 |

### 8.1 Taka-saved metric tests

The API does not return `saved`; compute it in the harness from labelled expected outcomes.

`Saved = fraud_amount_held_or_declined − 1.5 × legitimate_amount_held_or_declined` (PS §11.1).

| ID | Case | Expected |
|---|---|---|
| TAKA-001 | Only fraud is declined, no legit stopped | positive saved |
| TAKA-002 | Only legit is held | negative saved (1.5× penalty) |
| TAKA-003 | Official rules applied exactly | score 1.0 relative to correct reference |
| TAKA-004 | Decline-everything strategy | score 0 (penalized legitimate stops) |
| TAKA-005 | Mixed | hand-computed exact value |
| TAKA-006 | No fraud in night | metric not applicable; check decisions/ledger only |

For N0: the held 15000 transfer is the legitimate stop that produces `saved_reference = -22500` (`−1.5 × 15000`); this is informational, not an API assertion.

---

## 9. Suggested automation layout and commands

```
tests/
  TEST_PLAN.md
  README.md
  conftest.py
  fixtures/...
  cases/
    rule_compilation_cases.json
    api_validation_cases.json        # optional encoding of §6.3
  unit/
    test_rule_compiler.py            # RC-*, CMP-*
    test_operators.py                # OP-*, MIS-*
    test_evaluator.py                # EVAL-*
    test_facts_builtin.py            # FACT-*, BIN-*
    test_features.py                 # FEAT-* (parametrized over Appendix B)
    test_pipeline.py                 # PIPE-*, LEDG-*
    test_holds_verdicts_freeze.py    # HOLD-*, VERD-*, FRZ-*
    test_ordering_idempotency.py     # ORD-*, IDEM-*
  api/
    test_contract.py                 # API-*, RESP-*
    test_validation.py               # VAL-HTTP-*
  e2e/
    replay_night.py                  # included
    test_night0.py                   # E2E-001
    test_scenarios.py                # E2E-006…011
    test_concurrency_isolation.py    # E2E-005, E2E-012
  reports/
```

Commands:

```bash
# Fast inner loop
pytest tests/unit -q
pytest tests/api -q

# Local E2E (start the app on :8000 first)
pytest tests/e2e -q --base-url http://localhost:8000

# Golden night + idempotency
python tests/e2e/replay_night.py --base-url http://localhost:8000 --duplicate-seqs all

# Deployed smoke (run after every deploy and at 21:50)
python tests/e2e/replay_night.py --base-url "$BASE_URL" --duplicate-seqs all --verbose
```

CI pipeline order: lint/type → unit → API in-process → E2E Night 0 on local server → synthetic scenario nights → deployed smoke (manual gate before submission).

---

## 10. Execution order for the build window (6:00–10:00 PM)

| Time | Work | Gate |
|---|---|---|
| 18:00–18:20 | App skeleton; `/health` + `/decide` echo; fixture loader; `assert_response` helper | API-001/002, G1 |
| 18:20–19:00 | Rule compiler RC-001…020; operator/missing tests; AST fixtures | G4 |
| 19:00–19:40 | Built-ins + every feature in Appendix B; facts echo | G5 |
| 19:40–20:20 | Pipeline, ledger, holds, verdicts, freeze | G6 |
| 20:20–20:50 | Validation catalog; 400/409/422 paths | G3 |
| 20:50–21:15 | Ordering, gap, idempotency; Night 0 replay | G2, G7, G8 |
| 21:15–21:40 | Concurrency, isolation, determinism, synthetic scenario nights | G9–G11 |
| 21:40–21:55 | Deploy; run deployed smoke + Night 0 + duplicate pass | G12 |
| 21:55–22:00 | Freeze code/repo, screenshot results, submit base URL + repo + video | submission |

If time is short: G1 → G6 → G2 → G8 → G7 → G3 → G4 → G5 → G9–G11. Never ship with a failing ledger or idempotency gate.

---

## 11. Risks / ambiguities to resolve early (`AMB-*`)

The spec is precise but a few interactions are not spelled out in one sentence. Capture the chosen reading in code and add a regression test; do not silently diverge.

| ID | Ambiguity | Default reading for tests |
|---|---|---|
| AMB-01 | Multiple non-stop rules match: which decision/reason wins? | Assume last matching rule’s decision wins; `matched_rules` lists all matches in evaluation order; `reason_codes` follows matched rules in order. Confirm before asserting exact arrays. |
| AMB-02 | Facts for enabled rules after a `stop` match | Literal PS §8.2: echo facts read by every **enabled** rule of the live ruleset, even if evaluation stopped earlier. Flag if reference differs. |
| AMB-03 | Hold capacity scope | Per session, per Dhaka hour of the held event’s `ts`; shared across accounts in that session; never returns. |
| AMB-04 | Duplicate vs stale precedence | Stored seq → cached response (duplicate); un-stored seq already passed → `STALE_SEQ`. |
| AMB-05 | Gap timer start | Start when a later seq arrives and the missing seq has not been seen; wait `config.gap_timeout_ms`; then give up. A request may be held up to that timeout but < 8 s. |
| AMB-06 | Capacity conversion + freeze | Steps run 5 then 6; if capacity turns HOLD into APPROVE, final decision is not DECLINE, so no freeze action. |
| AMB-07 | Internal transfer held → LEGIT/FRAUD | LEGIT captures sender debit and credits receiver; FRAUD releases sender and never credits receiver. |
| AMB-08 | `reason_codes` duplication | If two matched rules share a reason, define whether duplicates are kept. Test once; align with reference. |
| AMB-09 | `first_seen_days` calendar | Count calendar dates in Asia/Dhaka, not 24-hour periods. |
| AMB-10 | Numbers | Whole numbers only; may exceed 32 bits; floor for percentage; `max(1, avg_monthly_out)`. |
| AMB-11 | Undefined keyword | Compiles and evaluates as missing; facts may be null or omitted. Never 422 for an undefined term. |
| AMB-12 | Duplicate of 400/422 | 400 invalid events are not stored, so repeat validation; 422 is stored per seq and repeats the same 422. |
| AMB-13 | Timestamp strictness | Exactly `YYYY-MM-DDTHH:MM:SS+06:00`, whole seconds; anything else `INVALID_FIELD`. |
| AMB-14 | SESSION_END with unresolved holds | No implicit resolution; holds remain reserved for the night’s ledger. |
| AMB-15 | `enabled:false` facts | Not read, not echoed, no outcome. |
| AMB-16 | Response on held/late event | Request must still return within 8 s; gap wait is included. |

**How to resolve:** for each ambiguity, write a tiny two-event unit test asserting the default reading; mark it `xfail(strict=True)` or `skip` until the official reference/expected answer confirms it. Re-check against hidden-night behavior only through the official grader, never by guessing from N0 alone.

---

## Appendix A — Night 0 delivery map

| Send order | seq | type | wave/block | Expected status | Expected decision |
|---|---|---|---|---|---|
| 1 | 1 | SESSION_START | seq | 200 | ACK |
| 2 | 2 | LOGIN | seq | 200 | ACK |
| 3 | 4 | SIM_SWAP | ooo/0 (order 4,3) | 200 | ACK |
| 4 | 3 | LOGIN | ooo/0 | 200 | ACK |
| 5 | 5 | RULES_UPDATE | seq | 200 | ACK |
| 6 | 6 | TRANSFER | seq | 200 | HOLD |
| 7 | 7 | SESSION_END | seq | 200 | ACK |

> The delivery array in the JSON is sorted by seq inside the ooo block; the `waves[0].order` array controls the actual send order (4 then 3). A harness that ignores `waves` still gets ACKs in N0, but it does **not** test out-of-order handling. The included harness honors `waves`.

## Appendix B — Keyword coverage checklist

- [ ] Event-type keywords: LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, SALARY_CREDIT, REMITTANCE_IN, ANALYST_VERDICT.
- [ ] Event fields: `event.type`, `event.amount`, `event.account_id`, `event.customer.{id,segment,age_band,account_age_days,last_active_days,avg_monthly_out,home_geo}`, `event.geo`, `event.device_id`, `event.rail`, `event.memo`, `event.counterparty.{account_id,bank,name,first_seen}`, `event.agent_id`, `event.card_id`, `event.merchant.{id,category,country}`, `event.entry_mode`, `event.biller_category`, `event.source`, `event.source_country`, `event.success`, `event.old_device_id`, `event.new_device_id`, `event.method`, `event.beneficiary.{account_id,bank,name}`, `event.ref_seq`, `event.verdict`.
- [ ] Built-ins: `account.balance`, `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`, `counterparty.is_new`, `counterparty.first_seen_days`, `counterparty.confirmed_fraud`, `counterparty.mins_since_beneficiary_add`.
- [ ] Features: all 40 rows in §5.7.
- [ ] Outcome words: APPROVE/HOLD/DECLINE, five fraud reasons + NONE, freeze, stop/continue.
- [ ] Operators: eq, neq, gt, gte, lt, lte, in, not_in, contains_any, is_missing.
- [ ] Condition forms: leaf, all, any, not, empty groups, nesting ≤5.
- [ ] Response fields: decision, reason_codes, matched_rules, actions, balance_after, facts, explanation.
- [ ] Error codes: MALFORMED_JSON, MISSING_FIELD, INVALID_FIELD, UNKNOWN_TYPE, UNKNOWN_SESSION, UNKNOWN_ACCOUNT, PAYLOAD_MISMATCH, STALE_SEQ, COMPILATION_FAILED.
- [ ] Session lifecycle: START alone → ACK, seq order, gap, stale, duplicate, END.
- [ ] Money: SALARY_CREDIT, REMITTANCE_IN, TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY, INTERNAL transfer.
- [ ] Hold states: HOLD, capacity-converted APPROVE, FRAUD release, LEGIT capture, repeated verdict.
- [ ] Freeze: set, persist, block out, allow in, per account/session.
- [ ] Per-session isolation of every one of the above.

## Appendix C — Test case template

```
ID:            E2E-XXX
Title:
Level:         Unit | API | E2E | Reliability
Priority:      P0 (blocks ship) | P1 | P2
Dimension:     Facts | Rules | Concurrency | OOO | Taka | Ledger | Idempotency | Validation | Isolation
Spec refs:     PS §…, RL §…, N0 delivery …
Preconditions: fresh session, config/rules, accounts, history
Steps:         ordered HTTP requests (with wave/timing)
Expected:      status, decision, reason_codes, matched_rules, actions, balance_after, facts (exact)
Invariants:    ledger, isolation, idempotency
Cleanup:       discard session id
Notes/AMB:     open questions
```

---

**Plan status:** ready to implement. Immediate next artifacts: (1) encode the `VAL-HTTP-*` table as `tests/cases/api_validation_cases.json`, (2) implement the shared `assert_response` oracle, (3) add a synthetic-night recorder so every E2E scenario uses the same replay harness.
