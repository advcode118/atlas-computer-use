"""A task in other words goes by a saved route without a model only when nothing in it can mean another thing."""
from __future__ import annotations

import pytest

from compass.fields import kind_of
from compass.reworded import runs, values_for

SHOP = "https://shop.example/"
PRICE = ("On https://shop.example/ search for the product {product}, open its page and tell me its price", {"product": "Kettle"})
SIZE = ("On https://shop.example/ search for the weapon {weapon}, open its page and tell me its magazine size", {"weapon": "Boltor"})
BORN = ("On https://shop.example/ search for the poet {poet}, open the page and tell me the year of birth", {"poet": "Emily Dickinson"})
FORMED = ("On https://shop.example/ search for the band {band}, open its page and tell me the year it was formed", {"band": "Moonspell"})
FOUNDED = ("On https://shop.example/ search for the company {company} and tell me the date it was incorporated on", {"company": "GREGGS PLC"})
BEAT = ("On https://shop.example/ open the final of {year} and tell me which team {team} beat", {"year": "1990", "team": "Leeds"})
IT_BEAT = ("On https://shop.example/ find the team {team} and tell me which team it beat", {"team": "Leeds"})
ROT = ("On https://shop.example/ encode the text {text} and tell me the encoded text", {"text": "Compass"})
GEARS = ("On https://shop.example/ tell me the ratio for a chainring with {a} teeth and a sprocket with {b} teeth", {"a": "50", "b": "17"})
DEGREES = ("On https://shop.example/ convert {n} degrees Celsius to Fahrenheit and tell me the degrees", {"n": "85"})


def _ask(saved, task, **more):
    said, was = saved
    skill = {"summary": said, "params": list(was), "kinds": {k: kind_of(v) for k, v in was.items()}, "steps": [], "start_url": SHOP, **more}
    return values_for(skill, task, "shop.example")


@pytest.mark.parametrize(("saved", "task", "values"), [
    (PRICE, "Go to https://shop.example/, look up the item Copper Pan and report the price on its page", {"product": "Copper Pan"}),
    (PRICE, "what's the price of the Toaster on https://shop.example/", {"product": "Toaster"}),
    (SIZE, "Go to https://shop.example/, find Soma Prime and report the magazine size", {"weapon": "Soma Prime"}),
    (BORN, "Go to https://shop.example/, look up the poet Elizabeth Bishop and report the year the poet was born", {"poet": "Elizabeth Bishop"}),
    (BORN, "look up Rainer Maria Rilke on https://shop.example/ and tell me the year of birth", {"poet": "Rainer Maria Rilke"}),
    (FOUNDED, "when was DUNELM GROUP PLC incorporated? look it up on https://shop.example/", {"company": "DUNELM GROUP PLC"}),
    (GEARS, "Report the ratio for a chainring with 53 teeth and a sprocket with 19 teeth on https://shop.example/", {"a": "53", "b": "19"}),
])
def test_the_same_asked_in_other_words(saved, task, values):
    assert _ask(saved, task) == values


@pytest.mark.parametrize(("saved", "task"), [
    # a word that the route knows nothing of
    (PRICE, "Go to https://shop.example/, find the refurbished Kettle and report the price"),
    (PRICE, "Go to https://shop.example/, find the Kettle and report the price without tax"),
    (PRICE, "Go to https://shop.example/, find the Kettle and report the old price"),
    (PRICE, "Report the price of two Kettle Pro on https://shop.example/"),
    (PRICE, "Report the lowest price of the Kettle on https://shop.example/"),
    (PRICE, "Is the price of the Kettle not on https://shop.example/?"),
    (PRICE, "Report the price of the Kettle and the Toaster on https://shop.example/"),
    (PRICE, "Report the price and rating of the Kettle on https://shop.example/"),
    (PRICE, "Report the number of the price of the Kettle on https://shop.example/"),
    # part of the fact, another fact, or the same words the other way round
    (SIZE, "Go to https://shop.example/, find Soma Prime and report its size"),
    (SIZE, "Go to https://shop.example/, find Soma Prime and report its magazine"),
    (SIZE, "Go to https://shop.example/, find Soma Prime and report the size of its magazine cover"),
    (BORN, "where was Elizabeth Bishop born? https://shop.example/ has it"),
    (BORN, "Go to https://shop.example/, find Elizabeth Bishop and report the date of birth"),
    (FORMED, "report the year Moonspell formed Orphaned Land on https://shop.example/"),
    (FOUNDED, "where was DUNELM GROUP PLC incorporated? https://shop.example/"),
    (BEAT, "Report which team beat Arsenal in the final of 1991 on https://shop.example/"),
    (IT_BEAT, "Report which team beat Arsenal on https://shop.example/"),
    (IT_BEAT, "Find Arsenal and report which team beat it on https://shop.example/"),
    (DEGREES, "Report the degrees that 41 degrees Fahrenheit are in Celsius on https://shop.example/"),
    (DEGREES, "Convert 41 degrees Fahrenheit to Celsius and report the degrees on https://shop.example/"),
    # where the name begins or ends is not clear
    (ROT, "encode the text Hello you and report the encoded text on https://shop.example/"),
    (ROT, "encode the text Hello compass and report the encoded text on https://shop.example/"),
    (ROT, "encode the text my Hello and report the encoded text on https://shop.example/"),
    (ROT, "encode the text \"Hello\" twice and report the encoded text on https://shop.example/"),
    (ROT, "Encode Hello and report the encoded text on https://shop.example/"),
    (ROT, "encode the text Hello, World and report the encoded text on https://shop.example/"),
    (ROT, "encode the text -5 and report the encoded text on https://shop.example/"),
    (ROT, "encode the text Wendy's and report the encoded text on https://shop.example/"),
    (GEARS, "Report the ratio for 19 sprocket teeth and 53 chainring teeth on https://shop.example/"),
    (GEARS, "Report the ratio for a sprocket with 53 teeth and a chainring with 19 teeth on https://shop.example/"),
    (GEARS, "Report the ratio for 53 and 19 teeth, chainring and sprocket, on https://shop.example/"),
    (GEARS, "Report the ratio for a 53/19 chainring and sprocket on https://shop.example/"),
    (PRICE, "Report the price of 1500 on https://shop.example/"),  # a number where a name was
])
def test_in_doubt_it_says_nothing(saved, task):
    assert _ask(saved, task) is None


def test_a_route_that_does_something_or_holds_a_secret_is_left_to_the_router():
    task = "Go to https://shop.example/, find the Toaster and report the price"
    assert _ask(PRICE, task) == {"product": "Toaster"}
    assert _ask(PRICE, task, secret_params=["product"]) is None
    assert _ask(PRICE, task, fixed=["second"]) is None
    assert _ask(PRICE, task, steps=[{"verb": "click", "target": {"name": "Add to cart"}, "sends": True}]) is None


def test_where_names_stand():
    text = "find Virgil van Dijk and the Nokia 7 in the IUCN list"
    assert [text[a:b] for a, b in runs(text, "the IUCN status of {x}")] == ["Virgil van Dijk", "Nokia 7"]
    assert runs("who won the World Series 1988", "who won the World Series of {year}") is None
    assert runs("Find Dalmatian", "Find {breed}") is None and runs("find Dalmatian", "Find {breed}") == [(5, 14)]
