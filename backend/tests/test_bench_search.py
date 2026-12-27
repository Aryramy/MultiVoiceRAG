"""The comparison of ways to search (tests/bench_search.py), without the search model."""

from app.adapters.embeddings import FakeEmbedder
from app.ingestion.chunking import passages
from app.ingestion.inspect_file import MAX_PAGES
from app.ingestion.parse_file import extract
from tests import bench_search, fleet_set, table_crowd
from tests.test_table_search import holds


def test_the_plans_are_read_row_by_row(tmp_path):
    names = [row[0] for plan in fleet_set.PLANS for row in plan.own.rows]
    names += [name for plan in fleet_set.PLANS for name in plan.own_other]
    assert len(set(names)) == len(names) == 320
    for number in range(len(fleet_set.SHARED)):
        for arabic in (False, True):
            values = [p.shared.rows[number] for p in fleet_set.PLANS if p.arabic == arabic]
            assert len(set(values)) == len(values)
    for plan in (fleet_set.PLANS[0], fleet_set.PLANS[-1]):
        path = tmp_path / "plan.docx"
        path.write_bytes(plan.docx())
        _, items = extract(path, "docx", 1, MAX_PAGES)
        cut = [p.text for item in items for p in passages(item["text"])]
        for row in plan.own.rows + plan.shared.rows:
            assert sum(holds(text, row) for text in cut) == 1, row


def test_no_name_is_in_both_crowds():
    services = {row[0].lower() for a in table_crowd.AGREEMENTS for row in a.own.rows}
    services |= {name.lower() for pair in table_crowd.SHARED for name in pair}
    tasks = {row[0].lower() for p in fleet_set.PLANS for row in p.own.rows + p.shared.rows}
    assert not services & tasks


def test_smaller_passages_keep_every_row_and_the_title():
    text = "2. Tasks\n| a |\n| b |\n| c |\n| d |"
    assert bench_search.smaller(text, 3) == ["2. Tasks\n| a |\n| b |\n| c |", "2. Tasks\n| d |"]
    assert bench_search.smaller(text, 0) == [text]
    assert bench_search.smaller("No table here.", 3) == ["No table here."]


async def test_places_are_kept_for_the_other_language():
    english = [
        bench_search.Passage(f"en{n}", "Plan", f"brake check number {n}", "en") for n in range(8)
    ]
    arabic = [bench_search.Passage("ar", "خطة", "فحص المكابح brake check", "ar")]
    embedder = FakeEmbedder()
    vectors = bench_search.Vectors(embedder)
    question = "brake check"
    asked = (await vectors.of([question], questions=True))[0]
    for reserve, expected in ((0, 0), (2, 1)):
        index = bench_search.Index(bench_search.Way(reserve=reserve), embedder.thresholds)
        await index.fill(english + arabic, vectors)
        given = [index.passages[n] for n in index.given(question, asked)]
        assert len(given) == 6
        assert sum(p.language == "ar" for p in given) == expected
