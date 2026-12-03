"""Regression tests for rate_doctors.py: the prose must agree with the computed numbers.

The bug that motivated these tests: `EXTRA_NOTES["avramenko_marina"]["verdict"]` said
"Крепкая середина рейтинга (5.0/10)" while the very same page showed "4.2/10" in the heading.
Hand-written numbers drift silently, so every figure in the notes is now a placeholder filled
from the calculation, and these tests compare the rendered markdown with doctor_ratings.json.
"""

import json
import re
from pathlib import Path

import pytest

import rate_doctors

OUTPUT = Path("output")
HEADING = re.compile(r"^## (\d+)\. (.+?) — (\d+\.\d)/10\s*$", re.MULTILINE)
BREAKDOWN = re.compile(r"Сумма (\d+)/12, штраф −(\d+), итог (\d+)/12 → \*\*(\d+\.\d)/10\*\*")
SCORE_IN_TEXT = re.compile(r"(\d+\.\d)/10")


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    """Run the real script into a scratch directory (no network, reads only output/*.json)."""
    out = tmp_path_factory.mktemp("ratings")
    assert rate_doctors.main([
        "--output-dir", str(out),
        "--profiles", "output/doctor_profiles.json",
        "--reviews-dir", "output",
    ]) == 0
    return out


def _scores(path: Path) -> dict[str, float]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {row["doctor"]: row["score_10"] for row in payload["ratings"]}


def _sections(text: str) -> list[tuple[float, str]]:
    """Split a detail report into (heading score, section body) pairs."""
    sections = []
    for chunk in re.split(r"^## (?=\d+\. )", text, flags=re.MULTILINE)[1:]:
        match = HEADING.match("## " + chunk.splitlines()[0] + "\n")
        if match:
            sections.append((float(match.group(3)), chunk))
    return sections


def _verdict(section: str) -> str:
    marker = "### Итог"
    if marker not in section:
        return ""
    tail = section.split(marker, 1)[1]
    return tail.split("Источники:", 1)[0]


@pytest.mark.parametrize("name", ["doctor_ratings.md", "top3_detail.md", "comparison_extra.md"])
def test_rendered_markdown_has_no_unfilled_placeholders(generated, name):
    text = (generated / name).read_text(encoding="utf-8")

    assert "{" not in text and "}" not in text, f"unfilled placeholder in {name}"


@pytest.mark.parametrize("name", ["top3_detail.md", "comparison_extra.md"])
def test_heading_scores_match_the_computed_ratings(generated, name):
    expected = _scores(generated / "doctor_ratings.json")
    text = (generated / name).read_text(encoding="utf-8")

    headings = HEADING.findall(text)
    assert headings, f"no headings parsed from {name}"
    for _rank, doctor, score in headings:
        assert float(score) == pytest.approx(expected[doctor]), f"{name}: {doctor}"


@pytest.mark.parametrize("name", ["top3_detail.md", "comparison_extra.md"])
def test_breakdown_arithmetic_matches_the_heading(generated, name):
    text = (generated / name).read_text(encoding="utf-8")

    for score, section in _sections(text):
        for raw, penalty, adjusted, printed in BREAKDOWN.findall(section):
            assert int(adjusted) == int(raw) - int(penalty)
            assert round(int(adjusted) / 12 * 10, 1) == float(printed)
            assert float(printed) == score, "the breakdown and the heading disagree"


@pytest.mark.parametrize("name", ["top3_detail.md", "comparison_extra.md"])
def test_verdict_never_contradicts_the_heading_score(generated, name):
    """The exact bug: a hand-written verdict quoting a different doctor's score."""
    text = (generated / name).read_text(encoding="utf-8")

    for score, section in _sections(text):
        for quoted in SCORE_IN_TEXT.findall(_verdict(section)):
            assert float(quoted) == score, (
                f"{name}: verdict quotes {quoted}/10 while the heading says {score}/10 — "
                f"section starts with {section.splitlines()[0][:80]!r}"
            )


@pytest.mark.parametrize("name", ["top3_detail.md", "comparison_extra.md"])
def test_committed_reports_are_in_sync_with_the_committed_json(name):
    """Catches stale committed artefacts without running the script (the failure mode of P2.1)."""
    expected = _scores(OUTPUT / "doctor_ratings.json")
    text = (OUTPUT / name).read_text(encoding="utf-8")

    for _rank, doctor, score in HEADING.findall(text):
        assert float(score) == pytest.approx(expected[doctor]), f"{name}: {doctor}"

    for score, section in _sections(text):
        for quoted in SCORE_IN_TEXT.findall(_verdict(section)):
            assert float(quoted) == score, (
                f"{name}: committed verdict quotes {quoted}/10 while the heading says {score}/10"
            )


def test_generation_is_idempotent(generated, tmp_path):
    assert rate_doctors.main([
        "--output-dir", str(tmp_path),
        "--profiles", "output/doctor_profiles.json",
        "--reviews-dir", "output",
    ]) == 0

    for name in ("doctor_ratings.md", "doctor_ratings.json", "doctor_ratings.csv", "top3_detail.md", "comparison_extra.md"):
        assert (generated / name).read_bytes() == (tmp_path / name).read_bytes(), name


def _fake_row() -> dict:
    return {
        "doctor": "Иванова Мария Петровна",
        "score_10": 8.3,
        "rank": 2,
        "raw_score": 11,
        "adjusted_raw": 10,
        "penalty": 1,
        "verified_avg_rating_5": 4.75,
        "review_count": 4,
        "assumed_reviews": 1,
        "experience_years": 12,
        "components": {key: 2 for key in "ABCDEF"},
    }


def _flatten(notes: dict) -> list[str]:
    values = []
    for value in notes.values():
        values.extend([value] if isinstance(value, str) else value)
    return values


@pytest.mark.parametrize("notes_map", [rate_doctors.TOP3_NOTES, rate_doctors.EXTRA_NOTES])
def test_every_note_formats_with_known_placeholders(notes_map):
    """A typo in a placeholder must fail here, even for doctors not currently rendered."""
    fields = rate_doctors.note_fields(_fake_row(), 18)

    for doctor_id, notes in notes_map.items():
        filled = rate_doctors.fill_notes(notes, fields)
        for text in _flatten(filled):
            assert "{" not in text and "}" not in text, f"{doctor_id}: {text[:80]}"


def test_notes_are_complete_for_every_expected_doctor():
    expected_keys = {"headline", "strengths", "risks", "questions", "verdict"}

    for doctor_id in rate_doctors.NEW_DOCTOR_IDS:
        assert doctor_id in rate_doctors.EXTRA_NOTES, doctor_id
        assert set(rate_doctors.EXTRA_NOTES[doctor_id]) == expected_keys, doctor_id


def test_unknown_placeholder_is_reported_not_ignored():
    with pytest.raises(ValueError, match="Unknown placeholder"):
        rate_doctors.fill_note("Оценка {no_such_field}/10", {"score_10": "8.3"})


def test_assumed_reviews_are_marked_in_quotes():
    assumed = rate_doctors._review_line(
        {"rating_5": 5.0, "layer": "extra", "date": "2026-01-01", "message": "Отличный врач", "rating_assumed": True},
        "✅",
    )
    numeric = rate_doctors._review_line(
        {"rating_5": 5.0, "layer": "main", "date": "2026-01-01", "message": "Отличный врач", "rating_assumed": False},
        "✅",
    )

    assert "rating_assumed" in assumed
    assert "условная" in assumed
    assert "условная" not in numeric


def test_penalty_sentence_is_built_from_the_ratings():
    penalized = [{"doctor": "Тарасова Татьяна Ивановна", "doctor_id": "tarasova_takyana", "penalty": 1}]
    clean = [{"doctor": "Ермакова Евгения Андреевна", "doctor_id": "ermakova_evgeniya", "penalty": 0}]

    assert "ни к кому не применён" in rate_doctors._penalty_sentence(clean)
    assert "Тарасова" in rate_doctors._penalty_sentence(penalized)
