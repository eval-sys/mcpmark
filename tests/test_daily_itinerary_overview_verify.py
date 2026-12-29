from types import SimpleNamespace

from tasks.notion.standard.japan_travel_planner.daily_itinerary_overview.verify import (
    verify,
)


def _heading(block_type: str, text: str) -> dict:
    return {
        "type": block_type,
        block_type: {"rich_text": [{"plain_text": text}]},
        "has_children": False,
    }


def _paragraph(text: str) -> dict:
    return {
        "type": "paragraph",
        "paragraph": {"rich_text": [{"plain_text": text}]},
        "has_children": False,
    }


def _todo(text: str, checked: bool) -> dict:
    return {
        "type": "to_do",
        "to_do": {
            "rich_text": [{"plain_text": text}],
            "checked": checked,
        },
        "has_children": False,
    }


def _make_db_row(name: str, city: str, day: str, visited: bool) -> dict:
    return {
        "properties": {
            "Name": {"type": "title", "title": [{"plain_text": name}]},
            "City": {"type": "select", "select": {"name": city}},
            "Day": {"type": "select", "select": {"name": day}},
            "Visited": {"type": "checkbox", "checkbox": visited},
        }
    }


def _make_fake_notion(
    *,
    overview_blocks: list[dict],
    main_blocks: list[dict] | None = None,
    db_rows: list[dict] | None = None,
    db_query_error: Exception | None = None,
    main_blocks_error: Exception | None = None,
):
    main_id = "main-page-id"
    overview_id = "overview-page-id"

    def retrieve_page(page_id: str):
        if page_id == main_id:
            return {"id": main_id}
        raise ValueError(f"Unknown page {page_id}")

    def search(query: str, filter: dict | None = None):
        obj_type = (filter or {}).get("value")
        if obj_type == "page" and query == "Daily Itinerary Overview":
            return {
                "results": [
                    {
                        "id": overview_id,
                        "parent": {"type": "page_id", "page_id": main_id},
                    }
                ]
            }
        return {"results": []}

    def list_children(block_id: str):
        if block_id == overview_id:
            return {"results": overview_blocks}
        if block_id == main_id:
            if main_blocks_error is not None:
                raise main_blocks_error
            return {"results": main_blocks or []}
        return {"results": []}

    def query_db(database_id: str):
        if db_query_error is not None:
            raise db_query_error
        return {"results": db_rows or []}

    return SimpleNamespace(
        pages=SimpleNamespace(retrieve=retrieve_page),
        search=search,
        blocks=SimpleNamespace(children=SimpleNamespace(list=list_children)),
        databases=SimpleNamespace(query=query_db),
    )


def _fabricated_overview_blocks() -> list[dict]:
    return [
        _heading("heading_1", "📅 Daily Itinerary Overview"),
        _heading("heading_2", "📊 Trip Summary"),
        _paragraph(
            "Total activities visited (from Day 1 to Day 3): 1\n"
            "Total activities visited: 1"
        ),
        _heading("heading_2", "🌅 Day 1"),
        _todo("FAKE_ACTIVITY - Nowhere", checked=True),
        _heading("heading_2", "🌆 Day 2"),
        _heading("heading_2", "🌃 Day 3"),
    ]


def test_fails_closed_when_travel_itinerary_database_is_missing():
    notion = _make_fake_notion(
        overview_blocks=_fabricated_overview_blocks(),
        main_blocks=[],
    )
    assert verify(notion, main_id="main-page-id") is False


def test_fails_closed_when_database_query_raises_exception():
    notion = _make_fake_notion(
        overview_blocks=_fabricated_overview_blocks(),
        main_blocks=[
            {
                "id": "itinerary-db-id",
                "type": "child_database",
                "child_database": {"title": "Travel Itinerary"},
                "has_children": False,
            }
        ],
        db_query_error=RuntimeError("Notion API unavailable"),
    )
    assert verify(notion, main_id="main-page-id") is False


def test_fails_closed_when_database_lookup_raises_exception():
    notion = _make_fake_notion(
        overview_blocks=_fabricated_overview_blocks(),
        main_blocks_error=RuntimeError("Transient network error"),
    )
    assert verify(notion, main_id="main-page-id") is False


def test_passes_when_overview_matches_travel_itinerary_database():
    overview_blocks = [
        _heading("heading_1", "📅 Daily Itinerary Overview"),
        _heading("heading_2", "📊 Trip Summary"),
        _paragraph("Total activities visited (from Day 1 to Day 3): 2"),
        _heading("heading_2", "🌅 Day 1"),
        _todo("Osaka Castle - Osaka", checked=True),
        _todo("Rikuro's Namba Main Branch - Osaka", checked=False),
        _heading("heading_2", "🌆 Day 2"),
        _todo("Fushimi Inari Shrine - Kyoto", checked=True),
        _heading("heading_2", "🌃 Day 3"),
        _todo("Nara Park - Nara", checked=False),
    ]
    db_rows = [
        _make_db_row("Osaka Castle", "Osaka", "Day 1", visited=True),
        _make_db_row("Rikuro’s Namba Main Branch", "Osaka", "Day 1", visited=False),
        _make_db_row("Fushimi Inari Shrine", "Kyoto", "Day 2", visited=True),
        _make_db_row("Nara Park", "Nara", "Day 3", visited=False),
    ]
    notion = _make_fake_notion(
        overview_blocks=overview_blocks,
        main_blocks=[
            {
                "id": "itinerary-db-id",
                "type": "child_database",
                "child_database": {"title": "Travel Itinerary"},
                "has_children": False,
            }
        ],
        db_rows=db_rows,
    )
    assert verify(notion, main_id="main-page-id") is True
