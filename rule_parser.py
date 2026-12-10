"""
Deterministic parser: the desk's spoken English (Rule Language 1.7) -> compiled rule JSON.

Design rule: NEVER guess.  Every word of the text must be accounted for (a keyword, a number,
a connector, or a known glue word).  Anything else raises Bail, and the caller falls back to the LLM.

    parse_rule(text) -> {"when": cond, "then": {...}, "stop": bool}   or raises Bail
"""
import re
from typing import Any, Callable, Optional


class Bail(Exception):
    pass


NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9}
ENUM_WORDS = {
    "npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL",
    "online": "ONLINE", "pos": "POS",
    "student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS", "elderly": "ELDERLY",
    "general": "GENERAL", "expat family": "EXPAT_FAMILY", "expat_family": "EXPAT_FAMILY",
    "18-25": "18-25", "26-35": "26-35", "36-45": "36-45", "46-59": "46-59", "60+": "60+",
}
EVT = {"transfer": "TRANSFER", "mfs cash-out": "MFS_CASHOUT", "card payment": "CARD_TXN",
       "bill payment": "BILL_PAY", "login": "LOGIN", "sim swap": "SIM_SWAP",
       "device change": "DEVICE_CHANGE", "password reset": "PASSWORD_RESET",
       "beneficiary add": "BENEFICIARY_ADD", "salary credit": "SALARY_CREDIT",
       "incoming remittance": "REMITTANCE_IN", "analyst verdict": "ANALYST_VERDICT"}
REASON = {"account takeover": "ACCOUNT_TAKEOVER", "mule activity": "MULE_ACTIVITY",
          "social engineering scam": "SOCIAL_ENGINEERING_SCAM", "card testing": "CARD_TESTING",
          "dormant reactivation": "DORMANT_REACTIVATION"}

GLUE = set("""the a an this that these those it its their they them he she customer customers account accounts
has have had having already is are was were be been of from same by to on with number count times time taka minutes
minute ago before event one in for who which whose at as so also now there then if when ones
qualifies date""".split())

# --------------------------------------------------------------------------
# 1. normalisation
# --------------------------------------------------------------------------
ELEM = (r"(?:__q\d+__|true|false|null|npsb|beftn|rtgs|internal|online|pos|student|salaried|business|"
        r"elderly|general|expat[ _]family|\d\d-\d\d|60\+|60 ormore|-?\d+)")
LISTBODY = ELEM + r"(?:\s*,\s*(?:(?:and|or)\s+)?" + ELEM + r"|\s+(?:and|or)\s+" + ELEM + r")*"
LIST_RE = re.compile(
    r"(?P<op>is one of(?: these)?|is none of(?: these)?|contains any of these\s*,?\s*ignoring case|"
    r"contains any of(?: these)?)\s*:?\s*"
    r"(?:(?P<body>" + LISTBODY + r")|(?P<empty>an empty list(?: of \w+)?(?:\s*,\s*which is (?:never|always) true)?))")


def _conv_elem(e: str, Q: list) -> Any:
    if e.startswith("__q"):
        return Q[int(e[3:-2])]
    if e in ("true", "false"):
        return e == "true"
    if e == "null":
        return None
    if re.fullmatch(r"-?\d+", e):
        return int(e)
    if e == "60 ormore":
        return "60+"
    return ENUM_WORDS.get(e.replace("_", " "), ENUM_WORDS.get(e, e.upper()))


def normalise(text: str):
    t = text
    Q: list[str] = []

    def q(m):
        Q.append(m.group(1).replace('\\"', '"').replace("\\\\", "\\"))
        return f" __q{len(Q) - 1}__ "

    t = re.sub(r'"((?:[^"\\]|\\.)*)"', q, t)
    t = re.sub(r'“([^”]*)”', q, t)
    t = t.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\b(?:don't|do not)\b", "dont", t)
    t = re.sub(r"'s\b", "", t)
    t = t.replace("'", "")
    # ``or`` is normally a condition connector, but this exact phrase is
    # part of the is_missing operator and must remain inside one leaf.
    t = re.sub(r"\bmissing\s+or\s+null\b", "missing_or_null", t)
    t = re.sub(r"\ball of an empty list of conditions(?: are met)?, which is always true\b", "empty_all", t)
    t = re.sub(r"\b(?:any one of|any of) an empty list of conditions, which is never true\b", "empty_any", t)
    t = re.sub(r"\bonce (?:that|it|this) matches\b", " ", t)
    t = re.sub(r"\bor more\b", "ormore", t)
    t = re.sub(r"\bor less\b", "orless", t)
    t = re.sub(r"\bequals\b", "is equal to", t)
    t = re.sub(r",?\s*(?:and )?(?:the current event|this one) also counts(?: if it qualifies)?\b,?", " including this one ", t)
    # Bind inclusive-window modifiers to the feature before splitting condition lists.
    t = re.sub(r",?\s*(?:and )?(?:including|counting) (?:this|the current) (?:one|event|payment|transaction|transfer)\b(?: if it qualifies)?,?", " including this one ", t)
    L: list = []

    def lst(m):
        op = m.group("op")
        op = "in" if op.startswith("is one") else "not_in" if op.startswith("is none") else "contains_any"
        items = [] if m.group("empty") else [_conv_elem(e, Q) for e in re.findall(ELEM, m.group("body"))]
        L.append((op, items))
        return f" list{len(L) - 1} "

    t = LIST_RE.sub(lst, t)
    t = re.sub(r"\(?\s*(?:an?\s+)?transfers?\s*,\s*(?:an?\s+)?mfs cash-outs?\s*,\s*(?:an?\s+)?card payments?\s*,?\s*"
               r"(?:or|and)\s+(?:an?\s+)?bill payments?\s*\)?", " out4 ", t)
    t = re.sub(r"\btransfers?\s+or\s+mfs cash-outs?\b", " trormfs ", t)
    t = re.sub(r"\b(?:logins?\s+or\s+transfers?|transfers?\s+or\s+logins?)\b", " trorlogin ", t)
    t = t.replace("(", " ").replace(")", " ")
    t = re.sub(r"\s+", " ", t).strip()
    return t, Q, L


# --------------------------------------------------------------------------
# 2. outcome
# --------------------------------------------------------------------------
DEC_RE = re.compile(r"\b(approve|hold|decline) it\b(?: for the analysts)?")
REASON_RE = re.compile(r"\bas (?:an? )?(account takeover|mule activity|social engineering scam|card testing|"
                       r"dormant reactivation)\b|\bwith no fraud reason\b")
FREEZE_RE = re.compile(r"(?:[,;]\s*)?(?:and\s+)?freeze the account")
STOP_RE = re.compile(r"(?:[,;]\s*)?(?:and\s+)?(?:then\s+)?dont check any further rules")
CONT_RE = re.compile(r"(?:[,;]\s*)?(?:and\s+)?(?:then\s+)?keep checking the rest")
MARK = " ¶ "


def extract_outcome(t: str):
    def one(rx, s):
        ms = list(rx.finditer(s))
        if len(ms) != 1:
            raise Bail(f"outcome phrase count {len(ms)} for {rx.pattern[:30]}")
        return ms[0]

    m = one(STOP_RE, t) if STOP_RE.search(t) else None
    c = CONT_RE.search(t)
    if bool(m) == bool(c):
        raise Bail("stop/continue not said exactly once")
    stop = bool(m)
    t = (STOP_RE if m else CONT_RE).sub(MARK, t, count=1)
    freeze = bool(FREEZE_RE.search(t))
    if freeze:
        if len(FREEZE_RE.findall(t)) != 1:
            raise Bail("freeze twice")
        t = FREEZE_RE.sub(MARK, t, count=1)
    mr = one(REASON_RE, t)
    reason = "NONE" if mr.group(0).startswith("with no") else REASON[mr.group(1)]
    t = t[:mr.start()] + MARK + t[mr.end():]
    md = one(DEC_RE, t)
    decision = {"approve": "APPROVE", "hold": "HOLD", "decline": "DECLINE"}[md.group(1)]
    t = t[:md.start()] + MARK + t[md.end():]
    if freeze and decision != "DECLINE":
        raise Bail("freeze on non-decline")
    segs = [s for s in t.split("¶") if re.search(r"[a-z0-9_]", s.replace("then", "").replace("if", ""))]
    if len(segs) != 1:
        raise Bail("condition not in one piece")
    return segs[0], {"decision": decision, "reason": reason, "freeze": freeze}, stop


# --------------------------------------------------------------------------
# 3. condition structure
# --------------------------------------------------------------------------
CONN = re.compile(
    r"(?P<not>it is not the case that)"
    r"|(?P<fill>on top of (?:both of )?(?:those|that|these)(?: both)?|in addition(?: to (?:that|those))?|as well as that|\balso\b)"
    r"|(?P<allof>all of (?:these|the following)\s*:?)"
    r"|(?P<anyof>(?:any one of (?:these|the following)|any of these)(?: is true)?\s*:?)"
    r"|(?P<emptyall>empty_all)|(?P<emptyany>empty_any)"
    r"|(?P<nthings>(?:two|three|four|five|six|seven|eight|nine|\d+) things(?: all)?(?: come together| are true| must hold| hold)?\s*:?)"
    r"|(?P<both>\bboth\b)|(?P<either>\beither\b)"
    r"|(?P<and>[,;]?\s*\band\b)|(?P<or>[,;]?\s*\bor\b)|(?P<sep>[,;:.])")
LEAD = re.compile(r"^(?:if|when|whenever|then|so|also|that|and then|and)\b\s*")
TRAIL = re.compile(r"\s*\b(?:then|and|or)$")


def tokenize(seg: str):
    toks = []
    pos = 0

    def atom(s):
        s = s.strip(" ,;:.")
        while True:
            n = LEAD.sub("", s).strip(" ,;:.")
            n = TRAIL.sub("", n).strip(" ,;:.")
            if n == s:
                break
            s = n
        if s:
            toks.append(("ATOM", s))

    for m in CONN.finditer(seg):
        atom(seg[pos:m.start()])
        k = m.lastgroup
        if k == "nthings":
            w = m.group(0).split()[0]
            toks.append(("N", NUMW.get(w) or int(w)))
        else:
            toks.append((k.upper(), None))
        pos = m.end()
    atom(seg[pos:])
    return toks


class P:
    def __init__(self, toks, leaf: Callable):
        self.t, self.i, self.leaf = toks, 0, leaf

    def peek(self):
        return self.t[self.i][0] if self.i < len(self.t) else None

    def take(self):
        x = self.t[self.i]
        self.i += 1
        return x

    def skip_seps(self):
        while self.peek() in ("SEP", "AND", "FILL"):
            self.i += 1

    def items(self, limit=None, allow_or=False):
        out = []
        while True:
            self.skip_seps()
            if self.peek() is None or (limit is not None and len(out) >= limit):
                break
            if self.peek() == "OR":
                if not allow_or or not out:
                    raise Bail("bare or")
                self.take()
            out.append(self.item())
        return out

    def expect(self, kind):
        while self.peek() == "SEP":
            self.i += 1
        if self.peek() != kind:
            raise Bail(f"expected {kind}")
        self.i += 1

    def item(self):
        if self.peek() is None:
            raise Bail("unexpected end")
        k, v = self.take()
        if k == "NOT":
            return {"not": self.item()}
        if k == "BOTH":
            a = self.item(); self.expect("AND"); b = self.item()
            return {"all": [a, b]}
        if k == "EITHER":
            a = self.item(); self.expect("OR"); b = self.item()
            return {"any": [a, b]}
        if k == "ALLOF":
            xs = self.items()
            if not xs:
                raise Bail("empty all-of")
            return {"all": xs}
        if k == "ANYOF":
            xs = self.items(allow_or=True)
            if not xs:
                raise Bail("empty any-of")
            return {"any": xs}
        if k == "EMPTYALL":
            return {"all": []}
        if k == "EMPTYANY":
            return {"any": []}
        if k == "N":
            xs = self.items(limit=v)
            if len(xs) != v:
                raise Bail("N things mismatch")
            return {"all": xs}
        if k == "ATOM":
            return self.leaf(v)
        raise Bail(f"unexpected token {k}")


# --------------------------------------------------------------------------
# 4. leaves
# --------------------------------------------------------------------------
def cut(s, m):
    return s[:m.start()] + " " + s[m.end():]


NUMFILL = r"(?:\s+(?:taka|minutes?|ago|times?|days?|old|percent|hours?|attempts?))*"
MISSING = re.compile(r"\b(?:is|are|was|were)? ?missing(?:\s+or\s+null|_or_null)\b")
NUMPATS = [
    (r"\bat least (-?\d+)\b", "gte"), (r"\bno more than (-?\d+)\b", "lte"),
    (r"\bmore than (-?\d+)\b", "gt"), (r"\bless than (-?\d+)\b", "lt"),
    (r"(?<![\w-])(-?\d+)" + NUMFILL + r"\s+ormore\b", "gte"),
    (r"(?<![\w-])(-?\d+)" + NUMFILL + r"\s+orless\b", "lte"),
    (r"\b(?:is|are|was|were) (?:the number )(-?\d+)\b", "eq"),
    (r"\b(?:is|are|was|were) not equal to (?:the number )?(-?\d+)\b", "neq"),
    (r"\b(?:is|are|was|were) something other than (?:the number )?(-?\d+)\b", "neq"),
    (r"\b(?:is|are|was|were) (?:exactly |equal to )(?:the number )?(-?\d+)\b", "eq"),
    (r"\b(?:is|are|was|were) (-?\d+)\b", "eq"),
]
ENUMW = r"(npsb|beftn|rtgs|internal|online|pos|student|salaried|business|elderly|general|expat family|fraud|legit)"
ENUM_WORDS.update({"fraud": "FRAUD", "legit": "LEGIT"})


def cmp_num(s, Q, L):
    m = MISSING.search(s)
    if m:
        return "is_missing", None, cut(s, m)
    for rx, op in NUMPATS:
        m = re.search(rx, s)
        if m:
            return op, int(m.group(1)), cut(s, m)
    m = re.search(r"\blist(\d+)\b", s)
    if m:
        op, items = L[int(m.group(1))]
        if op in ("in", "not_in") and all(isinstance(x, int) and not isinstance(x, bool) for x in items):
            return op, items, cut(s, m)
    return None


def cmp_bool(s, Q, L):
    m = re.search(r"\b(?:is|are|was|were) (not equal to |something other than |equal to )?null\b", s)
    if m:
        op = "neq" if m.group(1) in ("not equal to ", "something other than ") else "eq"
        return op, None, cut(s, m)
    m = MISSING.search(s)
    if m:
        return "is_missing", None, cut(s, m)
    m = re.search(r"\b(?:is|are|was|were) (?:not equal to|something other than) (true|false)\b", s)
    if m:
        return "neq", m.group(1) == "true", cut(s, m)
    m = re.search(r"\b(?:is|are|was|were) (?:equal to )?(true|false)\b", s)
    if m:
        return "eq", m.group(1) == "true", cut(s, m)
    m = re.search(r"\b(?:is|are|was|were) (not equal to|something other than|equal to)? ?the number (-?\d+)\b", s)
    if m:
        return ("neq" if m.group(1) in ("not equal to", "something other than") else "eq"), int(m.group(2)), cut(s, m)
    m = re.search(r"\b(?:is|are|was|were) (not equal to|something other than|equal to)? ?the string (__q\d+__)", s)
    if m:
        return ("neq" if m.group(1) in ("not equal to", "something other than") else "eq"), Q[int(m.group(2)[3:-2])], cut(s, m)
    return None


def cmp_str(s, Q, L):
    m = MISSING.search(s)
    if m:
        return "is_missing", None, cut(s, m)
    m = re.search(r"\blist(\d+)\b", s)
    if m:
        op, items = L[int(m.group(1))]
        return op, items, cut(s, m)
    m = re.search(r"\b(?:is|are|was|were) (not equal to|something other than|equal to)? ?(?:the string )?(__q\d+__)", s)
    if m:
        return ("neq" if m.group(1) in ("not equal to", "something other than") else "eq"), Q[int(m.group(2)[3:-2])], cut(s, m)
    m = re.search(r"\b(?:is|are|was|were) (not equal to|something other than|equal to)? ?" + ENUMW + r"\b", s)
    if m:
        return ("neq" if m.group(1) in ("not equal to", "something other than") else "eq"), ENUM_WORDS[m.group(2)], cut(s, m)
    return None


def cmp_pred(default: bool):
    def f(s, Q, L):
        r = cmp_bool(s, Q, L) or cmp_str(s, Q, L) or cmp_num(s, Q, L)
        return r if r else ("eq", default, s)
    return f


def cmp_none(default):  # implicit equality to a constant
    return lambda s, Q, L: ("eq", default, s)


KINDS = {"num": cmp_num, "bool": cmp_bool, "str": cmp_str}

WINDOW = re.compile(r"\b(?:in|during|over) the (?:last |past |previous )?(\d+) minutes?"
                    r"(?: (?:before|prior to) (?:this|the current) (?:one|event|payment|transfer|transaction|cash-out|"
                    r"card payment|bill payment))?")
INC = re.compile(
    r"\b(?:including|counting|and including|and counting) "
    r"(?:this|the current) (?:one|event|payment|transfer|transaction)\b"
    r"|\b(?:this|the current) (?:one|event|payment|transfer|transaction) "
    r"(?:also )?(?:counts?|included|counted)\b"
    r"|\bwith (?:this|the current) (?:one|event) included\b"
)


def words_ok(rest: str, extra: str) -> bool:
    g = GLUE | set(extra.split())
    return all(w in g for w in re.findall(r"[a-z_0-9+\-]+", rest))


# Each family: (key regex, fact (str | fn(win,a,inc,m)->str|None), comparator, extra glue, window mode, inc mode, guard)
#   window mode: True = required, None = must be absent
#   inc mode:   None = must NOT be said, True = must be said, "any" = ignore
FAMS: list = []


def fam(key, fact, cmp, glue="", win=None, inc=None, guard=None, val=None):
    FAMS.append((re.compile(key), fact, cmp, glue, win, inc, re.compile(guard) if guard else None, val))


def _win(prefix, ok, inc_name=None):
    def f(win, a, inc, m):
        return f"{prefix}{win}m" if win in ok else f"unsupported.{prefix.replace('f.', '')}{win}m"
    return f


AGO = r"\bago\b|\bsince\b"
# ---- minutes since (no window) ----
fam(r"\bsim\b", "f.mins_since_sim_swap", "num", "swapped swap latest last since whole card replaced", guard=AGO)
fam(r"(?:latest|last|most recent) failed (?:log ?in|login attempt)", "f.mins_since_fail", "num", "since whole", guard=AGO)
fam(r"(?:latest|last|most recent) (?:successful|successfully)[ a-z]*?log ?in|(?:latest|last|most recent) log ?in that (?:worked|succeeded)",
    "f.mins_since_login", "num", "since whole", guard=AGO)
fam(r"\bpassword (?:was )?reset\b", "f.mins_since_reset", "num", "latest last since whole", guard=AGO)
fam(r"\bdevice (?:was )?chang(?:e|ed)\b", "f.mins_since_device_change", "num", "latest last since whole", guard=AGO)
fam(r"(?:latest|last|most recent) outgoing payment", "f.mins_since_out", "num", "since whole out4 sent made", guard=AGO)
# ---- strings of earlier events ----
fam(r"\bmethod\b", lambda w, a, i, m: "f.last_reset_method" if re.search(r"reset", a) and re.search(r"latest|last|most recent", a)
    else ("event.method" if not re.search(r"latest|last|most recent", a) else None), "str", "password reset latest last most recent used")
fam(r"\bnew device\b", lambda w, a, i, m: "f.new_device" if re.search(r"latest|last|most recent", a) and "change" in a
    else ("event.new_device_id" if not re.search(r"latest|last|most recent|change", a) else None), "str", "latest last most recent device change")
# ---- counterparty built-ins ----
fam(r"\bnever (?:paid|sent money to)(?: before)?\b", "counterparty.is_new", cmp_none(True), "transfer payee paid never before have recipient", guard=r"\bpayee|recipient")
fam(r"(?<!never )\bpaid before\b", "counterparty.is_new", cmp_none(False), "transfer payee paid before have recipient", guard=r"(?<!never )\bpaid before")
fam(r"\bconfirmed(?: as)?(?: a)? fraudster\b|\bfraudster confirmed\b",
    "counterparty.confirmed_fraud", cmp_none(True), "payee confirmed fraudster by analysts bank transfer", guard=r"^(?!.*\bnot\b)")
fam(r"\bnot (?:been )?confirmed(?: as)?(?: a)? fraudster\b", "counterparty.confirmed_fraud", cmp_none(False),
    "payee confirmed fraudster by analysts bank transfer not been")
fam(r"\bbeneficiar(?:y|ies)\b", "counterparty.mins_since_beneficiary_add", "num",
    "payee added add saved as beneficiary latest last since whole", guard=AGO)
fam(r"\bfirst (?:paid|seen)\b", "counterparty.first_seen_days", "num", "payee first paid seen", guard=r"\bdays?\b")
fam(r"\busual (?:city|district|place|location)\b", "txn.geo_is_home", cmp_pred(True),
    "made from event geo place exactly whether", guard=r"\busual\b", val="geo_home")
# ---- built-ins ----
fam(r"percent(?:age)? of (?:the )?(?:customer )?average monthly(?: outgoing| spending)?(?: amount)?",
    "txn.amount_pct_of_monthly_avg", "num", "amount")
fam(r"(?:available|account) balance|could still spend|can still spend", "account.balance", "num", "available balance spend still amount")
fam(r"\bhour\b", "txn.hour", "num", "day dhaka clock showed happened local time of")
fam(r"average monthly (?:outgoing|spending)(?: amount)?", "event.customer.avg_monthly_out", "num", "amount")
fam(r"\baccount age\b|\bdays old\b|\baccount opened\b", "event.customer.account_age_days", "num", "age opened old days")
fam(r"\blast active\b|\binactive\b|\blast activity\b", "event.customer.last_active_days", "num", "last active inactive days")
fam(r"\bpayee is new\b", "counterparty.is_new", cmp_pred(True), "whether")
fam(r"\b(?:secret )?risk score\b", "unsupported.risk_score", "num")
fam(r"\b(?:own |source )?account (?:id|identifier)\b", "event.account_id", "str")
fam(r"\b(?:analyst )?verdict\b", "event.verdict", "str", "analysts")
fam(r"\b(?:sequence number|seq) of the earlier event\b", "event.ref_seq", "num", "verdict about")

# ---- less common current-event fields ----
fam(r"\b(?:whether )?(?:the )?login (?:succeeded|worked|was successful)\b",
    "event.success", cmp_pred(True), "login whether")
fam(r"\b(?:old|previous) device(?: id)?\b", "event.old_device_id", "str", "device change")
fam(r"\bbeneficiar(?:y|ies) account(?: id| identifier)?\b", "event.beneficiary.account_id", "str", "saved payee add")
fam(r"\bbeneficiar(?:y|ies) bank\b", "event.beneficiary.bank", "str", "saved payee add")
fam(r"\bbeneficiar(?:y|ies) name\b", "event.beneficiary.name", "str", "saved payee add")
fam(r"\b(?:payee )?(?:first[- ]seen|first paid) date\b",
    "event.counterparty.first_seen", "str", "payee date")


# ---- window features ----
def _fail_name(win, a, inc, m):
    if "device" in a:
        return "f.dev_fail_30m" if win == 30 else f"unsupported.dev_fail_{win}m"
    if win in (20, 30, 45, 60):
        return f"f.failed_logins_{win}m"
    if win == 25:
        return "f.failed_25m"
    return f"unsupported.failed_logins_{win}m"


fam(r"failed (?:to )?log ?in(?:s| attempts)?|failed login attempts?|login attempts? (?:that )?failed|unsuccessful log ?ins?",
    _fail_name, "num", "attempts device earlier failed number of", win=True)


def _out_name(win, a, inc, m):
    if re.search(r"\b(?:total|sum)\b", a):
        if inc:
            return "f.out_sum_30m_inc" if win == 30 else f"unsupported.out_sum_{win}m_inc"
        return f"f.out_sum_{win}m" if win in (15, 30, 60, 90) else f"unsupported.out_sum_{win}m"
    if inc:
        return None
    if win == 60:
        return "f.out_cnt_60m"
    return f"f.out_count_{win}m" if win in (10, 15, 20, 25, 30) else f"unsupported.out_count_{win}m"


fam(r"\boutgoing payments?\b", _out_name, "num", "out4 sent made total sum amount earlier previous payments all", win=True, inc="any",
    guard=r"^(?!.*\b(?:latest|last|most recent)\b)")


def _cash(win, a, inc, m):
    if re.search(r"\b(?:largest|biggest)\b", a):
        return "f.cash_max_45m" if win == 45 and not inc else (None if inc else f"unsupported.cash_max_{win}m")
    if re.search(r"\bdifferent\b.*\bagents?\b|\bagents?\b.*\bdifferent\b", a):
        return ("f.agents_90m" if win == 90 else f"unsupported.agents_{win}m") if inc else None
    if inc:
        return None
    if win == 60:
        return "f.cash_count_60m" if "customer" in a and "account" not in a else None
    if win == 10:
        return "f.cashouts_10m" if "account" in a else None
    return f"unsupported.cash_count_{win}m"


fam(r"\bmfs cash-?outs?\b|\bmfs agents?\b", _cash, "num",
    "different agents agent mfs cash-out cashouts largest biggest amount earlier made number of paid", win=True, inc="any")


def _card(win, a, inc, m):
    if re.search(r"\b(?:largest|biggest)\b", a):
        if win == 30 and not inc:
            return "f.card_max_30m"
        if win == 120 and inc:
            return "f.card_max_120m"
        return None
    if inc:
        return None
    # "small card payments" is a semantic feature, not the general card
    # transaction count.  The feature evaluator enforces amount <= 100.
    if re.search(r"\bsmall\b", a):
        return "f.small_card_10m" if win == 10 else f"unsupported.small_card_{win}m"
    if re.search(r"\b100 taka orless\b|\bat most 100\b|\b100 or less\b", a):
        return "f.small_card_10m" if win == 10 else f"unsupported.small_card_{win}m"
    return {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"}.get(win, f"unsupported.card_count_{win}m")


FAMS_CARD_SMALL = re.compile(r"(?:of |that were )?100 taka orless|(?:of )?at most 100(?: taka)?")


def _wrap_small(f):
    return f


fam(r"\bcard payments?\b", _card, "num",
    "earlier same card largest biggest amount number of made small payments", win=True, inc="any", val="small_card")
fam(r"\bbill payments?\b", lambda w, a, i, m: "f.bills_20m" if w == 20 and not i else (None if i else f"unsupported.bills_{w}m"),
    "num", "earlier number of made", win=True, inc="any")


def _tr(win, a, inc, m):
    if re.search(r"\b(?:largest|biggest)\b", a):
        return ("f.tr_max_60m" if win == 60 else f"unsupported.tr_max_{win}m") if not inc else None
    if re.search(r"\b(?:total|sum)\b", a) and "never paid" in a:
        return ("f.out_new_sum_90m" if win == 90 else f"unsupported.out_new_sum_{win}m") if not inc else None
    return None


fam(r"\btransfers?\b", _tr, "num", "largest biggest amount earlier total sum payees payee never paid from the account made to new",
    win=True, inc="any")


def _senders(win, a, inc, m):
    if "payee" not in a:
        return None
    table = {(15, True): "f.senders_15m", (60, True): "f.senders_to_cp_60m", (60, False): "f.payers_60m", (30, True): "f.cp_senders_30m"}
    return table.get((win, bool(inc)), f"unsupported.senders_{win}m")


fam(r"\bdifferent (?:sender |payer |paying )?accounts?\b|\bdifferent (?:senders|payers)\b", _senders, "num",
    "payee that sent paid money transfers to earlier number of", win=True, inc="any")
fam(r"\bdifferent customers?\b", lambda w, a, i, m: ("f.dev_people_60m" if w == 60 else f"unsupported.dev_people_{w}m") if "device" in a and not i else None,
    "num", "device trorlogin used number of earlier", win=True, inc="any")
fam(r"\bdifferent devices?\b", lambda w, a, i, m: ("f.devices_60m" if w == 60 else f"unsupported.devices_{w}m") if not i else None,
    "num", "logins login used number of earlier", win=True, inc="any")
fam(r"\btrormfs\b", lambda w, a, i, m: ("f.dev_big_60m" if w == 60 else f"unsupported.dev_big_{w}m") if "device" in a and not i else None,
    "num", "device number of earlier amount transfers cash-outs 10000 taka", win=True, inc="any", val="big10000")
fam(r"\btrorlogin\b", lambda w, a, i, m: "f.cust_amt_60m" if w == 60 and not i else "unsupported.customer_amount",
    "num", "customer sum total amount amounts earlier over", win=True, inc="any", guard=r"\b(?:sum|total)\b")


# ---- memo ----
def _memo(win, a, inc, m):
    older = re.search(r"\b(?:latest|last|previous|most recent)\b", a)
    if not older:
        return "event.memo"
    if "trormfs" in a:
        return "f.last_out_memo"
    if "transfer" in a:
        return "f.last_memo"
    return None


fam(r"\bmemo\b", _memo, "str", "latest last previous most recent earlier transfer trormfs from account written")
# ---- event type / enum phrases ----
fam(r"\b(?:sent |made |done )?(?:by|over|via|through) (?:the )?(npsb|beftn|rtgs|internal)(?: rail)?\b", "event.rail", cmp_none("x"),
    "sent made done rail transfer", val="grp1_enum", guard=r"^(?!.*\b(?:not|other than)\b)")
fam(r"\b(student|salaried|business|elderly|expat family|general) customers?\b", "event.customer.segment", cmp_none("x"),
    "", val="grp1_enum", guard=r"^(?!.*\b(?:not|other than)\b)")
fam(r"\bcustomer (?:is|are) (?:an? )?(student|salaried|business|elderly|expat family|general)\b", "event.customer.segment",
    cmp_none("x"), "", val="grp1_enum", guard=r"^(?!.*\b(?:not|other than)\b)")
fam(r"\baged (\d\d-\d\d|60 ormore|60\+)", "event.customer.age_band", cmp_none("x"), "", val="grp1_age")
fam(r"\brail\b", "event.rail", "str", "transfer")
fam(r"\bsegment\b", "event.customer.segment", "str", "")
fam(r"\bage band\b", "event.customer.age_band", "str", "")
fam(r"\bentry mode\b", "event.entry_mode", "str", "card")
fam(r"\bmerchant categor(?:y|ies)\b", "event.merchant.category", "str", "merchant")
fam(r"\bmerchant countr(?:y|ies)\b", "event.merchant.country", "str", "merchant")
fam(r"\bbiller categor(?:y|ies)\b|\bkind of bill\b", "event.biller_category", "str", "bill biller")
fam(r"\bpayee bank\b|\bbank of the payee\b", "event.counterparty.bank", "str", "payee")
fam(r"\bpayee name\b|\bname of the payee\b", "event.counterparty.name", "str", "payee")
fam(r"\bpayee account\b|\baccount of the payee\b", "event.counterparty.account_id", "str", "payee")
fam(r"\bsource countr(?:y|ies)\b", "event.source_country", "str", "remittance")
fam(r"\bsalary source\b|\bwho paid the salary\b", "event.source", "str", "salary")
fam(r"\bagent\b", "event.agent_id", "str", "mfs")
fam(r"\bmerchant\b", "event.merchant.id", "str", "card")
fam(r"\bcard\b", "event.card_id", "str", "")
fam(r"\bdevice\b", "event.device_id", "str", "used")
fam(r"\busual (?:city|district|place|location)\b|\bhome geo\b", "event.customer.home_geo", "str", "")
fam(r"\b(?:city|district|place|location|geo)\b", "event.geo", "str", "made event")
fam(r"\bcustomer id\b", "event.customer.id", "str", "")
fam(r"\b(?:a|an) (transfer|mfs cash-out|card payment|bill payment|login|sim swap|device change|password reset|beneficiary add|salary credit|incoming remittance|analyst verdict)\b",
    "event.type", cmp_none("x"), "event", val="grp1_type", guard=r"^(?!.*\b(?:not|other than)\b)")
fam(r"\b(?:payment |transaction |transfer )?amount\b", "event.amount", "num", "payment transaction transfer")


def _extract_win(a: str):
    m = WINDOW.search(a)
    if not m:
        return None, a
    return int(m.group(1)), cut(a, m)


def make_leaf(Q, L):
    def leaf(atom: str) -> dict:
        a = " " + atom + " "
        win, a = _extract_win(a)
        inc = False
        mi = INC.search(a)
        if mi:
            inc = True
            a = cut(a, mi)
        for key, fact, cmp, glue, wmode, incmode, guard, val in FAMS:
            if guard and not guard.search(a):
                continue
            m = key.search(a)
            if not m:
                continue
            if (wmode is True) != (win is not None):
                continue
            if incmode is None and inc:
                continue
            rest = cut(a, m)
            name = fact(win, a, inc, m) if callable(fact) else fact
            if name is None:
                continue
            # special value extractions that consume extra phrases
            if val == "small_card":
                ms = FAMS_CARD_SMALL.search(rest)
                if ms and "small" in name:
                    rest = cut(rest, ms)
            if val == "big10000":
                ms = re.search(r"(?:of )?(?:at least 10000|10000 taka ormore|10000 ormore)", rest)
                if not ms:
                    continue
                rest = cut(rest, ms)
            if val in ("grp1_enum", "grp1_age", "grp1_type"):
                g = m.group(1)
                value = EVT[g] if val == "grp1_type" else (
                    ("60+" if g.startswith("60") else g) if val == "grp1_age" else ENUM_WORDS[g])
                if words_ok(rest, glue):
                    return {"fact": name, "op": "eq", "value": value}
                continue
            c = (KINDS[cmp] if isinstance(cmp, str) else cmp)(rest, Q, L)
            if not c and isinstance(cmp, str):
                # An explicitly typed operand can differ from the fact type.
                # Preserve it so the evaluator applies the strict JSON comparison.
                for parse_operand in (cmp_str, cmp_bool, cmp_num):
                    c = parse_operand(rest, Q, L)
                    if c:
                        break
            if not c:
                continue
            op, value, rest2 = c
            if not words_ok(rest2, glue):
                continue
            return {"fact": name, "op": op, "value": value}
        raise Bail(f"no leaf match: {atom!r}")
    return leaf


# --------------------------------------------------------------------------
# 5. entry point
# --------------------------------------------------------------------------
def parse_rule(text: str) -> dict:
    t, Q, L = normalise(text)
    seg, then, stop = extract_outcome(t)
    toks = tokenize(seg)
    if not toks:
        raise Bail("empty condition")
    p = P(toks, make_leaf(Q, L))
    items = p.items()
    if p.peek() is not None or not items:
        raise Bail("leftover tokens")
    when = items[0] if len(items) == 1 else {"all": items}
    return {"when": when, "then": then, "stop": stop}


def compile_rule(rule: dict) -> dict:
    metadata = {k:rule[k] for k in ("id", "priority", "enabled")}
    return metadata | parse_rule(rule["text"]) if rule["enabled"] else metadata


def compile_ruleset(ruleset: dict) -> dict:
    """Compile a complete ruleset while preserving the grader's metadata.

    Disabled rules are skipped completely, as required by the rule language.
    ``Bail`` is intentionally propagated so the HTTP layer can return
    ``422 {"error":"COMPILATION_FAILED"}`` and keep the previous ruleset.
    """
    compiled = {
        "version": ruleset["version"],
        "default": dict(ruleset["default"]),
        "rules": [],
    }
    for rule in ruleset["rules"]:
        if not rule["enabled"]:
            continue
        compiled["rules"].append(compile_rule(rule))
    compiled["rules"].sort(key=lambda r: (r["priority"], r["id"]))
    return compiled


def facts_read(condition: dict) -> set[str]:
    """Return the fact/feature names read by a compiled condition."""
    if "fact" in condition:
        return {condition["fact"]}
    if "not" in condition:
        return facts_read(condition["not"])
    if "all" in condition or "any" in condition:
        key = "all" if "all" in condition else "any"
        result: set[str] = set()
        for child in condition[key]:
            result.update(facts_read(child))
        return result
    raise Bail("invalid compiled condition")


def ruleset_facts_read(compiled_ruleset: dict) -> set[str]:
    """Return all facts needed to build the response ``facts`` object."""
    result: set[str] = set()
    for rule in compiled_ruleset["rules"]:
        result.update(facts_read(rule["when"]))
    return result
