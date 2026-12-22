"""Draw assets/map.svg: an orienteering map with the demo's four saved steps as the course. Run once; the SVG is committed."""
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.ndimage import gaussian_filter

W, H, N, LEFT = 1460, 760, 4, 460  # LEFT: ground that sits under the headline card
rng = np.random.default_rng(11)
def field(s):
    f = gaussian_filter(rng.standard_normal((H // N + 60, W // N + 60)), s)[30:-30, 30:-30]
    return (f - f.min()) / (f.max() - f.min())
X, Y = np.meshgrid(np.linspace(-LEFT, W - LEFT, W // N), np.linspace(0, H, H // N))
land = field(17) * .75 + field(8) * .25
wood, open_ = field(13), field(15)

def path(poly, close):
    return "M" + "L".join(f"{x:.0f} {y:.0f}" for x, y in poly[::2]) + ("Z" if close else "")
def lines(f, levels):
    return ["".join(path(s, False) for s in segs if len(s) > 12) for segs in plt.contour(X, Y, f, levels).allsegs]
def fill(f, lo):
    c = plt.contourf(X, Y, f, [lo, 9]); out = ""
    for p in c.get_paths():
        out += "".join(path(s, True) for s in p.to_polygons() if len(s) > 14)
    return out

lv = np.linspace(.12, .9, 19); cs = lines(land, lv)
course = [(150, 610), (345, 330), (560, 520), (700, 215), (865, 430)]
names = ["Open the shop", "Tick Google", "Click Add to cart", "Read the subtotal"]
legs = ""
for (a, b), r0 in zip(zip(course, course[1:]), (34, 30, 30, 30)):
    d = np.hypot(b[0]-a[0], b[1]-a[1]); u = ((b[0]-a[0])/d, (b[1]-a[1])/d)
    legs += f"M{a[0]+u[0]*r0:.0f} {a[1]+u[1]*r0:.0f}L{b[0]-u[0]*34:.0f} {b[1]-u[1]*34:.0f}"
ang = np.arctan2(course[1][1]-course[0][1], course[1][0]-course[0][0])
tri = " ".join(f"{150+32*np.cos(ang+k*2.0944):.0f},{610+32*np.sin(ang+k*2.0944):.0f}" for k in range(3))
rings = "".join(f'<circle cx="{x}" cy="{y}" r="28"/>' for x, y in course[1:]) + '<circle cx="865" cy="430" r="20"/>'
off = [(150, 672, "middle"), (345, 280, "middle"), (560, 578, "middle"), (700, 165, "middle"), (865, 488, "middle")]
text = "".join(f'<text x="{x}" y="{y}" text-anchor="{t}">{s}</text>' for (x, y, t), s in zip(off, ["Your request", *names]))
svg = f'''<svg class="map" xmlns="http://www.w3.org/2000/svg" viewBox="{-LEFT} 0 {W} {H}" preserveAspectRatio="xMaxYMid slice" role="img" aria-label="An orienteering map. A dashed line wanders between the steps, the first run. A straight course joins them, the saved steps.">
<path class="open" d="{fill(open_, .60)}"/><path class="wood" d="{fill(wood, .64)}"/>
<path class="contour" d="{''.join(cs)}"/><path class="index" d="{''.join(cs[2::5])}"/>
<path class="lake" d="{fill(1-land, .80)}"/>
<path class="wander" d="M150 610C60 480 90 330 215 395S300 560 420 450 250 210 345 330C420 440 380 690 480 660S690 640 560 520C470 430 520 300 610 350S560 90 700 215C800 300 960 170 930 280S760 420 830 560 960 560 865 430"/>
<path class="legs" d="{legs}"/><polygon class="ring" points="{tri}"/><g class="ring">{rings}</g><g class="names">{text}</g></svg>'''
(Path(__file__).parent / "assets" / "map.svg").write_text(svg, encoding="utf-8", newline="\n")
print(len(svg))
