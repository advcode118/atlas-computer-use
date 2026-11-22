import json, sys
from atlas.crawl import crawl
from atlas.sites import SITES
site = sys.argv[1]
r = crawl(site, SITES[site])
json.dump(r, open(f"data/crawl_{site}.json", "w"), indent=0)
print("DONE", site, len(r["pages"]), "pages", r["crawl_s"], "s")
