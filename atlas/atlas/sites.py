"""Per-site first-visit settings: where to start, what to stay inside, what to type into search boxes.

This is the only site-specific input. It mirrors Spider's `--input query=lamp`: a person (or an agent) says where
to start and gives a sample value. Everything else is discovered.
"""
SITES = {
    "books.toscrape.com": {
        "base_url": "https://books.toscrape.com/",
        "seeds": ["https://books.toscrape.com/index.html"],
        "allow": r"^https://books\.toscrape\.com/",
        "deny": r"\.(jpg|png|css|js)$",
        "max_pages": 34,
        "per_shape": 5,
        "probe_terms": [],
        "delay_s": 0.5,
    },
    "en.wikipedia.org": {
        "base_url": "https://en.wikipedia.org/",
        "seeds": [
            "https://en.wikipedia.org/wiki/Main_Page",
            "https://en.wikipedia.org/wiki/Ada_Lovelace",
            "https://en.wikipedia.org/wiki/Category:English_mathematicians",
            "https://en.wikipedia.org/wiki/Python_(programming_language)",
            "https://en.wikipedia.org/wiki/Tokyo",
        ],
        "allow": r"^https://en\.wikipedia\.org/wiki/",
        # Keep articles, categories and the main page; skip meta namespaces, talk pages and file pages.
        "deny": r"/wiki/(Special|Talk|User|User_talk|Wikipedia|Wikipedia_talk|File|File_talk|Help|Help_talk|Template|Template_talk|Portal|Portal_talk|Module|Draft|MediaWiki|Category_talk|TimedText)[:]|[?&](action|oldid|diff|printable)=",
        "max_pages": 30,
        "per_shape": 12,
        # one exact title (redirects to the article) + two free-text queries (land on a results page)
        "probe_terms": ["Alan Turing", "history of chess openings", "largest desert lakes"],
        "delay_s": 1.0,
    },
}
