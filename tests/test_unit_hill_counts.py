"""Unit tests for chronological hill bag numbering (issue #133)."""

from __future__ import annotations

import prebuild


def test_compress_number_ranges():
    assert prebuild.compress_number_ranges([]) == ""
    assert prebuild.compress_number_ranges([7]) == "#7"
    assert prebuild.compress_number_ranges([38, 35, 36, 37]) == "#35\u201338"
    assert prebuild.compress_number_ranges([12, 14, 15]) == "#12, #14\u201315"
    assert prebuild.compress_number_ranges([1, 3, 5, 6, 7, 9]) == "#1, #3, #5\u20137, #9"
    assert prebuild.compress_number_ranges([4, 4, 5]) == "#4\u20135"


def test_first_ascent_keys_and_bag_numbers_ordering():
    extras = [(10, "2020-01-01"), (11, "2024-03-02")]
    posts = [
        ("2024-03-02", [12, 11]),  # same day as extra for 11: extra wins (earlier key)
        ("2024-05-01", [14, 13, 12]),  # in-walk order 14 before 13; 12 is a repeat
        ("2024-05-01", [15]),  # same day, later post
        ("2025-01-01", [10, 16]),  # 10 is a repeat of a pre-blog ascent
    ]
    keys = prebuild.first_ascent_keys(extras, posts)
    assert keys[11][1] == 0  # first ascent came from ascents_extra
    assert keys[12][1:3] == (1, 0)
    assert keys[10][1] == 0

    members = {"M": [10, 11, 12, 13, 14, 15, 16, 99], "C": [13, 16]}
    nums = prebuild.compute_bag_numbers(keys, members)
    # chronological: 10 (2020), 11 (extra, 2024-03-02), 12 (post 0), 14, 13 (post 1 order), 15, 16
    assert nums["M"] == {10: 1, 11: 2, 12: 3, 14: 4, 13: 5, 15: 6, 16: 7}
    assert 99 not in nums["M"]  # never climbed
    assert nums["C"] == {13: 1, 16: 2}


def test_bag_numbers_tiebreak_is_stable_by_hill_id():
    keys = {5: ("2024-01-01", 1, 0, 0), 3: ("2024-01-01", 1, 0, 0)}
    assert prebuild.compute_bag_numbers(keys, {"X": [5, 3]}) == {"X": {3: 1, 5: 2}}


def test_hill_list_singular():
    assert prebuild.hill_list_singular({"name": "Munros"}) == "Munro"
    assert prebuild.hill_list_singular({"name": "Munro Tops"}) == "Munro Top"
    assert prebuild.hill_list_singular({"name": "Wainwrights", "singular": "Wainwright fell"}) == "Wainwright fell"
    assert prebuild.hill_list_singular({"name": "Furths"}) == "Furth"
