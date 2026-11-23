import difflib


def compute_typing(expected: str, actual: str, elapsed_s: float) -> dict:
    expected_norm = expected.strip()
    actual_norm = actual.strip()
    words = max(len(expected_norm), 1) / 5.0
    minutes = elapsed_s / 60.0
    wpm = words / minutes if minutes > 0 else 0.0

    ratio = difflib.SequenceMatcher(None, expected_norm, actual_norm).ratio()
    accuracy = round(ratio * 100, 1)

    min_plausible_s = max(1.0, len(expected_norm) / 20.0)
    pasted = bool(wpm > 150 or elapsed_s < min_plausible_s)

    return {
        "wpm": round(wpm, 1),
        "accuracy": accuracy,
        "pasted": pasted,
        "elapsed_s": round(elapsed_s, 1),
    }


def grade_quiz(question: dict, choice_value: str) -> bool:
    correct = question.get("correct")
    return str(correct) == str(choice_value)
