import random
import uuid
from typing import Any

import pytest

from app.bff.meal_plans import build_meal_plan_week, build_meal_plans_view
from app.shared.errors import SERVICE_UNAVAILABLE_MESSAGE, AppError

CALORIES = {"breakfast": 400, "lunch": 600, "dinner": 750}


def _make_job_payload(job_id: uuid.UUID | None = None, status: str = "queued") -> dict[str, Any]:
    return {
        "id": str(job_id or uuid.uuid4()),
        "status": status,
        "meal_plan_id": None,
        "error": None,
        "created_at": "2026-01-01T12:00:00Z",
    }


def _make_plan_summary(plan_id: uuid.UUID | None = None) -> dict[str, Any]:
    return {
        "id": str(plan_id or uuid.uuid4()),
        "title": "Sample Week Plan",
        "dietary_preferences": ["vegetarian"],
        "servings": 2,
        "created_at": "2026-01-01T12:00:00Z",
    }


def _make_entries(*, linked_recipe_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for day in range(1, 8):
        for meal in ("breakfast", "lunch", "dinner"):
            recipe_id = (
                str(linked_recipe_id)
                if (day == 1 and meal == "breakfast" and linked_recipe_id)
                else None
            )
            entries.append(
                {
                    "id": str(uuid.uuid4()),
                    "day": day,
                    "meal": meal,
                    "title": f"Day {day} {meal.title()}",
                    "description": f"Tasty {meal} for day {day}.",
                    "recipe_id": recipe_id,
                    "calories_per_serving": CALORIES[meal],
                }
            )
    return entries


def test_ac_plan_10_build_meal_plans_view_combines_page_and_active_job() -> None:
    """AC-PLAN-10, PLAN-18: combines one page of plans with active job or None."""
    plan = _make_plan_summary()
    job = _make_job_payload(status="running")
    plans_data = {"items": [plan], "page": 1, "page_size": 20, "total": 1}

    view_with_job = build_meal_plans_view(plans_data, {"job": job})
    assert len(view_with_job.plans.items) == 1
    assert str(view_with_job.plans.items[0].id) == plan["id"]
    assert view_with_job.active_job is not None
    assert str(view_with_job.active_job.id) == job["id"]
    assert view_with_job.active_job.status.value == "running"

    view_without_job = build_meal_plans_view(plans_data, {"job": None})
    assert view_without_job.plans.total == 1
    assert view_without_job.active_job is None


@pytest.mark.parametrize(
    ("plans_data", "active_job_data"),
    [
        ({"items": "bad"}, {"job": None}),
        ("not-a-dict", {"job": None}),
        ({"items": [], "page": 1, "page_size": 20, "total": 0}, {}),
        ({"items": [], "page": 1, "page_size": 20, "total": 0}, {"job": {"bad": True}}),
    ],
)
def test_build_meal_plans_view_rejects_malformed_upstream_payload(
    plans_data: Any,
    active_job_data: Any,
) -> None:
    """PLAN-18: malformed upstream page or active-job bodies return 503 service_unavailable."""
    with pytest.raises(AppError) as exc_info:
        build_meal_plans_view(plans_data, active_job_data)
    assert exc_info.value.status_code == 503
    assert exc_info.value.code == "service_unavailable"
    assert exc_info.value.message == SERVICE_UNAVAILABLE_MESSAGE


def test_ac_plan_10_build_meal_plan_week_orders_scrambled_entries_into_7_days() -> None:
    """AC-PLAN-10, PLAN-19: arranges 21 entries into days 1..7 with breakfast, lunch, dinner."""
    linked_recipe_id = uuid.uuid4()
    summary = _make_plan_summary()
    entries = _make_entries(linked_recipe_id=linked_recipe_id)
    by_slot = {(entry["day"], entry["meal"]): entry for entry in entries}
    random.Random(42).shuffle(entries)

    week = build_meal_plan_week({**summary, "entries": entries})
    assert str(week.id) == summary["id"]
    assert week.title == summary["title"]
    assert week.servings == 2
    assert [day.day for day in week.days] == [1, 2, 3, 4, 5, 6, 7]

    for day in week.days:
        for slot in ("breakfast", "lunch", "dinner"):
            expected = by_slot[(day.day, slot)]
            actual = getattr(day, slot)
            assert str(actual.entry_id) == expected["id"]
            assert actual.title == expected["title"]
            assert actual.description == expected["description"]
            assert actual.calories_per_serving == expected["calories_per_serving"]
            expected_recipe = (
                str(linked_recipe_id) if (day.day == 1 and slot == "breakfast") else None
            )
            assert (str(actual.recipe_id) if actual.recipe_id else None) == expected_recipe


def test_cal_03_day_total_adds_three_meals_and_is_unknown_when_one_is_missing() -> None:
    """CAL-03: a day's total is one serving of each meal, or null when an estimate is missing."""
    entries = _make_entries()
    next(e for e in entries if e["day"] == 2 and e["meal"] == "lunch")["calories_per_serving"] = (
        None
    )
    week = build_meal_plan_week({**_make_plan_summary(), "entries": entries})
    assert [day.calories_per_person for day in week.days] == [1750, None, *[1750] * 5]


def test_build_meal_plan_week_rejects_duplicate_slot_missing_slot_and_wrong_count() -> None:
    """PLAN-19: rejects duplicate (day, meal), missing slots, wrong count, and bad payloads."""
    summary = _make_plan_summary()

    # Duplicate slot (21 items total: day 7 dinner replaced with another day 1 breakfast).
    dup_entries = _make_entries()
    dup_entries[-1] = {**dup_entries[0], "id": str(uuid.uuid4())}
    with pytest.raises(AppError) as dup_exc:
        build_meal_plan_week({**summary, "entries": dup_entries})
    assert dup_exc.value.status_code == 503
    assert dup_exc.value.code == "service_unavailable"

    # Missing slot (20 items total).
    short_entries = _make_entries()[:-1]
    with pytest.raises(AppError) as short_exc:
        build_meal_plan_week({**summary, "entries": short_entries})
    assert short_exc.value.status_code == 503
    assert short_exc.value.code == "service_unavailable"

    # Completely malformed body.
    with pytest.raises(AppError) as bad_exc:
        build_meal_plan_week({"id": "not-a-uuid"})
    assert bad_exc.value.status_code == 503
    assert bad_exc.value.code == "service_unavailable"
