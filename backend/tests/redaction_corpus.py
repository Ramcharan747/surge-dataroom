"""Synthetic documents for measuring redaction suggestions, with the answer for each.

Nothing here is real personal data: names are random pairs from short lists, US phone numbers are in
the 555-0100 to 555-0199 range set aside for fiction, card, IBAN, routing and Social Security numbers
are generated to pass their checks and belong to nobody, and every street and company is made up.

Each document is a list of pages; each page is a list of lines, each line a list of (x, text) runs
(several runs make a table row). Planted items are wrapped as {kind|text} in the run text and listed
as the truth. `build(path)` writes the PDF; `truth` gives (page, kind, text) for every planted item.
Deliberate traps (company names that start with a first name, money that is not a salary, numbers
that fail their checks, dates that are not birthdays) are written plainly and are not in the truth.

    python tests/redaction_corpus.py OUTDIR        writes the documents and truth.json
"""
from __future__ import annotations

import json
import random
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pikepdf

FIRST = ["James", "Maria", "Robert", "Linda", "Michael", "Patricia", "David", "Jennifer", "Thomas", "Susan", "Daniel", "Karen",
         "Steven", "Nancy", "Kevin", "Laura", "Brian", "Rachel", "Gregory", "Angela", "Priya", "Rahul", "Elena", "Marcus"]
RARE_FIRST = ["Oluwaseun", "Xiaoming", "Siobhan", "Thandiwe", "Kenji", "Bartholomew", "Anneliese", "Tadhg", "Ngozi", "Yevgenia",
              "Leocadia", "Ximena", "Bogdan", "Ainhoa"]
LAST = ["Halvorsen", "Pritchard", "Okafor", "Delacroix", "Brennan", "Castellano", "Whitfield", "Nakamura", "Abernathy", "Fairbanks",
        "Lindqvist", "Moreau", "Kowalczyk", "Ferreira", "Thornbury", "Ashworth", "Galloway", "Rasmussen", "Yamamoto", "Oyelaran"]
STREETS = ["Maple Ridge Drive", "Cedar Hollow Lane", "Harbor View Road", "Old Mill Street", "Larkspur Avenue", "Quail Run Court",
           "Sycamore Bend Way", "Prairie Wind Boulevard", "Kestrel Point Place", "Bluebonnet Trail"]
CITIES = [("Plano", "TX", "75024"), ("Frisco", "TX", "75034"), ("Boise", "ID", "83702"), ("Tulsa", "OK", "74103"),
          ("Raleigh", "NC", "27601"), ("Madison", "WI", "53703"), ("Fort Collins", "CO", "80521"), ("Durham", "NC", "27701")]
TITLES = ["Plant Manager", "Controller", "Field Technician", "Sales Lead", "HR Generalist", "Estimator", "Dispatcher", "Foreman"]


def luhn_complete(prefix: str, length: int, rng: random.Random) -> str:
    body = prefix + "".join(str(rng.randrange(10)) for _ in range(length - len(prefix) - 1))
    for d in "0123456789":
        s = body + d
        tot, alt = 0, False
        for ch in reversed(s):
            v = int(ch) * (2 if alt else 1)
            tot += v - 9 if v > 9 else v
            alt = not alt
        if tot % 10 == 0:
            return s
    raise AssertionError


def iban(country: str, bban: str) -> str:
    moved = bban + country + "00"
    check = 98 - int("".join(str(int(c, 36)) for c in moved)) % 97
    s = f"{country}{check:02d}{bban}"
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


def aba(rng: random.Random) -> str:
    while True:
        d = f"{rng.choice([1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 21, 22, 26, 31, 32]):02d}" + "".join(str(rng.randrange(10)) for _ in range(6))
        for last in "0123456789":
            s = d + last
            if sum(int(c) * k for c, k in zip(s, [3, 7, 1] * 3)) % 10 == 0:
                return s


def ssn(rng: random.Random) -> str:
    while True:
        a = rng.randrange(1, 900)
        if a != 666:
            return f"{a:03d}-{rng.randrange(1, 100):02d}-{rng.randrange(1, 10000):04d}"


def phone_us(rng: random.Random, style: int) -> str:
    a, line = rng.choice([214, 469, 972, 312, 415, 617, 303]), f"01{rng.randrange(0, 100):02d}"
    return [f"({a}) 555-{line}", f"{a}-555-{line}", f"{a}.555.{line}", f"+1 {a} 555 {line}", f"+1 ({a}) 555-{line}"][style % 5]


INTL_PHONES = ["+44 20 7946 0{:03d}", "+49 30 901820{:02d}", "+33 1 42 68 53 {:02d}", "+91 98765 4{:04d}", "+61 2 9374 4{:03d}",
               "+31 20 794 7{:03d}", "+353 1 437 0{:03d}", "+65 6123 4{:03d}"]


@dataclass
class Doc:
    name: str
    pages: list[list[list[tuple[float, str]]]] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    people: list[str] = field(default_factory=list)


PLANT = re.compile(r"\{(\w+)\|([^{}]+)\}")


def strip(text: str) -> str:
    return PLANT.sub(lambda m: m.group(2), text)


def truth(doc: Doc) -> list[tuple[int, str, str]]:
    out = []
    for n, page in enumerate(doc.pages, 1):
        for line in page:
            for _, run in line:
                out += [(n, m.group(1), m.group(2)) for m in PLANT.finditer(run)]
    return out


def _esc(t: str) -> str:
    return t.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build(doc: Doc, path: Path, size: float = 10) -> Path:
    pdf = pikepdf.Pdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
                                                Encoding=pikepdf.Name.WinAnsiEncoding))
    for page in doc.pages:
        ops, y = [], 740.0
        for line in page:
            for x, run in line:
                ops.append(f"1 0 0 1 {x} {y} Tm ({_esc(strip(run))}) Tj ")
            y -= size * 1.55
        pdf.pages.append(pikepdf.Page(pikepdf.Dictionary(
            Type=pikepdf.Name.Page, MediaBox=[0, 0, 612, 792], Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
            Contents=pdf.make_stream(f"BT /F1 {size} Tf {''.join(ops)}ET".encode("cp1252")))))
    pdf.save(path)
    return path


def wrap(text: str, width: int = 100) -> list[list[tuple[float, str]]]:
    """Prose as lines of about `width` characters, never splitting a planted item."""
    parts = re.findall(r"\{\w+\|[^{}]+\}|\S+", text)
    lines, cur = [], ""
    for p in parts:
        if len(strip(cur + " " + p)) > width and cur:
            lines.append([(72.0, cur)])
            cur = p
        else:
            cur = (cur + " " + p).strip()
    if cur:
        lines.append([(72.0, cur)])
    return lines


def person(rng: random.Random, rare: float = 0.0) -> str:
    return f"{rng.choice(RARE_FIRST if rng.random() < rare else FIRST)} {rng.choice(LAST)}"


# ------------------------------------------------------------------------------- documents
def census(rng: random.Random, rows: int = 22) -> Doc:
    """An employee census, the most common place personal data turns up in a deal room."""
    d = Doc("census")
    cols = [36, 150, 238, 300, 362, 424, 492]
    head = [(cols[0], "Employee Name"), (cols[1], "Title"), (cols[2], "Date of Birth"), (cols[3], "Hire Date"),
            (cols[4], "Base Salary"), (cols[5], "SSN"), (cols[6], "Location")]
    page = [[(36, "Schedule 3.14(a): Employee Census (confidential)")], [], head]
    for _ in range(rows):
        nm = person(rng, rare=0.3)
        born = f"{rng.randrange(1, 13):02d}/{rng.randrange(1, 29):02d}/{rng.randrange(1958, 2000)}"
        hired = f"{rng.randrange(1, 13):02d}/{rng.randrange(1, 29):02d}/{rng.randrange(2005, 2024)}"
        sal = f"${rng.randrange(42, 210)},{rng.randrange(0, 10)}00"
        page.append([(cols[0], f"{{name|{nm}}}"), (cols[1], rng.choice(TITLES)), (cols[2], f"{{dob|{born}}}"), (cols[3], hired),
                     (cols[4], f"{{salary|{sal}}}"), (cols[5], f"{{ssn|{ssn(rng)}}}"), (cols[6], rng.choice(CITIES)[0])])
    page += [[], [(36, "Totals exclude contractors. Headcount 22; total base payroll $2,140,500 for FY2024.")]]
    d.pages.append(page)
    return d


def letter(rng: random.Random) -> Doc:
    d = Doc("letter")
    a, b = person(rng), person(rng)
    fa, la = a.split()
    st = f"{rng.randrange(100, 9999)} {rng.choice(STREETS)}"
    city, state, z = rng.choice(CITIES)
    email = f"{fa.lower()}.{la.lower()}@hartwell-example.com"
    lines = [[(72, "Hartwell Industries, Inc.")], [(72, f"{{address|{rng.randrange(100, 999)} Commerce Parkway, Suite 400}}")],
             [(72, "{address|Dallas, TX 75201}")], [],
             [(72, "March 3, 2025")], [],
             [(72, f"{{name|{b}}}")], [(72, f"{{address|{st}}}")], [(72, f"{{address|{city}, {state} {z}}}")], [],
             [(72, f"Dear Mr. {{name|{b.split()[1]}}}:")], []]
    lines += wrap(f"Thank you for meeting with {{name|{a}}} and the team from {{term|Project Falcon}} last week. As discussed, "
                  f"{{term|Brightline Logistics}} remains our largest customer, at 31% of FY2024 revenue of $48.2 million. "
                  f"Morgan Stanley and Grant Thornton will join the next call, together with counsel from Jordan Valley Partners. "
                  f"Please send questions to {{email|{email}}} or call {{phone|{phone_us(rng, 0)}}}. "
                  f"Our office in Austin, Texas is open 8:00 to 5:30. The escrow amount of $2,750,000 is held for 18 months.")
    lines += [[], [(72, "Sincerely,")], [], [(72, f"{{name|{a}}}")], [(72, "Chief Executive Officer")],
              [(72, f"Direct: {{phone|{phone_us(rng, 1)}}}  Mobile: {{phone|{phone_us(rng, 2)}}}")],
              [(72, f"Fax: {{phone|{phone_us(rng, 3)}}}")]]
    d.pages.append(lines)
    d.terms = ["Project Falcon", "Brightline Logistics"]
    return d


def wire(rng: random.Random) -> Doc:
    d = Doc("wire")
    ben = person(rng)
    gb = iban("GB", "NWBK" + "".join(str(rng.randrange(10)) for _ in range(14)))
    de = iban("DE", "".join(str(rng.randrange(10)) for _ in range(18)))
    acct = "".join(str(rng.randrange(10)) for _ in range(rng.randrange(9, 13)))
    rt = aba(rng)
    lines = [[(72, "Wire Instructions: Seller Proceeds")], [],
             [(72, f"Beneficiary: {{name|{ben}}}")],
             [(72, "Bank: First Lakeshore Bank, N.A.")],
             [(72, f"ABA Routing Number: {{routing|{rt}}}")],
             [(72, f"Account Number: {{bank|{acct}}}")],
             [(72, "SWIFT: FLSBUS44")],
             [(72, f"International beneficiary IBAN: {{iban|{gb}}}")],
             [(72, f"Escrow agent IBAN {{iban|{de}}}")], [],
             [(72, "Purchase price $41,500,000; holdback $1,250,000; invoice INV-2024-004217; PO 4500183920.")],
             [(72, f"Reference 4111 1111 1111 1112 is an order number, not a card. Lot 3301 2245 6789 0012 fails the check too.")],
             [(72, f"Wire batch {rng.randrange(10**8, 10**9)} and confirmation {aba(rng)}.")],
             [(72, "Do not send to account ending 4471 without calling the escrow agent first.")],
             [(72, f"Questions: {{phone|{rng.choice(INTL_PHONES).format(rng.randrange(0, 99))}}} (London desk), or "
                   f"{{phone|{rng.choice(INTL_PHONES).format(rng.randrange(0, 99))}}}.")]]
    d.pages.append(lines)
    return d


def kyc(rng: random.Random) -> Doc:
    d = Doc("kyc")
    nm = person(rng, rare=0.5)
    st = f"{rng.randrange(10, 9999)} {rng.choice(STREETS)}"
    city, state, z = rng.choice(CITIES)
    visa = luhn_complete("4", 16, rng)
    mc = luhn_complete("5" + str(rng.randrange(1, 6)), 16, rng)
    amex = luhn_complete("37", 15, rng)
    lines = [[(72, "Personal Guarantor Information Form")], [],
             [(72, f"Full name: {{name|{nm}}}")],
             [(72, f"Date of birth: {{dob|{rng.choice(['April', 'June', 'October'])} {rng.randrange(1, 29)}, {rng.randrange(1955, 1995)}}}")],
             [(72, f"Social Security Number: {{ssn|{ssn(rng)}}}")],
             [(72, f"Passport No. {{id|{rng.choice(['', 'A'])}{rng.randrange(10**7, 10**8)}}}")],
             [(72, f"Driver's License Number: {{id|{rng.choice('ABCDEFGHJKLMNPRSTUVWXYZ')}{rng.randrange(10**6, 10**7)}}}")],
             [(72, f"Home address: {{address|{st}, Apt {rng.randrange(1, 40)}}}")],
             [(72, f"{{address|{city}, {state} {z}}}")],
             [(72, f"Mobile: {{phone|{phone_us(rng, 4)}}}   Email: {{email|{nm.split()[0][0].lower()}{nm.split()[1].lower()}@mailbox-example.net}}")],
             [(72, f"Card on file (Visa): {{card|{' '.join(visa[i:i + 4] for i in range(0, 16, 4))}}}")],
             [(72, f"Corporate card: {{card|{mc}}}  Travel card: {{card|{amex[:4]}-{amex[4:10]}-{amex[10:]}}}")],
             [(72, "Signed on January 15, 2025 at the closing in Fort Worth.")],
             [(72, f"Guarantor: {{name|{nm}}}   Witness: {{name|{person(rng)}}}")]]
    d.pages.append(lines)
    return d


CIM_TEXT = [
    "The Company was founded in 1987 and is headquartered in Dallas, Texas, with branches in Plano, Frisco and Fort Worth. "
    "Revenue grew from $31.4 million in FY2021 to $48.2 million in FY2024, a CAGR of 15.4%. Adjusted EBITDA margin expanded "
    "by 340 basis points to 18.6%, driven by price increases of 4.0% to 6.5% per year and recurring maintenance contracts.",
    "Management is led by {name|Daniel Whitfield}, Chief Executive Officer, who joined in 2014 from Lennox. {name|Whitfield} is "
    "supported by {name|Laura Castellano}, Chief Financial Officer, and {name|Marcus Okafor}, Vice President of Operations. "
    "The leadership team owns 22% of the equity and has agreed to roll 30% of its proceeds.",
    "Top customers include {term|Brightline Logistics}, Charles River Associates and the Jordan Valley Medical Center. "
    "No other customer exceeds 6% of revenue. Contracts typically renew on January 1 and run for three years; "
    "the 2019-2023 renewal rate was 94%. Morgan Stanley acted as financial advisor to the founder in 2016.",
    "Facilities: the main warehouse at {address|4100 Industrial Boulevard, Garland, TX 75041} covers 86,000 square feet. "
    "A second site opened in March 2022. Capital expenditure averaged $1.2 million a year (2.6% of revenue). "
    "Grace Period terms on receivables are 45 days; DSO was 52 days in FY2024 against 58 days in FY2022.",
    "The Company holds licences in 14 states. Its EIN and state tax IDs are listed in the data room under Legal. "
    "Insurance is placed with Victoria Mutual and Lincoln General. Order volume reached 18,240 jobs, with "
    "an average ticket of $2,640. Call volumes peak in July and August; the 214 dispatch line handles 1,100 calls a week.",
    "Grant Thornton audited the FY2023 and FY2024 financial statements. {term|Project Falcon} is the code name for this "
    "process; please refer to the Company only by that name in correspondence. Indications of interest are due on "
    "April 18, 2025 by 5:00 p.m. Central Time to Surge Private Equity.",
]


def cim(rng: random.Random, pages: int = 3) -> Doc:
    d = Doc("cim")
    for k in range(pages):
        lines = [[(72, f"Project Falcon: Confidential Information Memorandum, page {k + 1}")], []]
        for para in rng.sample(CIM_TEXT, len(CIM_TEXT)):
            lines += wrap(para) + [[]]
        lines += wrap("Figures: " + ", ".join(f"{rng.randrange(1, 999):,}.{rng.randrange(10)}" for _ in range(12)) +
                      f". Phone tree extension 4417; part number 2145550147-B; ZIP 75201 only appears with the address.")
        d.pages.append(lines)
    d.terms = ["Project Falcon", "Brightline Logistics"]
    return d


def board(rng: random.Random) -> Doc:
    """Board minutes: prose names that no rule knows (rare first names), salaries in prose."""
    d = Doc("board")
    a, b, c = person(rng, rare=1.0), person(rng), person(rng)
    lines = [[(72, "Minutes of the Board of Directors")], []]
    lines += wrap(f"Present: {{name|{a}}}, {{name|{b}}} and {{name|{c}}}. The board approved the appointment of "
                  f"{{name|{b}}} as Controller at a base salary of {{salary|$165,000}} with a target bonus of 20%. "
                  f"{{name|{c}}} will be paid {{salary|$142,500}} a year. The board noted capital expenditure of $1,400,000 "
                  f"and a revolver draw of $3,000,000. Dr. {{name|{a.split()[1]}}} reported on safety: no lost-time incidents. "
                  f"Will Rogers Park was selected for the employee picnic on June 14, 2025. "
                  f"{{name|{a.split()[0]}}} asked that the next meeting be held in Raleigh.")
    d.pages.append(lines)
    return d


def corpus(seed: int = 7) -> list[Doc]:
    rng = random.Random(seed)
    docs = [census(rng), census(rng, 18), letter(rng), letter(rng), wire(rng), wire(rng), kyc(rng), kyc(rng), kyc(rng),
            cim(rng, 3), board(rng), board(rng)]
    for k, d in enumerate(docs):
        d.name = f"{k + 1:02d}-{d.name}"
    return docs


def long_doc(pages: int = 100, seed: int = 11) -> Doc:
    """A 100-page document for timing: CIM pages, with a census page and a letter every tenth page."""
    rng = random.Random(seed)
    d = Doc("long")
    while len(d.pages) < pages:
        d.pages += cim(rng, 8).pages + census(rng).pages + letter(rng).pages
    d.pages = d.pages[:pages]
    d.terms = ["Project Falcon", "Brightline Logistics"]
    return d


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    meta = {}
    for d in corpus():
        build(d, out / f"{d.name}.pdf")
        meta[d.name] = {"terms": d.terms, "truth": truth(d)}
    (out / "truth.json").write_text(json.dumps(meta, indent=1))


# ------------------------------------------------------------------------------- held-out set
# Written after the detector was tuned on corpus() above, with other templates, wording and traps,
# and run once for the figures in DECISIONS. Do not tune the detector against it.
H_FIRST = ["Wilhelmina", "Ezekiel", "Rosalind", "Cormac", "Imogen", "Dmitri", "Anjali", "Mateo", "Hollis", "Saoirse", "Brent", "Joanne",
           "Victor", "Mei", "Gustav", "Pilar", "Kwame", "Lorna", "Quentin", "Esme"]
H_LAST = ["Vandermeer", "Achebe", "Lockwood", "Szymanski", "Haddad", "Ellingsworth", "Quintero", "Marchetti", "Osei", "Brandvold",
          "Tremblay", "Kuznetsova", "Delgado", "Fitzwilliam", "Hargreave"]


def h_person(rng):
    return f"{rng.choice(H_FIRST)} {rng.choice(H_LAST)}"


def h_payroll(rng):
    """Payroll register: Last, First names; D.O.B.; plain salaries; masked SSNs; a hire date column."""
    d = Doc("payroll")
    cols = [36, 170, 250, 318, 392, 470]
    page = [[(36, "Payroll Register as of 30 September 2025")], [],
            [(cols[0], "Name (Last, First)"), (cols[1], "D.O.B."), (cols[2], "Start"), (cols[3], "Annual Salary"), (cols[4], "SS#"), (cols[5], "Dept")]]
    for _ in range(16):
        f, l = h_person(rng).split()
        page.append([(cols[0], f"{{name|{l}, {f}}}"), (cols[1], f"{{dob|{rng.randrange(1, 29)}.{rng.randrange(1, 13)}.{rng.randrange(1960, 2001)}}}"),
                     (cols[2], f"{rng.randrange(2010, 2025)}-0{rng.randrange(1, 9)}-1{rng.randrange(0, 9)}"),
                     (cols[3], f"{{salary|{rng.randrange(45, 240)}{rng.randrange(0, 10)}00}}"), (cols[4], f"{{ssn|{ssn(rng).replace('-', '')}}}"),
                     (cols[5], rng.choice(["Ops", "Sales", "Admin", "Field"]))])
    page += [[], [(36, "Effective date of the plan: 01/02/1980. Plan number 4012888888881881 is an internal code.")],
             [(36, f"Invoice 4{rng.randrange(10**14, 10**15)} paid; ticket 2145550147 closed; account manager line {{phone|1-800-555-0100}}.")]]
    d.pages.append(page)
    return d


def h_memo(rng):
    a, b, c = h_person(rng), h_person(rng), h_person(rng)
    d = Doc("memo")
    lines = [[(72, "MEMORANDUM")], [(72, f"TO: {{name|{a}}}")], [(72, f"FROM: {{name|{b}}}")], [(72, "RE: Project Harrier diligence call")], []]
    lines += wrap(f"Following our call, {{name|{c}}} confirmed that {{term|Corvane Medical}} will extend its supply contract. "
                  f"{{name|{c.split()[0]}}} can be reached at {{phone|+44 (0)20 7946 0{rng.randrange(100, 999)}}} or "
                  f"{{email|{c.split()[0].lower()}+deals@corvane-example.co.uk}}. {{term|Project Harrier}} remains on track. "
                  f"The landlord, Hollis Street Properties LLC, owns {{address|77 Wharf Road, London N1 7GR}}. "
                  f"Victor Capital Partners and Esme Holdings declined. Rosalind Avenue Retail Park is not part of the sale. "
                  f"Mr. {{name|{a.split()[1]}}} will circulate the draft SPA on 14 November 2025; closing is targeted for Q1 2026.")
    lines += [[], [(72, f"/s/ {{name|{b}}}")], [(72, f"cc: {{name|{h_person(rng)}}}")]]
    d.pages.append(lines)
    d.terms = ["Corvane Medical", "Project Harrier"]
    return d


def h_bank(rng):
    d = Doc("bankform")
    acct = f"{rng.randrange(1000, 9999)}-{rng.randrange(100000, 999999)}"
    lines = [[(72, "Direct Deposit Authorization")], [],
             [(72, f"Employee: {{name|{h_person(rng)}}}")],
             [(72, f"Bank routing (transit) no.: {{routing|{aba(rng)}}}")],
             [(72, f"Checking acct #: {{bank|{acct}}}")],
             [(72, f"Home: {{address|{rng.randrange(10, 999)} {rng.choice(['N', 'S', 'E', 'W'])} {rng.choice(['Elm', 'Oak', 'Pecan', 'Walnut'])} St, Apt 4B}}")],
             [(72, f"{{address|{rng.choice(CITIES)[0]}, Texas {rng.choice(CITIES)[2]}}}")],
             [(72, f"Cell {{phone|{rng.choice([214, 469])}/555-01{rng.randrange(10, 99)}}}")],
             [(72, f"Born {{dob|{rng.randrange(1, 28)} {rng.choice(['March', 'July', 'November'])} {rng.randrange(1962, 1999)}}} in Ohio.")],
             [(72, f"Passport: {{id|{rng.randrange(10**8, 10**9)}}}, expires 2031.")],
             [(72, f"Amex {{card|{(lambda x: x[:4] + ' ' + x[4:10] + ' ' + x[10:])(luhn_complete('34', 15, rng))}}}; "
                   f"IBAN {{iban|{iban('FR', '30006000011234567890189')}}}")],
             [], [(72, f"Signature ______________________   Date {rng.randrange(1, 13)}/{rng.randrange(1, 28)}/2025")]]
    d.pages.append(lines)
    return d


def h_cim(rng):
    d = Doc("hcim")
    text = ("Founded by brothers {name|Hollis} and {name|Quentin Lockwood} in 1994, the business now operates 11 depots. "
            "{name|Rosalind Achebe} became Chief Executive in 2019; she previously ran operations at Brent Industrial. "
            "Gustav Logistics, Victor Valley Supply and Joanne Street Partners are the three largest suppliers. "
            "Revenue for the twelve months to June 2025 was $64.3 million and EBITDA $11.9 million. "
            "The 2023 add-on of Pilar Engineering added $7.4 million of revenue. Headcount is 412 across Texas and Oklahoma. "
            "Contact the deal team at {phone|(972) 555-0133} for site visits, quoting reference 4532 0151 1283 0366.")
    for k in range(2):
        d.pages.append([[(72, f"{{term|Project Harrier}}, page {k + 1}")], []] + wrap(text))
    d.terms = ["Project Harrier"]
    return d


def holdout(seed: int = 101) -> list[Doc]:
    rng = random.Random(seed)
    docs = [h_payroll(rng), h_payroll(rng), h_memo(rng), h_memo(rng), h_bank(rng), h_bank(rng), h_cim(rng)]
    for k, d in enumerate(docs):
        d.name = f"h{k + 1:02d}-{d.name}"
    return docs
