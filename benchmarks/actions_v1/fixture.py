"""A small local shop with real server state, for offline action tests and dev runs.

Every write is logged (method, path, form) so a grader can tell a right action from an extra one. ``variant=1``
renames buttons and reorders the page, to test that checks catch a changed page and repair takes over.
"""
from __future__ import annotations

import html
import http.server
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, quote_plus, urlsplit

PRODUCTS = [
    ("p1", "Trail Backpack", 49.00), ("p2", "Steel Bottle", 18.50), ("p3", "Wool Socks", 12.00),
    ("p4", "Head Torch", 27.25), ("p5", "Rain Jacket", 89.90), ("p6", "Camp Mug", 9.75),
]
TROUBLE: dict[str, list[int]] = {}  # path -> the errors its next requests are answered with
EXTRA_PAGES = {
    # links with no address, made into buttons by a script (jQuery shops)
    "/sweets": ("Sweets", "<style>a.add{cursor:pointer}</style><div><h4>Nerds</h4><a class=add data-p=0.60>Add to basket</a></div>"
                          "<div><h4>Bon Bons</h4><a class=add data-p=1.00>Add to basket</a></div><p id=t>Basket is empty</p><script>"
                          "document.querySelectorAll('a.add').forEach(function(a){a.addEventListener('click',function(){document."
                          "getElementById('t').textContent='Basket total: $'+a.dataset.p})})</script>"),
    # drawings with a click handler and no hand cursor, as in a Vue shop, on a page that reports to a visitor counter
    "/cups": ("Cups", "<ul id=m></ul><p id=t>Total: $0.00</p><script>[['Latte','$4.00'],['Mocha','$5.00']].forEach(function(c){"
                      "var li=document.createElement('li');li.innerHTML='<h4>'+c[0]+' '+c[1]+'</h4><div class=w><div aria-label='+c[0]+"
                      "'><div>steamed milk</div></div></div>';li.querySelector('.w').onclick=function(){document.getElementById('t')"
                      ".textContent='Total: '+c[1]};document.getElementById('m').appendChild(li)});"
                      "fetch('http://localhost:'+location.port+'/g/collect',{method:'POST',mode:'no-cors',body:'x'})</script>"),
    # buttons made of plain <div>s, and checkboxes hidden under a styled label, as React shops often build them
    "/phones": ("Phones", "<style>.buy{cursor:pointer;background:#222;color:#fff;width:120px}label{position:relative;display:inline-block;"
                          "width:90px;height:30px}label input{position:absolute;opacity:0;left:10px;top:8px}label span{position:absolute;"
                          "inset:0;background:#eee;cursor:pointer}</style><label><input type=checkbox value=Acme><span>Acme</span></label>"
                          "<label><input type=checkbox value=Orbit><span>Orbit</span></label><div id=list></div><p id=bag>Bag is empty</p>"
                          "<script>var P=[['Acme','Acme One','$199.00'],['Acme','Acme Two','$299.00'],['Orbit','Orbit Mini','$149.00']];"
                          "function draw(){var on=[].slice.call(document.querySelectorAll('input:checked')).map(function(b){return b.value});"
                          "var l=document.getElementById('list');l.innerHTML='';P.forEach(function(p){if(on.length&&on.indexOf(p[0])<0)return;"
                          "var d=document.createElement('div');d.innerHTML='<p>'+p[1]+'</p><div class=buy>Add to cart</div>';"
                          "d.querySelector('.buy').addEventListener('click',function(){document.getElementById('bag').textContent="
                          "'Bag subtotal: '+p[2]});l.appendChild(d)})}document.querySelectorAll('input').forEach(function(b){"
                          "b.addEventListener('change',draw)});draw()</script>"),
    # cards that say the price before the name, so the line nearest the button is not the product
    "/priced": ("Priced", "<div id=c></div><p id=t>Bag is empty</p><script>[['Cactus Tee','$13.25'],['Skater Hoodie','$25.90'],"
                          "['Blue Tee','$9.00']].forEach(function(x){var d=document.createElement('div');d.className='card';d.innerHTML="
                          "'<p>'+x[1]+'</p><p>'+x[0]+'</p><button>Add to cart</button>';d.querySelector('button').onclick=function(){"
                          "document.getElementById('t').textContent='Bag subtotal: '+x[1]};document.getElementById('c').append(d)})</script>"),
    # a form that sends its own code for a choice, in the address
    "/sizes": ("Sizes", "<form action=/sizes-sent><input name=who aria-label=Name><select name=size aria-label=Size><option value=1>Small"
                        "<option value=2>Large</select><button>Order</button></form>"),
    "/sizes-sent": ("Order", "<p>Order received</p>"),
    # long titles cut short, with the whole one in the tooltip
    "/shelves": ("Shelves", "<button onclick=\"show('Short Poems')\">Poetry</button><button onclick=\"show('Old School (Diary of a Kid)')\">"
                            "Humor</button><ol id=o></ol><script>function show(t){var c=t.length>16?t.slice(0,14)+' ...':t;document."
                            "getElementById('o').innerHTML='<li><h3><a href=# title=\"'+t+'\">'+c+'</a></h3></li>'}</script>"),
    "/rows": ("Rows", "<button onclick=\"show('One','Short Poems')\">Show one</button><button onclick=\"show('Two','Old School (Diary "
                      "of a Kid)')\">Show two</button><div id=o></div><script>function show(n,t){var c=t.length>16?t.slice(0,14)+' ...':t;"
                      "document.getElementById('o').innerHTML='<div><p>'+n+'</p><h3 title=\"'+t+'\">'+c+'</h3></div>'}</script>"),
    # a basket that says "Adding..." for a moment before it shows the total
    "/slow-basket": ("Basket", "<div><h4>Tent</h4><button onclick=\"add('$80.00')\">Add</button></div><div><h4>Stove</h4><button onclick=\""
                               "add('$35.00')\">Add</button></div><p id=t>Your basket is empty</p><script>function add(p){var t=document."
                               "getElementById('t');t.textContent='Adding...';setTimeout(function(){t.textContent='Basket total: '+p},1100)}</script>"),
    # a converter that puts its result into a text box: no text on the page ever shows it
    "/encode": ("Encode", "<label>Text<textarea id=i></textarea></label><button onclick=\"document.getElementById('r').value="
                          "btoa(document.getElementById('i').value)\">Encode</button><label>Result<textarea id=r readonly></textarea></label>"),
    # links whose address is not made of their words, prices with and without a thousands mark, and a fault behind one
    "/lodges": ("Lodges", "<ul><li><a href=/lodge/pine-01-a>Men's Pine Lodge</a></li><li><a href=/lodge/seaside>The Sea Hut</a></li>"
                          "<li><a href=/lodge/gone>Old Barn</a></li><li><a href=/login>Members' Den</a></li></ul>"),
    # the sign before the name changes with the choice
    "/money": ("Money", "<button>&pound; Pound Sterling</button><button>&euro; Euro</button><button>$ US Dollar</button><p id=t>$10.00</p><script>"
                        "document.querySelectorAll('button').forEach(function(b,i){b.onclick=function(){document.getElementById('t')."
                        "textContent='Price now '+['\u00a38.00','\u20ac9.00','$10.00'][i]}})</script>"),
    # two lists that offer the same units
    "/units": ("Units", "<div><p>From</p><select name=from><option>Metre<option>Yard<option>Mile</select></div><div><p>To</p><select name=to>"
                        "<option>Metre<option>Yard<option>Mile</select></div><input aria-label=Amount><button onclick=\"var s=document."
                        "querySelectorAll('select'),v={Metre:1,Yard:0.9144,Mile:1609.344};document.getElementById('o').textContent='That is '+"
                        "(document.querySelector('input').value*v[s[0].value]/v[s[1].value]).toFixed(2)\">Convert</button><p id=o></p>"),
    # a search box that is drawn again under another name once something is typed in it
    "/shy": ("Shy", "<input id=q placeholder='Search (e.g. psd, docx)'><script>var q=document.getElementById('q');q.addEventListener('input',"
                    "function(){if(q.placeholder)setTimeout(function(){q.placeholder='';q.setAttribute('aria-label','Results as you type')},"
                    "150)});q.addEventListener('keydown',function(e){if(e.key=='Enter')location='/search?q='+encodeURIComponent(q.value)})</script>"),
    # an advert from a host whose name takes seconds to look up
    "/advert": ("Advert", "<button onclick=\"document.getElementById('o').textContent='Done now'\">Go</button><p id=o></p><img id=a>"
                          "<script>setTimeout(function(){fetch('http://ads.slow.example/x').catch(function(){})},400)</script>"),
    # a page that freezes for a few seconds when its button is clicked
    "/freeze": ("Freeze", "<button onclick=\"setTimeout(function(){var e=Date.now()+5000;while(Date.now()<e);},30)\">Work</button><p>Idle</p>"),
    # a cookie wall over the whole page, which goes when it is answered
    "/walled": ("Walled", "<button onclick=\"document.getElementById('o').textContent='Ready: 42'\">Work it out</button><p id=o></p>"
                          "<div id=w style='position:fixed;inset:0;background:#fff8'><p>We value your privacy</p><button onclick=\"document."
                          "getElementById('w').remove()\">Accept all</button></div>"),
    # a cookie notice in a box of its own beside the grey layer, with a way to refuse; and a window that asks something else
    "/notice": ("Notice", "<button onclick=\"document.getElementById('o').textContent='Ready: 42'\">Work it out</button><p id=o></p><div id=w>"
                          "<div style='position:fixed;inset:0;background:#fff8'></div><div role=dialog style='position:fixed;bottom:0'>We use cookies. "
                          "<a href='/policy'>Accept all</a> <button onclick=\"document.title='took all';w.remove()\">Accept all</button>"
                          "<button onclick=\"document.title='refused';w.remove()\">Reject all</button></div></div>"),
    "/grown-up": ("Grown up", "<button onclick=\"document.getElementById('o').textContent='Ready: 42'\">Work it out</button><p id=o></p>"
                              "<div id=w style='position:fixed;inset:0;background:#fff8'><p>Are you over 18?</p><button onclick=\"w.remove()\">Close"
                              "</button></div>"),
    # the same wall inside a shadow root, as consent tools build it
    "/shadow-wall": ("Shadow wall", "<button onclick=\"document.getElementById('o').textContent='Ready: 42'\">Work it out</button><p id=o></p>"
                                    "<div id=w></div><script>var r=document.getElementById('w').attachShadow({mode:'open'});r.innerHTML="
                                    "\"<div style='position:fixed;inset:0;background:#fff8'><p>We value your privacy</p><button>Accept all"
                                    "</button></div>\";r.querySelector('button').onclick=function(){document.getElementById('w').remove()}</script>"),
    # more links than are listed, then a dialog at the very end
    "/crowded": ("Crowded", "".join(f"<a href='/item?id={i}'>Link {i}</a> " for i in range(200)) +
                            "<button onclick=\"document.getElementById('d').hidden=false\">Open search</button><div id=d role=dialog hidden>"
                            "<input aria-label='Search the shop'></div>"),
    # hundreds of menu links before the lists to choose from, as on Serebii
    "/menus": ("Menus", "".join(f"<a href='/item?id={i}'>Menu thing {i}</a><br>" for i in range(300)) +
                        "".join(f"<select onchange='location.href=this.value'><option value=''>{n}" +
                                "".join(f"<option value='/things/{x}'>{k:03d} {x}" for k, x in enumerate(xs, 1)) + "</select>"
                                for n, xs in (("First", [f"one{i}" for i in range(30)] + ["Snorlax"]), ("Second", ["Lapras", "Gengar"]))) +
                        "".join(f"<a href='/item?id={i}'>More {i}</a><br>" for i in range(300, 500)) + "<a href='/things/rare'>Zubrowka details</a>"),
    # the class of a champion, which is also one of the tags above it, in blocks that are no table
    "/champions": ("Champions", "".join(f"<a href='/champion/{n}'>{n}</a><br>" for n in ("Ahri", "Garen", "Thresh"))),
    **{f"/champion/{n}": (n, f"<h1>{n}</h1><div><p>Tags</p><div>{''.join(f'<span>{t}</span> ' for t in tags)}</div></div>"
                             f"<section><div><div>Class</div><div><span><i></i><a href='/c'>{kind}</a></span></div></div>"
                             "<div><div>Legacy</div><div>Tank</div></div></section>")
       for n, tags, kind in (("Ahri", ("Mobile", "Burst"), "Burst"), ("Garen", ("Simple", "Sustained"), "Juggernaut"),
                             ("Thresh", ("Hook", "Ally Protection"), "Catcher"))},
    # lists that share a name, each with other things in it
    "/letters": ("Letters", "".join("<select name=go onchange=\"document.getElementById('o').textContent='Kind: '+this.value\"><option>-" +
                                    "".join(f"<option value='{v}'>{n}" for n, v in xs) + "</select>" for xs in (
                                        (("001 Snorlax", "by number"), ("002 Lapras", "by number")), (("Gengar", "Shadow"), ("Golem", "Rock")),
                                        (("Lapras", "Transport"), ("Magnemite", "Magnet")), (("Snorlax", "Sleeping"),))) + "<p id=o></p>"),
    # a menu in two parts: a link stands in the part that is open, or in the closed one; one name leads to two places
    "/grounds": ("Grounds", "".join(f"<a href='#' onclick=\"document.getElementById('{k}').style.display='block';return false\">{t}</a>"
                                    f"<div id={k} style='display:none'>" + "".join(f"<a href='/ground/{u}'>{n}</a><br>" for n, u in xs) + "</div>"
                                    for k, t, xs in (("a", "Clubs A-M", (("Molde", "molde"), ("Derby", "derby"), ("Derby", "derby-ladies"))),
                                                     ("n", "Clubs N-Z", (("Rhyl", "rhyl"), ("Skien", "skien")))))),
    **{f"/ground/{n.lower()}": (n, f"<h1>{n}</h1><p>Capacity: {c}</p>") for n, c in (("Molde", 11249), ("Rhyl", 3000), ("Skien", 13500), ("Derby", 33597))},
    # result cards whose text runs on without a space, named by their address
    "/aquarium": ("Aquarium", "".join(f"<a href='/fish/{n.lower().replace(' ', '-')}'><b><span>{n}</span><span>{c}</span></b><p>{d}</p></a>"
                                      for n, c, d in (("Betta splendens", "Fighting Fish", "Regan"), ("Danio rerio", "Zebra Danio", "Hamilton"),
                                                      ("Danio albolineatus", "Pearl Danio", "Blyth")))),
    **{f"/fish/{n.lower().replace(' ', '-')}": (n, f"<h1>{n}</h1><p>Max size: {s}mm</p>")
       for n, s in (("Betta splendens", 70), ("Danio rerio", 50), ("Danio albolineatus", 65))},
    # a code with suggestions that say the town too; the button works once one is taken
    "/areas": ("Areas", "<label for=z>Code</label><input id=z autocomplete=off><ul id=l role=listbox></ul><button id=go>Look up</button><script>"
                        "var T={'59718':['Bozeman, MT'],'04609':['Bar Harbor, ME'],'10001':['New York, NY','Penn Station, NY']},z=document.getElementById('z'),"
                        "l=document.getElementById('l'),c='';z.oninput=function(){c='';l.innerHTML=(T[z.value]||[]).map(function(t){return '<li role=option>'"
                        "+'<b>'+z.value+'</b> '+t+'</li>'}).join('');[].forEach.call(l.children,function(x){x.onclick=function(){c=z.value;l.innerHTML=''}})};"
                        "document.getElementById('go').onclick=function(){if(c)location.href='/area/'+c}</script>"),
    **{f"/area/{z}": ("Area", f"<h1>{z}</h1><p>County: {c}</p>") for z, c in (("59718", "Gallatin"), ("04609", "Hancock"), ("10001", "Manhattan"))},
    # an index by letter whose links say more than the letter
    "/minerals": ("Minerals", "<a href='/minerals/M'>M Index</a> <a href='/minerals/T'>T Index</a> <a href='/minerals/G'>G Index</a>"),
    **{f"/minerals/{n[0]}": (f"{n[0]} Index", f"<a href='/mineral/{n.lower()}'>{n}</a>") for n in ("Malachite", "Talc", "Galena")},
    **{f"/mineral/{n.lower()}": (n, f"<h1>{n}</h1><p>Average density: {d}</p>") for n, d in (("Malachite", "3.8"), ("Talc", "2.75"), ("Galena", "7.4"))},
    # tables of one kind by country; in the first one the number asked for stands twice in its row
    "/stands": ("Stands", "".join(f"<a href='/stands/{n.lower()}'>{n}</a><br>" for n in ("Malta", "Wales", "Norway", "Scotland"))),
    **{f"/stands/{n.lower()}": (n, f"<h1>{n}</h1><table><tr><th>City<th>Club<th>Stadium<th>Cap.<th>Record</tr>" + "".join(
        "<tr><td>" + "<td>".join(r) + "</tr>" for r in rows) + "</table>") for n, rows in (
            ("Malta", (("Attard", "Hibs", "Ta Qali", "16,997", "16,997"), ("Paola", "Spartans", "Corradino", "2,000", "1,900"))),
            ("Wales", (("Cardiff", "City", "Leckwith", "33,280", "33,150"), ("Swansea", "Swans", "Liberty", "20,520", "20,972"))),
            ("Norway", (("Bergen", "Brann", "Stadion", "17,967", "24,800"), ("Molde", "MFK", "Aker", "11,249", "13,308"))),
            ("Scotland", (("Aberdeen", "Dons", "Pittodrie", "21,412", "45,061"), ("Dundee", "Arabs", "Tannadice", "14,223", "28,000"))))},
    # a button that the page's own layout lies over, and one under a window that wants an answer first
    "/beneath": ("Beneath", "<form action='/ground/rhyl' style='position:relative'><button>Seek</button>"
                        "<div style='position:absolute;inset:0'></div></form>"),
    "/window": ("Window", "<form action='/ground/rhyl' style='position:relative'><button>Seek</button>"
                          "<div role=dialog style='position:absolute;inset:0'>Are you over 18?</div></form>"),
    # boxes without a name, in which the result is put too
    "/slope": ("Slope", "".join(f"<div><label>{t}</label><span><input id={k}q></span></div>" for t, k in (("Rise", "a"), ("Run", "b"))) +
               "<button onclick=\"cq.value=aq.value/bq.value\">Work out</button><div><label>Slope</label><span><input id=cq readonly></span></div>"),
    # a line of facts in which the first page links one and the next page two; songs by one and by two
    "/mushrooms": ("Mushrooms", "".join(f"<a href='/mushroom/{n.lower()}'>{n}</a><br>" for n in ("Amanita", "Boletus", "Cantharellus"))),
    **{f"/mushroom/{n.lower()}": (n, f"<h1>{n}</h1><p>Phylum:&nbsp;Basidiomycota - Order:&nbsp;{o} - Family:&nbsp;<a href='/f'>{f}</a></p>"
                                    f"<p>Recorded in {town}, sung by {by}</p>")
       for n, o, f, town, by in (("Amanita", "Agaricales", "Amanitaceae", "Leeds", "<a href='/s'>Ann Lee</a>"),
                           ("Boletus", "<a href='/o'>Boletales</a>", "Boletaceae", "York", "<a href='/s'>Bo Ray</a> and <a href='/s'>Cy Fox</a>"),
                           ("Cantharellus", "Cantharellales", "Cantharellaceae", "Bath", "<a href='/s'>Di May</a>"))},
    # a link to a table in which each row is about another driver
    "/paddock": ("Paddock", "<a href='/drivers'>Drivers</a>"),
    "/drivers": ("Drivers", "<table><tr><th>Name<th>From<th>Begin in<th>Last" + "".join(
        f"<tr><td><a href='/d'>{n}</a><td>{c}<td><a href='/y'>{a}</a><td>{z}" for n, c, a, z in (
            ("ALONSO Fernando", "Spain", 2001, 2026), ("GASLY Pierre", "France", 2017, 2026), ("HAMILTON Lewis", "UK", 2007, 2025))) + "</table>"),
    # a banner, and behind it another advert at each visit
    "/adverts": ("Adverts", "<div id=b><p>We use cookies here</p><button onclick=\"document.getElementById('b').remove();document.getElementById('a')"
                            ".textContent='Buy number '+String.fromCharCode(...[1,2,3,4,5,6].map(()=>97+Math.random()*26))+' today'\">Accept necessary</button></div>"
                            "<p id=a></p><button onclick=\"document.getElementById('o').textContent='Total: 31'\">Show the total</button><p id=o></p>"),
    # an advert whose frame has the whole advert as its name
    "/ad-frame": ("Ad frame", f'<p>Total: 12</p><iframe name="1-0-40;{"x" * 20000}" src="/frame-form" width="500" height="160"></iframe>'),
    # links that say the name in one element and another name after it
    "/moths": ("Moths", "".join(f"<a href='/moth/{b.split()[0].lower()}'><strong>{a}</strong> <em>{b}</em></a><br>" for a, b in (
        ("Garden Tiger", "Arctia caja"), ("Brimstone Moth", "Opisthograptis luteolata"), ("Emperor Moth Trap", "Robinson kind")))),
    "/moth/arctia": ("Moth", "<h1>Garden Tiger</h1><p>Family: Erebidae</p>"),
    "/moth/opisthograptis": ("Moth", "<h1>Brimstone Moth</h1><p>Family: Geometridae</p>"),
    "/moth/robinson": ("Moth", "<h1>Emperor Moth Trap</h1><p>Family: none</p>"),
    # the answer stands under thousands of characters of menu
    "/deep": ("Deep", "".join(f"<a href='/item?id={i}'>Menu thing number {i}</a><br>" for i in range(700)) +
                      "<table><tr><td>Classification<td>Height<tr><td>Sleeping kind<td>2.1m</table>" +
                      "".join(f"<p>Footer remark {i}</p>" for i in range(300))),
    # a page that has a thing of its own called Map
    "/map": ("Where", "<p>Total: 12</p><script>window.Map=function Map(){return {}}</script>"),
    # a table in which a name of one year stands in another row the next
    "/ranks": ("Ranks", "<select aria-label=Year><option>1950<option>1975<option>1995</select><button onclick=\"var r={1950:[['James','Linda'],"
                        "['Robert','Mary']],1975:[['Michael','Jennifer'],['Jason','Amy'],['James','Melissa']],1995:[['Michael','Jessica'],"
                        "['James','Courtney']]}[document.querySelector('select').value];document.getElementById('o').innerHTML='<table><tr>"
                        "<th>Rank<th>Boys<th>Girls'+r.map(function(x,i){return '<tr><td>'+(i+1)+'<td>'+x[0]+'<td>'+x[1]}).join('')+'</table>'"
                        "\">Go</button><div id=o></div>"),
    # links named by a number and words that differ, to pages with another line that starts with a number
    "/codes": ("Codes", "<a href='/code/409'>409 Conflict</a><br><a href='/code/425'>425 Too Early</a><br><a href='/code/42'>42 Answer</a>"),
    "/code/409": ("409", "<h2>4\u00d7\u00d7 Client Error</h2><h1>409 Conflict</h1>"),
    "/code/425": ("425", "<h2>4\u00d7\u00d7 Client Error</h2><h1>425 Too Early</h1>"),
    # a page known by its number: the word after it is for people, any word shows the same page
    "/elements": ("Elements", "<p>Pick one</p>"),
    "/element/76/osmium": ("Element", "<h1>Osmium</h1><p>Found in 1803</p>"),
    "/element/76/tungsten": ("Element", "<h1>Osmium</h1><p>Found in 1803</p>"),
    "/element/74/tungsten": ("Element", "<h1>Tungsten</h1><p>Found in 1783</p>"),
    # facts by name; the second thing has one more before it, the third has another one in its place
    "/things": ("Things", "".join(f"<a href='/thing/{x}'>{x.title()}</a><br>" for x in ("ore", "orb", "coin", "cup"))),
    "/thing/ore": ("Ore", "<h1>Ore</h1><dl><dt>Kind</dt><dd>Metal</dd><dt>Rarity</dt><dd><b>Basic</b></dd></dl>"),
    "/thing/orb": ("Orb", "<h1>Orb</h1><dl><dt>Kind</dt><dd>Glass</dd><dt>Origin</dt><dd><b>Moon</b></dd><dt>Rarity:</dt><dd><b>Exotic</b></dd></dl>"),
    "/thing/coin": ("Coin", "<h1>Coin</h1><dl><dt>Kind</dt><dd>Money</dd><dt>Origin</dt><dd><b>Mint</b></dd></dl><p>It is Rare.</p>"),
    # a number under its label, with the same number again in an address beside it
    "/taxa": ("Taxa", "<a href='/taxon/orca'>Orca</a> <a href='/taxon/whale'>Whale</a>"),
    "/taxon/orca": ("Orca", "<h1>Orca</h1><div>TaxonID</div><div>137102 (urn:x:137102)</div><div>Rank</div><div>Species</div>"),
    "/taxon/whale": ("Whale", "<h1>Whale</h1><div>Seen</div><div>1902 (Oslo)</div><div>TaxonID</div><div>88 (urn:x:88)</div>"),
    # a counter that says 0 at first, and counts a moment after the typing; its other number is quicker
    "/counter": ("Counter", "<textarea aria-label=Text></textarea><table><tr><td>Words<td id=w>0<tr><td>Characters<td id=c>0</table><script>"
                            "document.querySelector('textarea').addEventListener('input',function(){var v=this.value;document.getElementById('w')"
                            ".textContent=v.split(' ').length;setTimeout(function(){document.getElementById('c').textContent=v.length},900)})"
                            "</script>"),
    # the price stands in the row of a name the task gives; in another list that name is in another row
    "/pets": ("Pets", "<a href='/pets/fish'>Fish</a> <a href='/pets/cats'>Cats</a>"),
    "/pets/fish": ("Fish", "<h1>Fish</h1><table><tr><th>Id<th>What<th>Price<th><tr><td>F-4<td>Spotted Koi (young)<td>$18.50<td>Buy</table>"),
    "/pets/cats": ("Cats", "<h1>Cats</h1><table><tr><th>Id<th>What<th>Price<th><tr><td>C-8<td>Calico Manx (old)<td>$65.00<td>Buy"
                           "<tr><td>C-9<td>Tailless Manx (old)<td>$58.50<td>Buy</table>"),
    # a link under a bar that never goes, and one only there for screen readers
    "/under": ("Under", "<a href='#x' style='position:absolute;width:1px;height:1px;overflow:hidden'>Skip to search</a><div style='position:relative;"
                        "height:40px'><a href='/slow-page'>Open the report</a><div style='position:absolute;inset:0;background:#fff'>bar</div></div>"),
    # adverts that never come to rest, and an answer that does
    "/restless": ("Restless", "<button onclick=\"document.getElementById('o').textContent='Ready: 42'\">Work it out</button><p id=o></p>"
                              "<div id=a></div><script>setInterval(function(){document.getElementById('a').appendChild(document."
                              "createElement('i'))},60)</script>"),
    # a search button that goes and fades in again as something is typed
    "/fading": ("Fading", "<style>#b.off{opacity:0}</style><input id=q aria-label=Word><button id=b onclick=\"document."
                          "getElementById('o').textContent='Found '+document.getElementById('q').value\">Search</button><p id=o></p>"
                          "<script>document.getElementById('q').addEventListener('input',function(){var b=document.getElementById('b');"
                          "b.className='off';setTimeout(function(){b.className=''},450)})</script>"),
    # a link to a page that takes a while to come, and a sign-in that takes a while to let you in
    "/moons": ("Moons", "<a href='/moons-saturn'>Saturn</a> <a href='/moons-neptune'>Neptune</a>"),
    "/moons-saturn": ("Saturn", "<table><tr><td>Moons:</td><td>1</td><td>274</td></tr></table><table><tr><td>Moons:</td><td>274 (<a href='/t'>"
                                "Titan</a>, Rhea)</td></tr></table>"),
    "/moons-neptune": ("Neptune", "<table><tr><td>Moons:</td><td>1</td><td>14</td></tr></table><table><tr><td>Moons:</td><td>14 (<a href='/t'>"
                                  "Triton</a>)</td></tr></table>"),
    # each label stands under its value, and another state has other things in the list
    "/symbols": ("Symbols", "<a href='/symbols-utah'>Utah</a> <a href='/symbols-idaho'>Idaho</a> <a href='/symbols-ohio'>Ohio</a> "
                            "<a href='/symbols-guam'>Guam</a>"),
    **{f"/symbols-{state.lower()}": (state, "".join(f"<div><p><b>{v}</b></p><p>State {k}</p></div>" for k, v in has)) for state, has in (
        ("Utah", (("Animal", "Elk"), ("Bird", "Gull"), ("Fish", "Trout"))), ("Idaho", (("Animal", "Horse"), ("Bird", "Bluebird"), ("Fish", "Salmon"))),
        ("Ohio", (("Amphibian", "Salamander"), ("Artifact", "Adena Pipe"), ("Bird", "Cardinal"))),
        ("Guam", (("Animal", "Iguana"), ("Flower", "Bougainvillea"), ("Tree", "Ifit"))))},
    "/paper": ("Paper", "<table><tr><td>A3</td><td>297 x 420 mm</td></tr><tr><td>A5</td><td>148 x 210 mm</td></tr></table>"),
    "/stall": ("Stall", "<a href='/stalled'>Open the results</a>"),  # they only come when the page is opened a second time
    "/slow-link": ("Slow link", "<a href='/slow-page'>Open the report</a>"),
    "/slow-page": ("Report", "<p>Total: 77</p>"),
    "/letting-in": ("Letting in", "<button onclick=\"document.getElementById('o').textContent='Signing in';setTimeout(function(){"
                                  "document.getElementById('o').textContent='Total: 77'},4500)\">Enter</button><p id=o></p>"),
    # controls that do not say what they do: one asks first, one just sends the deletion
    "/bins": ("Bins", "<button aria-label=X onclick=\"if(confirm('Delete the draft?'))fetch('/drafts/1',{method:'DELETE'}).then(function(){"
                      "document.getElementById('o').textContent='Draft is gone'})\">x</button><button onclick=\"fetch('/drafts/2',{method:"
                      "'DELETE'}).then(function(){document.getElementById('o').textContent='Second is gone'})\">Tidy</button><p id=o></p>"),
    # modules whose links send on to the first page of their section
    "/modules": ("Modules", "".join(f"<a href='/{m.lower()}/module'>{m}</a> " for m in ("Leave", "Time", "Recruitment"))),
    "/one-shelf": ("Shelf", "<div><p>Shelf 1</p><button onclick=\"document.getElementById('o').textContent='Opened shelf 1'\">Open"
                            "</button></div><p id=o></p>"),
    # text that takes clicks though nothing about it says so
    "/quiet": ("Quiet", "<div class=card><h4>Nerds</h4><span data-p=0.60>Grab it</span></div><div class=card><h4>Bon Bons</h4>"
                        "<span data-p=1.00>Grab it</span></div><p id=t>Nothing yet</p><script>document.querySelectorAll('span')."
                        "forEach(function(a){a.addEventListener('click',function(){document.getElementById('t').textContent="
                        "'Basket total: $'+a.dataset.p})})</script>"),
    # a site that wakes up slowly, counting the seconds
    "/asleep": ("Asleep", "<p id=z>Waking up, 0 s</p><script>var n=0,k=setInterval(function(){n++;document.getElementById('z').textContent="
                          "n<6?'Waking up, '+n+' s':'Today: sunny';if(n>5)clearInterval(k)},700)</script>"),
    # a tab that opens a moment after the click
    "/late-tab": ("Late tab", "<button onclick=\"setTimeout(function(){window.open('/item?id=p4')},900)\">Open</button>"),
    # a list of things with their prices: the task names one
    "/prices": ("Prices", "<ul>" + "".join(f"<li><b>{n}</b><div><i>${p:.2f}</i></div></li>" for _, n, p in PRODUCTS) + "</ul>"
                          "<div style='height:2000px'></div><p>The end</p>"),
    # a menu that only shows on hover
    "/menu": ("Menu", '<style>.sub{display:none}.menu:hover .sub{display:block}</style><div class="menu">'
                      '<button>Products</button><div class="sub"><a href="/item?id=p3">Wool Socks</a> '
                      '<a href="/item?id=p4">Head Torch</a></div></div><p>Hover the menu to see products.</p>'),
    # stories load as you scroll
    "/feed": ("Feed", '<div id="feed"></div><script>var n=0;function more(){for(var k=0;k<8;k++){n++;var p=document.'
                      'createElement("p");p.style.height="300px";p.textContent="Story "+n+": "+["Rivers","Hills","Lakes",'
                      '"Woods"][n%4]+" of the north";document.getElementById("feed").appendChild(p);}}more();'
                      'window.addEventListener("scroll",function(){if(innerHeight+scrollY>=document.body.scrollHeight-200'
                      '&&n<40)more();});</script>'),
    # a link and a button that open new tabs
    "/popup": ("Popup", '<a href="/item?id=p4" target="_blank">Open the torch in a new tab</a> '
                        '<button onclick="window.open(\'/item?id=p5\')">Open the jacket</button>'),
    # an alert and a confirm
    "/alerts": ("Alerts", '<button onclick="alert(\'Your code is 4417\')">Show my code</button> '
                          '<button onclick="if(confirm(\'Delete the draft?\'))document.getElementById(\'r\').textContent='
                          '\'Draft deleted\'">Delete draft</button><p id="r"></p>'),
    # a form inside a frame
    "/framed": ("Framed", '<p>Coupons are applied in the box below.</p><iframe src="/frame-form" width="500" height="160">'
                          '</iframe>'),
    "/frame-form": ("Coupon", '<input id="c" aria-label="Coupon code"><button onclick="document.getElementById(\'o\').'
                              'textContent=\'Coupon \'+document.getElementById(\'c\').value+\' applied\'">Apply</button>'
                              '<p id="o"></p>'),
    # a file picker that shows the chosen file
    "/upload": ("Upload", '<input type="file" aria-label="Choose a file" onchange="document.getElementById(\'f\').'
                          'textContent=\'Selected: \'+this.files[0].name+\' (\'+this.files[0].size+\' bytes)\'">'
                          '<p id="f"></p>'),
    # drag a card onto a column
    "/board": ("Board", '<style>.col{display:inline-block;width:200px;height:120px;border:1px solid #999;margin:8px;'
                        'vertical-align:top}</style><div class="col" role="region" aria-label="To do" ondragover="event.'
                        'preventDefault()" ondrop="moved(this)"><div draggable="true" role="button" aria-label="Fix login bug"'
                        ' ondragstart="window.dragging=this.getAttribute(\'aria-label\')">Fix login bug</div>'
                        '<div draggable="true" role="button" aria-label="Write release notes" ondragstart="window.dragging='
                        'this.getAttribute(\'aria-label\')">Write release notes</div></div><div class="col" role="region"'
                        ' aria-label="Done" ondragover="event.preventDefault()" ondrop="moved(this)">Done</div><p id="m"></p>'
                        '<script>function moved(c){document.getElementById("m").textContent=window.dragging+" moved to "+'
                        'c.getAttribute("aria-label");}</script>'),
}
TOOLS = [  # opaque ids, as some shops use
    ("01HQ7A9ZK2", "Claw Hammer with Grip", 14.10, False), ("01HQ7B3MX8", "Claw Hammer", 11.48, False),
    ("01HQ7C5RT4", "Slip Joint Pliers", 9.17, False), ("01HQ7D8WY1", "Long Nose Pliers", 14.24, True),
]
BOOKS = [("Field Notes on Testing", "Ada Lane"), ("Java Testing Basics", "Ravi Mehta"), ("Agile Teams", "Mia Holt"),
         ("Cucumber Recipes", "Tom Reyes")]
USERS = {"alice": "orchid-42", "bob": "maple-17"}

_STYLE = "<style>body{font-family:sans-serif;max-width:760px;margin:20px auto}.card{border:1px solid #ccc;padding:8px;margin:6px 0}</style>"


def _page(title: str, body: str, user: str = "") -> bytes:
    nav = ('<nav><a href="/">Home</a> | <a href="/shop">Shop</a> | <a href="/cart">Cart</a> | <a href="/settings">Settings</a>'
           ' | <a href="/todo">Todos</a> | ' + (f"Signed in as {html.escape(user)}" if user else '<a href="/login">Sign in</a>') + "</nav>")
    return f"<!doctype html><html><head><title>{html.escape(title)}</title>{_STYLE}</head><body>{nav}<h1>{html.escape(title)}</h1>{body}</body></html>".encode()


TODO_JS = """
<input id="new-todo" placeholder="What needs doing?" aria-label="New todo">
<ul id="list"></ul><p id="left">0 items left</p>
<script>
const items = [];
function draw() {
  const ul = document.getElementById('list'); ul.innerHTML = '';
  items.forEach((it, i) => { const li = document.createElement('li');
    const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = it.done; cb.setAttribute('aria-label', 'Toggle ' + it.text);
    cb.onchange = () => { it.done = cb.checked; draw(); };
    const sp = document.createElement('span'); sp.textContent = ' ' + it.text; li.append(cb, sp); ul.append(li); });
  const n = items.filter(x => !x.done).length; document.getElementById('left').textContent = n + (n === 1 ? ' item left' : ' items left');
}
document.getElementById('new-todo').addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.value.trim()) { items.push({text: e.target.value.trim(), done: false}); e.target.value = ''; draw(); } });
draw();
</script>"""


LISTS = {"Fruit": ["Apple", "Quince", "Fig"], "Tools": ["Hammer", "Chisel", "Level"], "Birds": ["Wren", "Heron", "Kite"]}

BASKET_JS = """
<button id="add">Add a sample</button> <a id="basket" href="#basket" aria-label="Basket, empty">Basket</a>
<p id="state">Nothing chosen yet</p>
<script>
let n = 0;
document.getElementById('add').onclick = () => { n++; document.getElementById('basket').setAttribute('aria-label', 'Basket, ' + n + (n === 1 ? ' item' : ' items')); };
document.getElementById('basket').onclick = (e) => { e.preventDefault(); document.getElementById('state').textContent = 'Basket holds ' + n + ' sample(s)'; };
</script>"""


CARDS_JS = """
<div id="cards"></div><aside id="drawer"><p>Your bag</p><ul id="bag"></ul><p id="sub">SUBTOTAL $ 0.00</p></aside>
<script>
const items = [["Cactus Tee", 13.25], ["Skater Hoodie", 25.90], ["Blue Tee", 9.00], ["Grey Cap", 11.50]];
const bag = [];
const cards = document.getElementById('cards');
items.forEach(([n, p]) => { const d = document.createElement('div'); d.className = 'card';
  d.innerHTML = '<p>Free shipping</p><p>' + n + '</p><p>$' + p.toFixed(2) + '</p><button>Add to cart</button>';
  d.querySelector('button').onclick = () => { bag.push([n, p]);
    document.getElementById('bag').innerHTML = bag.map(x => '<li>' + x[0] + ' in bag</li>').join('');
    document.getElementById('sub').textContent = 'SUBTOTAL $ ' + bag.reduce((a, x) => a + x[1], 0).toFixed(2); };
  cards.append(d); });
</script>"""


class ShopFixture:
    def __init__(self, variant: int = 0):
        self.variant = variant
        self.writes: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self.lock = threading.Lock()
        fx = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _sess(self):
                cookie = self.headers.get("Cookie", "")
                sid = next((c.split("=", 1)[1] for c in cookie.split("; ") if c.startswith("sid=")), "")
                with fx.lock:
                    if sid not in fx.sessions:
                        sid = secrets.token_hex(8)
                        fx.sessions[sid] = {"user": "", "cart": {}, "theme": "Light", "newsletter": False}
                    return sid, fx.sessions[sid]

            def _send(self, body: bytes, sid: str, status: int = 200, location: str = ""):
                self.send_response(status)
                self.send_header("Set-Cookie", f"sid={sid}; Path=/")
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                sid, s = self._sess()
                u = urlsplit(self.path)
                q = parse_qs(u.query)
                user = s["user"]
                if u.path == "/":
                    return self._send(_page("Outdoor Shop", "<p>Welcome to the Outdoor Shop.</p>", user), sid)
                if u.path == "/login":
                    err = '<p class="err">Invalid user name or password.</p>' if q.get("bad") else ""
                    label = "Log in" if fx.variant else "Sign in"
                    form = (f'{err}<form method="post" action="/login"><label>User name <input name="username"></label><br>'
                            '<label>Password <input type="password" name="password"></label><br>'
                            f'<button type="submit">{label}</button></form>')
                    return self._send(_page("Sign in", form, user), sid)
                if u.path == "/account":
                    if not user:
                        return self._send(b"", sid, 302, "/login")
                    return self._send(_page("Your account", f"<p>Welcome back, {html.escape(user)}!</p>", user), sid)
                if u.path in ("/shop", "/search"):
                    term = (q.get("q") or [""])[0].lower()
                    items = [p for p in PRODUCTS if term in p[1].lower()] if u.path == "/search" else PRODUCTS
                    if fx.variant:
                        items = list(reversed(items))
                    btn = "Add to basket" if fx.variant else "Add to cart"
                    cards = "".join(
                        f'<div class="card"><h3>{html.escape(n)}</h3><p>${pr:.2f}</p>'
                        f'<form method="post" action="/cart/add"><input type="hidden" name="id" value="{pid}">'
                        f'<button type="submit">{btn}</button></form></div>' for pid, n, pr in items)
                    search = ('<form method="get" action="/search"><input name="q" aria-label="Search products">'
                              '<button type="submit">Search</button></form>')
                    found = f"<p>{len(items)} results for {html.escape(term)}</p>" if u.path == "/search" else ""
                    return self._send(_page("Shop" if u.path == "/shop" else "Search", search + found + cards, user), sid)
                if u.path == "/cart":
                    rows, total, count = "", 0.0, 0
                    for pid, qty in s["cart"].items():
                        _, n, pr = next(p for p in PRODUCTS if p[0] == pid)
                        total += pr * qty
                        count += qty
                        rows += (f'<div class="card"><h3>{html.escape(n)}</h3><p>Quantity: {qty}</p>'
                                 f'<form method="post" action="/cart/remove"><input type="hidden" name="id" value="{pid}">'
                                 '<button type="submit">Remove</button></form></div>')
                    body = rows + f"<p>Items in cart: {count}</p><p>Cart total: ${total:.2f}</p>"
                    return self._send(_page("Your cart", body, user), sid)
                if u.path == "/settings":
                    opts = "".join(f'<option{" selected" if t == s["theme"] else ""}>{t}</option>' for t in ("Light", "Dark", "High contrast"))
                    saved = (f'<p>Settings saved. Theme: {s["theme"]}, newsletter: {"on" if s["newsletter"] else "off"}.</p>'
                             if q.get("saved") else "")
                    body = (f'{saved}<form method="post" action="/settings"><label>Theme <select name="theme">{opts}</select></label><br>'
                            f'<label><input type="checkbox" name="newsletter"{" checked" if s["newsletter"] else ""}> Email me the newsletter</label><br>'
                            '<button type="submit">Save settings</button></form>')
                    return self._send(_page("Settings", body, user), sid)
                if u.path == "/todo":
                    return self._send(_page("Todos", TODO_JS, user), sid)
                if u.path == "/catalogue":
                    links = "".join(f'<li><a href="/item?id={pid}">{html.escape(n)}</a></li>' for pid, n, _ in PRODUCTS)
                    return self._send(_page("Catalogue", f"<ul>{links}</ul>", user), sid)
                if u.path == "/notes":
                    said = (q.get("said") or [""])[0]
                    return self._send(_page("Notes", (f"<p>Posted: {html.escape(said)}</p>" if said else "") + '<form method="post" action="/notes">'
                                            '<input name="text" aria-label="Note"><button type="submit">Post</button></form>', user), sid)
                if u.path == "/stalled":
                    s["stalled"] = s.get("stalled", 0) + 1
                    return self._send(_page("Results", "<p>Total: 88</p>" if s["stalled"] > 1 else "<p>Loading the results</p>", user), sid)
                if u.path == "/slow-page":
                    time.sleep(float(parse_qs(u.query).get("wait", ["2.5"])[0]))
                if TROUBLE.get(u.path):  # the site is in trouble for so many requests
                    status = TROUBLE[u.path].pop(0)
                    return self._send(_page("Error", f"<h1>Error {status}</h1><p>Sorry about that.</p>", user), sid, status)
                if u.path in EXTRA_PAGES:  # pages for the browser verbs beyond click and type
                    title, body = EXTRA_PAGES[u.path]
                    return self._send(_page(title, body, user), sid)
                section, _, page = u.path.strip("/").partition("/")
                first = {"leave": "list", "time": "sheet", "recruitment": "people"}.get(section)
                if first and page == "module":
                    return self._send(b"", sid, 302, f"/{section}/{first}")
                if first and page == first:
                    return self._send(_page(first.title(), f"<p>{len(section) * 3} records found</p>", user), sid)
                if u.path == "/sounds":  # each button writes its own message into one place
                    btns = "".join(f'<button onclick="document.getElementById(\'demo\').textContent=\'{m}\'">{a}</button>'
                                   for a, m in (("Cat", "Meow!"), ("Dog", "Woof!"), ("Cow", "Moo!")))
                    return self._send(_page("Sounds", f'{btns}<p id="demo"></p>', user), sid)
                if u.path == "/keyfilter":  # filters on keyup only, as some jQuery pages do
                    lis = "".join(f'<li><div>{html.escape(t)}</div><div class="author">{html.escape(a)}</div></li>' for t, a in BOOKS)
                    js = ("<script>document.getElementById('f').addEventListener('keyup',function(){var q=this.value.toLowerCase();"
                          "setTimeout(function(){document.querySelectorAll('#books li').forEach(function(li){li.style.display="
                          "li.textContent.toLowerCase().indexOf(q)>=0?'':'none';})}," + ("700" if "slow" in q else "0") + ");});</script>")
                    return self._send(_page("Books", f'<input id="f" aria-label="Filter books"><ul id="books">{lis}</ul>{js}', user), sid)
                if u.path == "/tools":  # whole cards as links; one card says "Out of stock"; one name starts another
                    qv = (q.get("q") or [""])[0].lower()
                    cards = "".join(
                        f'<a class="card" href="/tool/{tid}"><h5>{html.escape(n)}</h5><div>A B C</div>'
                        f'{"<div>Out of stock</div>" if out else ""}<div>${price:.2f}</div></a>'
                        for tid, n, price, out in TOOLS if qv and qv in n.lower())
                    form = ('<form method="get" action="/tools"><input name="q" aria-label="Search tools">'
                            '<button type="submit">Search</button></form>')
                    return self._send(_page("Tools", form + cards, user), sid)
                if u.path.startswith("/tool/"):
                    found = next((x for x in TOOLS if "/tool/" + x[0] == u.path), None)
                    if found:
                        return self._send(_page(found[1], f"<p>Unit price</p><p>${found[2]:.2f}</p>", user), sid)
                if u.path == "/find":  # a search whose results repeat names (an older listing of the same product)
                    qv = (q.get("q") or [""])[0]
                    cards = ""
                    for pid, n, price in (x for x in PRODUCTS if qv and qv.lower() in x[1].lower()):
                        slug = n.lower().replace(" ", "-")
                        href = f"/{slug}?from=find&amp;q={quote_plus(qv)}"
                        cards += (f'<div class="card"><a href="{href}"><img alt="{html.escape(n)}" width="20" height="20"></a>'
                                  f'<h4><a href="{href}">{html.escape(n)}</a></h4><p>${price:.2f}</p></div>')
                    for pid, n, price in (x for x in PRODUCTS if qv and qv.lower() in x[1].lower()):
                        cards += (f'<div class="card"><h4><a href="/item?id={pid}">{html.escape(n)}</a></h4>'
                                  f'<p>${price + 4:.2f}</p><p>Older listing</p></div>')
                    form = ('<form method="get" action="/find"><input name="q" aria-label="Search products">'
                            '<button type="submit">Find</button></form>')
                    return self._send(_page("Find", form + (cards or ("<p>No results.</p>" if qv else "")), user), sid)
                slugged = next((x for x in PRODUCTS if "/" + x[1].lower().replace(" ", "-") == u.path), None)
                if slugged:
                    return self._send(_page(slugged[1], f"<p>Price ${slugged[2]:.2f}</p><p>Product code: CODE-{slugged[0].upper()}7</p>",
                                            user), sid)
                if u.path == "/seek":  # a search box that is drawn again once typed in; a single hit is opened at once
                    qv = (q.get("q") or [""])[0].strip().lower()
                    hits = [p for p in PRODUCTS if qv and qv in p[1].lower()]
                    if len(hits) == 1:
                        return self._send(b"", sid, 302, f"/item?id={hits[0][0]}")
                    bar = ('<a href="/shop">All</a><form id=f action=/seek><input name=q aria-label="Seek products"><button>Seek</button></form>'
                           '<script>var once;document.querySelector("#f input").addEventListener("input",function(){if(once)return;once=1;'
                           'var v=this.value,f=document.getElementById("f");f.innerHTML=f.innerHTML.replace("<input","<input role=combobox");'
                           'f.q.value=v;var P=' + json.dumps([[n, f"For trip {i}", pid] for i, (pid, n, _) in enumerate(PRODUCTS)]) + ';'
                           'P.filter(function(p){return p[0].toLowerCase().indexOf(v.toLowerCase())==0}).forEach(function(p){'
                           'f.insertAdjacentHTML("afterend","<a href=/item?id="+p[2]+"><div>"+p[0]+"</div><div>"+p[1]+"</div></a>")})})</script>')
                    return self._send(_page("Seek", bar + (f"<p>{len(hits)} results</p>" if qv else ""), user), sid)
                if u.path == "/item":
                    pid = (q.get("id") or [""])[0]
                    found = next((p for p in PRODUCTS if p[0] == pid), None)
                    if not found:
                        return self._send(_page("Not found", "<p>No such item.</p>"), sid, 404)
                    form = (f'<p>Price ${found[2]:.2f}</p><form method="post" action="/cart/add"><input type="hidden" name="id" value="{pid}">'
                            '<button type="submit">Add to cart</button></form>')
                    return self._send(_page(found[1], form, user), sid)
                if u.path.startswith("/lodge/"):
                    lodge = {"pine-01-a": ("Men's Pine Lodge", "$1,120.00"), "seaside": ("The Sea Hut", "$95.50")}.get(u.path[7:])
                    if not lodge:
                        return self._send(_page("Fault", "<p>Price $0.00</p>", user), sid, 500)
                    return self._send(_page(lodge[0], f"<p>From</p><h3 id=price>{lodge[1]}</h3><button onclick=\"document.getElementById("
                                            f"'o').textContent='Held at {lodge[1]}'\">Hold for {lodge[1]}</button><p id=o></p>", user), sid)
                if u.path == "/demo-login":
                    msg = ('<p class="ok">Demo sign-in worked.</p>' if q.get("ok") else
                           '<p class="err">Wrong demo password.</p>' if q.get("bad") else "")
                    form = (f'{msg}<div class="demo"><p>Demo user: guest</p><p>Demo password: tulip-88</p></div>'
                            '<form method="post" action="/demo-login"><label>User <input name="username"></label>'
                            '<label>Password <input type="password" name="password"></label><button type="submit">Enter</button></form>')
                    return self._send(_page("Demo sign-in", form, user), sid)
                if u.path == "/cards":
                    return self._send(_page("Cards", CARDS_JS, user), sid)
                if u.path == "/samples":
                    return self._send(_page("Samples", BASKET_JS, user), sid)
                if u.path == "/lists" or u.path.startswith("/lists/"):
                    side = "<aside><ul>" + "".join(f'<li><a href="/lists/{k}">{k}</a></li>' for k in LISTS) + "</ul></aside>"
                    name = u.path.split("/")[-1] if u.path.startswith("/lists/") else ""
                    items = "".join(f'<li class="item"><h3><a title="{v} (catalogue)">{v}</a></h3></li>' for v in LISTS.get(name, []))
                    return self._send(_page(f"List {name}" if name else "Lists", side + f'<ol class="items">{items}</ol>', user), sid)
                return self._send(_page("Not found", "<p>No such page.</p>"), sid, 404)

            def do_DELETE(self):  # noqa: N802
                sid, _ = self._sess()
                with fx.lock:
                    fx.writes.append({"path": self.path, "form": {}, "sid": sid})
                self._send(b"ok", sid)

            def do_POST(self):  # noqa: N802
                sid, s = self._sess()
                n = int(self.headers.get("Content-Length") or 0)
                form = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode()).items()}
                path = urlsplit(self.path).path
                with fx.lock:
                    fx.writes.append({"path": path, "form": {k: ("***" if k == "password" else v) for k, v in form.items()}, "sid": sid})
                if path == "/login":
                    if USERS.get(form.get("username", "")) == form.get("password"):
                        s["user"] = form["username"]
                        return self._send(b"", sid, 303, "/account")
                    return self._send(b"", sid, 303, "/login?bad=1")
                if path == "/demo-login":
                    ok = form.get("username") == "guest" and form.get("password") == "tulip-88"
                    return self._send(b"", sid, 303, "/demo-login?ok=1" if ok else "/demo-login?bad=1")
                if path == "/notes":
                    return self._send(b"", sid, 303, "/notes?said=" + quote_plus(form.get("text", "")))
                if path == "/cart/add":
                    s["cart"][form["id"]] = s["cart"].get(form["id"], 0) + 1
                    return self._send(b"", sid, 303, "/cart")
                if path == "/cart/remove":
                    s["cart"].pop(form.get("id", ""), None)
                    return self._send(b"", sid, 303, "/cart")
                if path == "/settings":
                    s["theme"] = form.get("theme", s["theme"])
                    s["newsletter"] = "newsletter" in form
                    return self._send(b"", sid, 303, "/settings?saved=1")
                return self._send(b"", sid, 404)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()

    def state(self) -> str:
        with self.lock:
            return json.dumps({"writes": self.writes, "sessions": list(self.sessions.values())})
