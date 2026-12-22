import pytest

from compass.fields import as_field


@pytest.mark.parametrize("kind, said, held", [
    ("date", "24 December 2026", "2026-12-24"), ("date", "Thu, Dec 24th, 2026", "2026-12-24"), ("date", "24/12/2026", "2026-12-24"),
    ("date", "12/24/2026", "2026-12-24"), ("date", "2026-12-24", "2026-12-24"), ("date", "5/5/2026", "2026-05-05"), ("date", "1st of March 2027", "2027-03-01"),
    ("date", "Sept 3, 2026", "2026-09-03"), ("time", "2:30 pm", "14:30"), ("time", "14:30", "14:30"), ("time", "9am", "09:00"), ("time", "12 am", "00:00"),
    ("datetime-local", "24 December 2026 at 2:30 pm", "2026-12-24T14:30"), ("datetime-local", "2026-12-24T14:30", "2026-12-24T14:30"),
    ("datetime-local", "24/12/2026 14:30", "2026-12-24T14:30"), ("month", "December 2026", "2026-12"), ("month", "2026-12", "2026-12"),
    ("number", "1,500", "1500"), ("number", "1.5", "1.5"), ("text", "24 December 2026", "24 December 2026"), ("date", "", "")])
def test_a_value_as_people_write_it_in_the_form_the_box_takes(kind, said, held):
    assert as_field(kind, said) == held


@pytest.mark.parametrize("kind, said", [("date", "03/04/2026"), ("date", "24 December"), ("date", "31 February 2026"), ("date", "tomorrow"),
                                        ("time", "25:00"), ("time", "13 pm"), ("time", "soon"), ("datetime-local", "24 December 2026")])
def test_an_unclear_value_is_not_guessed(kind, said):
    with pytest.raises(ValueError):
        as_field(kind, said)
