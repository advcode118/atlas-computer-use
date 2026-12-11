"""Public-suffix cases for the registrable domain of a host."""
import pytest

from atlas.compass.pageweb import registrable


@pytest.mark.parametrize("host,expected", [
    ("bbc.co.uk", "bbc.co.uk"),
    ("www.bbc.co.uk", "bbc.co.uk"),
    ("news.bbc.co.uk", "bbc.co.uk"),
    ("example.com.au", "example.com.au"),
    ("www.example.com.au", "example.com.au"),
    ("shop.example.com.au", "example.com.au"),
    ("example.com", "example.com"),
    ("WWW.Example.COM.", "example.com"),
    ("www.example.com", "example.com"),
    ("a.b.example.com", "example.com"),
    ("localhost", "localhost"),
    ("foo.localhost", "foo.localhost"),
    ("a.b.localhost", "b.localhost"),
    ("blogspot.com", "blogspot.com"),
    ("myblog.blogspot.com", "myblog.blogspot.com"),
    ("www.myblog.blogspot.com", "myblog.blogspot.com"),
    ("MyBlog.Blogspot.COM.", "myblog.blogspot.com"),
])
def test_registrable_public_suffixes(host, expected):
    assert registrable(host) == expected
