"""Check a drafted note against the facts it was given. Plain code, no model.

check(body, facts, required, unknowns) returns a list of problems. An empty
list means the draft passed. A draft with any problem goes to a person.

What it catches:
    invented    a number, date, dollar amount, code or modifier not in the facts
    unmarked    something we don't know that was not marked [FILL IN: ...]
    missing     a fact the note has to include but doesn't
    unsupported clinical, legal or contract wording, or an attachment, that the
                facts don't mention
    wrong type  a corrected claim that calls itself an appeal, or the reverse
    explanation a reason given for a modifier that isn't its official meaning

What it can't catch: a false statement made only of ordinary words, such as
"your representative confirmed this by phone". That is why a person still
reads every draft.
"""
import re
from datetime import datetime

MONTHS = ("jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          "sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
DATE = re.compile(rf"\b\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b|"
                  rf"\b(?:{MONTHS})\.?\s+\d{{1,2}},?\s+\d{{4}}\b", re.IGNORECASE)
MONEY = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?")
# Codes and plain numbers: CO-97, 00840, 90, 24J
NUMBER = re.compile(r"(?:\b[A-Z]{1,3}-?)?\d[\d,]*(?:\.\d+)?[A-Z]?\b")
NUMBER_WORDS = re.compile(r"\b(?:ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen|"
                          r"twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand)\b",
                          re.IGNORECASE)
MODIFIER = re.compile(r"\b(?:AA|AD|QK|QS|QX|QY|QZ)\b")
FILL_IN = re.compile(r"\[FILL IN:\s*([^\]]+)\]", re.IGNORECASE)
BRACKET = re.compile(r"\[[^\]]*\]")
# Letters like these tempt a model to add medical or legal claims of its own.
RISKY = re.compile(r"\b(?:emergen\w+|life-threatening|diagnos\w+|history of|comorbid\w*|complication\w*|"
                   r"unstable|trauma\w*|guidelines?|contract\w*|statutes?|regulations?|laws?|"
                   r"cms|medicare|medicaid|asa|hipaa)\b", re.IGNORECASE)


ATTACHED = re.compile(r"\b(?:attach(?:ed|ing|ments?)|enclos(?:ed|ing|ures?))\b", re.IGNORECASE)
# Words that belong to the other kind of note. Found by reading the first full
# run: 8 of the 26 notes that passed called a corrected claim an appeal.
WRONG_TYPE = {
    "corrected claim": re.compile(r"\bappeal\w*", re.IGNORECASE),
    "appeal": re.compile(r"\bcorrected claim\b|\bresubmi\w+", re.IGNORECASE),
}


# "billed because...", "to indicate...", "means...": the note is explaining something.
EXPLAINS = re.compile(r"\b(?:because|since|due to|as a result of|to (?:indicate|show|reflect|identify|denote|report)|"
                      r"indicat\w+|means|meaning|signif\w+|denot\w+|reflect\w*|represent\w*|identif\w+|"
                      r"describ\w+|which is for|used (?:for|when))\b", re.IGNORECASE)
NEGATED = re.compile(r"\b(?:no|not|nothing|without)\b", re.IGNORECASE)
# Words that carry no claim of their own, so they may appear in any explanation.
FILLER = {"modifier", "billed", "correct", "correctly", "line", "claim", "code", "that", "this", "these", "those",
          "was", "were", "the", "and", "for", "its", "is", "are", "has", "been", "with", "which", "when", "used",
          "should", "paid", "separately", "therefore", "original", "corrected", "service", "services", "anesthesia",
          "rather", "than", "bundled", "not", "denial", "reversed"}


def stems(text: str) -> set[str]:
    """Shorten words so performs and performed match. Keep only words that say something."""
    words = re.findall(r"[a-z]+", text.lower())
    return {w[:6] for w in words if len(w) > 2 and w not in FILLER}


def bad_explanations(body: str, facts: dict) -> list[str]:
    """Find sentences that give a modifier a meaning or reason the facts don't.

    Every meaningful word after "because", "indicates" and so on has to come from
    the official meaning of the modifier in that sentence. Saying a line should be
    paid because the modifier is correct is fine, since that is the point of the note.
    """
    meanings = {facts.get("modifier_billed"): facts.get("modifier_billed_meaning"),
                facts.get("modifier_correct"): facts.get("modifier_correct_meaning")}
    meanings = {code: text for code, text in meanings.items() if code and text}
    problems = []
    if not meanings:
        return problems
    for sentence in re.split(r"(?<=[.;!?])\s+", body):
        match = EXPLAINS.search(sentence)
        if not match or not re.search(r"\bmodifier\b", sentence, re.IGNORECASE):
            continue
        reason = sentence[match.end():]
        named = [text for code, text in meanings.items() if re.search(rf"\b{code}\b", sentence)]
        official = " ".join(named or meanings.values())
        extra = stems(EXPLAINS.sub(" ", MODIFIER.sub(" ", reason))) - stems(official)
        # "with medical direction" and "without medical direction" are opposites.
        flipped = "medical direction" in reason.lower() and "medical direction" in official.lower() and (
            "without medical direction" in reason.lower()) != ("without medical direction" in official.lower())
        # "denied because modifier QK was billed" blames the denial on the modifier.
        # "Reverse the denial because..." is the opposite, so it is allowed.
        before = sentence[:match.start()]
        blames = re.search(r"\b(?:denied|denial)\b", before, re.IGNORECASE) and not re.search(
            r"\b(?:revers|overturn|reconsider|appeal)\w*", before, re.IGNORECASE)
        if extra or flipped or blames:
            problems.append(f"explanation: \"{match[0]}{reason.rstrip(' .')}\"")
    return problems


def plain_date(text: str) -> str:
    """Write any date the same way, so 9/4/2026 matches September 4, 2026."""
    text = re.sub(r"\bsept\b", "Sep", text.replace(".", ""), flags=re.IGNORECASE)
    text = " ".join(text.replace(",", " ").split())
    for style in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(text, style).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return text  # not a real date, so it won't match anything


def find_values(text: str) -> dict[str, str]:
    """Return every checkable value: a standard form -> how it was written."""
    found = {}

    def take(pattern, standard):
        nonlocal text
        for match in pattern.finditer(text):
            found[standard(match[0])] = match[0]
        text = pattern.sub(" ", text)  # so a date's numbers aren't counted again

    take(DATE, plain_date)
    take(MONEY, lambda m: f"${float(re.sub(r'[$, ]', '', m)):.2f}")
    take(NUMBER, lambda n: re.sub(r"[-,]", "", n))
    take(NUMBER_WORDS, str.lower)
    take(MODIFIER, lambda m: "modifier " + m)
    return found


def check(body: str, facts: dict, required: list[str], unknowns: list[str]) -> list[str]:
    """Compare a draft with its facts. required holds values, unknowns holds labels."""
    if not body.strip():
        return ["missing: the draft is empty"]
    problems = []
    known_text = " ; ".join(str(value) for value in facts.values())
    known, used = find_values(known_text), find_values(body)

    for value, written in used.items():
        if value not in known:
            problems.append(f"invented: {written}")

    for value in required:
        wanted = find_values(value)
        if not wanted or any(v not in used for v in wanted):
            problems.append(f"missing: {value}")

    marked = {" ".join(label.lower().split()) for label in FILL_IN.findall(body)}
    for label in unknowns:
        if label.lower() not in marked:
            problems.append(f"unmarked: {label}")
    for bracket in BRACKET.findall(FILL_IN.sub("", body)):
        problems.append(f"unmarked: odd placeholder {bracket}")

    note_type = facts.get("note_type")
    if note_type and (match := WRONG_TYPE[note_type].search(body)):
        problems.append(f"wrong type: says \"{match[0]}\", but the note type is {note_type}")

    for sentence in re.split(r"(?<=[.;!?])\s+", body):
        match = ATTACHED.search(sentence)
        if not match or NEGATED.search(sentence):  # "Nothing is attached" is true
            continue
        problems.append(f"unsupported: \"{match[0]}\" (nothing is attached yet)")
    for match in RISKY.finditer(body):
        if match[0].lower() not in known_text.lower():
            problems.append(f"unsupported: \"{match[0]}\"")

    problems += bad_explanations(body, facts)

    # "from QX to QK" when the fix is QK to QX would resubmit the wrong claim.
    billed, expected = facts.get("modifier_billed"), facts.get("modifier_correct")
    if billed and expected:
        for a, b in re.findall(r"\bfrom\s+(?:modifier\s+)?([A-Z]{2})\s+to\s+(?:modifier\s+)?([A-Z]{2})\b", body):
            if (a, b) != (billed, expected):
                problems.append(f"invented: modifier change {a} to {b}")
    return problems
