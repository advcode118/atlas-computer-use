"""Everything a long task names counts when Compass picks what it shows of a long page, the last words too."""
from compass.actions import excerpt, task_words

TASK = ("In the results of the Regional Lantern Parade from 2000 to 2019, take the year in which the Oldport crew scored its highest points total. "
        "In the individual results of that same year, what was the overall rank of the best-placed walker from Veldmark? Answer with the rank number.")


def test_a_long_page_shows_the_lines_about_what_the_end_of_a_long_task_names():
    rows = [f"Walker {chr(65 + i % 26)}{'aeiou'[i % 5]}n\n{'Veldmark' if i == 283 else 'Oldport' if i % 60 == 50 else 'Elsewhere'}\n{i}" for i in range(600)]
    shown = excerpt("\n".join(rows), task_words(TASK), 3000)
    assert "Veldmark\n283" in shown and "Oldport\n290" in shown


def test_the_words_of_a_whole_page_pasted_as_a_task_stay_few():
    assert len(task_words(" ".join(f"word{i}" for i in range(5000)))) <= 60
