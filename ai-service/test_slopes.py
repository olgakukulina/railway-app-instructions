from appendices_builder import _slope_plan, prepare_slope_review


def test_slope_review():
    passport = {
        "section_1_general_characteristics": {"1.6": {"path_lengths": {
            "available": True, "data": {"paths": [
                {"path_number": "6", "length_full_m": 100},
                {"path_number": "65", "length_full_m": 100},
            ]},
        }}},
        "profiles": [{"paths": ["6"], "segments": [
            {"grade": -2, "length": 45}, {"grade": 3, "length": 55},
        ]}],
    }
    assert [row["slope"] for row in prepare_slope_review(passport)] == [3, None]
    profile = _slope_plan(passport, "6", "A", "B", "100")
    assert profile["from_drawing"] and len(profile["rows"]) == 2
    passport["track_slopes"] = {"65": 2.5}
    manual = _slope_plan(passport, "65", "A", "B", "100")
    assert manual["max_slope"] == 2.5 and manual["norms"][2]["shoes"] == 2
    assert _slope_plan(passport, "6", "A", "B", "100") == profile
    passport["track_slopes"]["6"] = 0
    assert _slope_plan(passport, "6", "A", "B", "100")["max_slope"] == 0
    passport["track_slopes"]["6"] = None
    assert _slope_plan(passport, "6", "A", "B", "100") is None


if __name__ == "__main__":
    test_slope_review()
    print("ok")
