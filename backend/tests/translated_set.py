"""Questions with a person's translation, to measure the search in the other language (D121).

Nearly all come from the invented agreements (`table_crowd`) and maintenance plans (`fleet_set`),
where every service has a name in both languages. So the best a translation can do is known, and
can be measured without asking a model. Written before any run, not to be changed to fit one.

- own: a service or task that one document has, among many that look alike.
- named: one that many documents have, naming the library or depot. Its name must be translated
  too, so across languages these are reported and have no mark (set aside before, F039).
- follow_up: the second question of a conversation, about a document in the other language.
"""

from dataclasses import dataclass

from tests import fleet_set, table_crowd
from tests.test_table_search import SERVICES

AGREEMENTS, PLANS = "agreements", "plans"


@dataclass(frozen=True)
class Asked:
    id: str
    # Which documents are searched, and the place of the right one among them.
    group: str
    doc: int
    kind: str
    # "en", "ar", or the question's language and the document's: "ar->en".
    direction: str
    question: str
    # The question in the other language, as a person would put it.
    ideal: str
    row: tuple[str, ...]
    earlier: tuple[str, ...] = ()
    # The complete question, for a follow-up.
    complete: str = ""

    @property
    def language(self) -> str:
        return self.direction[:2]


def _service(language: str, form: int, name: str) -> str:
    return SERVICES[language][form].format(name.lower())


def _agreements() -> list[Asked]:
    asked = []
    for d, agreement in enumerate(table_crowd.AGREEMENTS):
        here, there = ("ar", "en") if agreement.arabic else ("en", "ar")
        across = f"{there}->{here}"

        def add(kind, direction, n, question, ideal, row, d=d, **more):
            name = f"a{d}-{kind}-{direction}-{n}"
            asked.append(Asked(name, AGREEMENTS, d, kind, direction, question, ideal, row, **more))

        rows, others = agreement.own.rows, agreement.other_names
        for n in range(0, table_crowd.ROWS, 4):
            form = n // 4 % 2
            a, b = _service(here, form, rows[n][0]), _service(there, form, others[n])
            add("own", here, n, a, b, rows[n])
            add("own", across, n, b, a, rows[n])
        english, arabic = table_crowd.LIBRARIES[d]
        library = {"en": f"{english} Library", "ar": f"مكتبة {arabic}"}
        for n, row in list(enumerate(agreement.shared.rows))[::3]:
            put = {
                "en": SERVICES["en"][n % 2].format(
                    f"{table_crowd.SHARED[n][0]} at the {library['en']}"
                ),
                "ar": SERVICES["ar"][n % 2].format(
                    f"{table_crowd.SHARED[n][1]} في {library['ar']}"
                ),
            }
            add("named", here, n, put[here], put[there], row)
            add("named", across, n, put[there], put[here], row)
        # "How long does flag repair take?" "And what is the fee for it?"
        # "What is the fee for flag repair?" "And for sofa cleaning?"
        fee = {"en": "And what is the fee for it?", "ar": "وكم رسومها؟"}[there]
        add(
            "follow_up", across, 1, fee, _service(here, 1, rows[1][0]), rows[1],
            earlier=(_service(there, 0, others[1]),), complete=_service(there, 1, others[1]),
        )  # fmt: skip
        also = {"en": "And for {}?", "ar": "وماذا عن خدمة {}؟"}[there].format(others[3].lower())
        add(
            "follow_up", across, 3, also, _service(here, 1, rows[3][0]), rows[3],
            earlier=(_service(there, 1, others[2]),), complete=_service(there, 1, others[3]),
        )  # fmt: skip
    return asked


def _plans() -> list[Asked]:
    asked = []
    for d, plan in enumerate(fleet_set.PLANS):
        # Each question comes twice in a row: in the plan's language, then in the other one.
        questions = fleet_set.questions(plan)
        for n in range(0, len(questions), 2):
            for (kind, direction, text, row), (_, _, ideal, _) in (
                (questions[n], questions[n + 1]),
                (questions[n + 1], questions[n]),
            ):
                name = f"p{d}-{kind}-{direction}-{n // 2}"
                asked.append(Asked(name, PLANS, d, kind, direction, text, ideal, row))
    return asked


ASKED = [*_agreements(), *_plans()]
BY_ID = {a.id: a for a in ASKED}
