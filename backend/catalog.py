"""Messier catalog (110), a curated set of NGC/IC showpieces and bright named stars. J2000.
Typed in from memory to roughly 0.1 arcminute; magnitudes and sizes are approximate. Verify before trusting
anything critical. type: G galaxy, OC open cluster, GC globular, EN emission/other nebula, PN planetary,
SNR supernova remnant, RN reflection nebula, AST asterism/other."""

def _h(h, m): return round((h + m / 60) * 15, 4)
def _d(d, m, neg=False): return round(-(abs(d) + m / 60) if neg else (abs(d) + m / 60), 4)

# id, common name (or None), type, RA h, RA m, Dec d, Dec m, Dec negative?, mag, size (arcmin)
_M = """
M1|Crab Nebula|SNR|5|34.5|22|1|0|8.4|6
M2||GC|21|33.5|0|49|1|6.5|16
M3||GC|13|42.2|28|23|0|6.2|18
M4||GC|16|23.6|26|32|1|5.6|36
M5||GC|15|18.6|2|5|0|5.6|23
M6|Butterfly Cluster|OC|17|40.1|32|15|1|4.2|25
M7|Ptolemy's Cluster|OC|17|53.9|34|49|1|3.3|80
M8|Lagoon Nebula|EN|18|3.8|24|23|1|6.0|90
M9||GC|17|19.2|18|31|1|7.7|12
M10||GC|16|57.1|4|6|1|6.6|20
M11|Wild Duck Cluster|OC|18|51.1|6|16|1|6.3|14
M12||GC|16|47.2|1|57|1|6.7|16
M13|Hercules Cluster|GC|16|41.7|36|28|0|5.8|20
M14||GC|17|37.6|3|15|1|7.6|12
M15||GC|21|30.0|12|10|0|6.2|18
M16|Eagle Nebula|EN|18|18.8|13|47|1|6.0|35
M17|Omega Nebula|EN|18|20.8|16|11|1|6.0|11
M18||OC|18|19.9|17|8|1|6.9|9
M19||GC|17|2.6|26|16|1|6.8|17
M20|Trifid Nebula|EN|18|2.4|23|2|1|6.3|28
M21||OC|18|4.2|22|30|1|5.9|13
M22||GC|18|36.4|23|54|1|5.1|32
M23||OC|17|57.0|19|1|1|5.5|27
M24|Sagittarius Star Cloud|AST|18|17.8|18|29|1|4.6|90
M25||OC|18|31.8|19|7|1|4.6|32
M26||OC|18|45.2|9|23|1|8.0|15
M27|Dumbbell Nebula|PN|19|59.6|22|43|0|7.5|8
M28||GC|18|24.5|24|52|1|6.8|11
M29||OC|20|23.9|38|31|0|6.6|7
M30||GC|21|40.4|23|11|1|7.2|12
M31|Andromeda Galaxy|G|0|42.7|41|16|0|3.4|190
M32||G|0|42.7|40|52|0|8.1|8
M33|Triangulum Galaxy|G|1|33.9|30|39|0|5.7|70
M34||OC|2|42.0|42|47|0|5.5|35
M35||OC|6|9.0|24|20|0|5.3|28
M36||OC|5|36.3|34|8|0|6.3|12
M37||OC|5|52.4|32|33|0|6.2|24
M38||OC|5|28.7|35|51|0|7.4|21
M39||OC|21|32.2|48|26|0|4.6|32
M40|Winnecke 4|AST|12|22.4|58|5|0|8.4|1
M41||OC|6|46.0|20|46|1|4.5|38
M42|Orion Nebula|EN|5|35.4|5|27|1|4.0|85
M43|De Mairan's Nebula|EN|5|35.6|5|16|1|9.0|20
M44|Beehive Cluster|OC|8|40.1|19|59|0|3.7|95
M45|Pleiades|OC|3|47.0|24|7|0|1.6|110
M46||OC|7|41.8|14|49|1|6.1|27
M47||OC|7|36.6|14|30|1|4.4|30
M48||OC|8|13.7|5|48|1|5.8|54
M49||G|12|29.8|8|0|0|8.4|9
M50||OC|7|3.2|8|23|1|5.9|16
M51|Whirlpool Galaxy|G|13|29.9|47|12|0|8.4|11
M52||OC|23|24.2|61|35|0|6.9|13
M53||GC|13|12.9|18|10|0|7.6|13
M54||GC|18|55.1|30|29|1|7.6|12
M55||GC|19|40.0|30|58|1|6.3|19
M56||GC|19|16.6|30|11|0|8.3|9
M57|Ring Nebula|PN|18|53.6|33|2|0|8.8|3.8
M58||G|12|37.7|11|49|0|9.7|6
M59||G|12|42.0|11|39|0|9.6|5
M60||G|12|43.7|11|33|0|8.8|7
M61||G|12|21.9|4|28|0|9.7|6.5
M62||GC|17|1.2|30|7|1|6.5|15
M63|Sunflower Galaxy|G|13|15.8|42|2|0|8.6|12
M64|Black Eye Galaxy|G|12|56.7|21|41|0|8.5|10
M65||G|11|18.9|13|5|0|9.3|10
M66||G|11|20.2|12|59|0|8.9|9
M67||OC|8|51.4|11|49|0|6.1|30
M68||GC|12|39.5|26|45|1|7.8|12
M69||GC|18|31.4|32|21|1|7.6|10
M70||GC|18|43.2|32|18|1|7.9|8
M71||GC|19|53.8|18|47|0|8.2|7
M72||GC|20|53.5|12|32|1|9.2|6
M73||AST|20|59.0|12|38|1|9.0|3
M74||G|1|36.7|15|47|0|9.4|10
M75||GC|20|6.1|21|55|1|8.5|7
M76|Little Dumbbell|PN|1|42.3|51|35|0|10.1|2.7
M77||G|2|42.7|0|1|1|8.9|7
M78||RN|5|46.7|0|5|0|8.3|8
M79||GC|5|24.2|24|33|1|7.7|9
M80||GC|16|17.0|22|59|1|7.3|10
M81|Bode's Galaxy|G|9|55.6|69|4|0|6.9|27
M82|Cigar Galaxy|G|9|55.9|69|41|0|8.4|11
M83|Southern Pinwheel|G|13|37.0|29|52|1|7.5|13
M84||G|12|25.1|12|53|0|9.1|6
M85||G|12|25.4|18|11|0|9.1|7
M86||G|12|26.2|12|57|0|8.9|9
M87|Virgo A|G|12|30.8|12|24|0|8.6|8
M88||G|12|32.0|14|25|0|9.6|7
M89||G|12|35.7|12|33|0|9.8|5
M90||G|12|36.8|13|10|0|9.5|10
M91||G|12|35.4|14|30|0|10.2|5
M92||GC|17|17.1|43|8|0|6.4|14
M93||OC|7|44.6|23|52|1|6.0|22
M94||G|12|50.9|41|7|0|8.2|11
M95||G|10|44.0|11|42|0|9.7|7
M96||G|10|46.8|11|49|0|9.2|8
M97|Owl Nebula|PN|11|14.8|55|1|0|9.9|3.4
M98||G|12|13.8|14|54|0|10.1|10
M99||G|12|18.8|14|25|0|9.9|5
M100||G|12|22.9|15|49|0|9.3|7
M101|Pinwheel Galaxy|G|14|3.2|54|21|0|7.9|29
M102|Spindle (NGC 5866)|G|15|6.5|55|46|0|9.9|6
M103||OC|1|33.2|60|39|0|7.4|6
M104|Sombrero Galaxy|G|12|40.0|11|37|1|8.0|9
M105||G|10|47.8|12|35|0|9.3|5
M106||G|12|19.0|47|18|0|8.4|19
M107||GC|16|32.5|13|3|1|7.9|13
M108||G|11|11.5|55|40|0|10.0|8
M109||G|11|57.6|53|23|0|9.8|8
M110||G|0|40.4|41|41|0|8.5|17
NGC7000|North America Nebula|EN|20|59.3|44|32|0|4.0|120
NGC6992|Veil Nebula (east)|SNR|20|56.8|31|43|0|7.0|60
NGC2244|Rosette Nebula|EN|6|31.9|4|57|0|4.8|80
NGC869|Double Cluster|OC|2|20.0|57|8|0|3.7|60
NGC7293|Helix Nebula|PN|22|29.6|20|50|1|7.6|16
NGC253|Sculptor Galaxy|G|0|47.6|25|17|1|7.1|27
NGC7331|NGC 7331|G|22|37.1|34|25|0|9.5|10
NGC891|NGC 891|G|2|22.6|42|21|0|10.0|13
NGC4565|Needle Galaxy|G|12|36.3|25|59|0|9.6|16
NGC281|Pacman Nebula|EN|0|52.8|56|37|0|7.4|35
NGC6888|Crescent Nebula|EN|20|12.1|38|21|0|7.4|18
IC434|Horsehead Region|EN|5|41.0|2|28|1|7.3|60
IC5070|Pelican Nebula|EN|20|50.8|44|21|0|8.0|60
NGC1499|California Nebula|EN|4|3.3|36|25|0|5.0|160
IC1805|Heart Nebula|EN|2|32.7|61|27|0|6.5|60
IC1848|Soul Nebula|EN|2|51.4|60|25|0|6.5|60
NGC2024|Flame Nebula|EN|5|41.7|1|51|1|7.2|30
NGC2264|Cone / Christmas Tree|EN|6|41.1|9|53|0|3.9|20
NGC7635|Bubble Nebula|EN|23|20.7|61|12|0|10.0|15
"""

_S = """
Sirius|6|45.1|16|43|1|-1.46
Canopus|6|24.0|52|42|1|-0.74
Arcturus|14|15.7|19|11|0|-0.05
Vega|18|36.9|38|47|0|0.03
Capella|5|16.7|46|0|0|0.08
Rigel|5|14.5|8|12|1|0.13
Procyon|7|39.3|5|14|0|0.34
Betelgeuse|5|55.2|7|24|0|0.5
Altair|19|50.8|8|52|0|0.76
Aldebaran|4|35.9|16|31|0|0.85
Spica|13|25.2|11|10|1|0.97
Antares|16|29.4|26|26|1|1.06
Pollux|7|45.3|28|2|0|1.14
Fomalhaut|22|57.7|29|37|1|1.16
Deneb|20|41.4|45|17|0|1.25
Regulus|10|8.4|11|58|0|1.35
Castor|7|34.6|31|53|0|1.58
Bellatrix|5|25.1|6|21|0|1.64
Alnilam|5|36.2|1|12|1|1.69
Alioth|12|54.0|55|58|0|1.77
Dubhe|11|3.7|61|45|0|1.79
Mirfak|3|24.3|49|52|0|1.8
Alkaid|13|47.5|49|19|0|1.86
Polaris|2|31.8|89|16|0|1.98
Hamal|2|7.2|23|28|0|2.0
Alphard|9|27.6|8|40|1|2.0
Alpheratz|0|8.4|29|5|0|2.06
Algol|3|8.2|40|57|0|2.1
Denebola|11|49.1|14|34|0|2.1
Rasalhague|17|34.9|12|34|0|2.1
Kochab|14|50.7|74|9|0|2.1
Schedar|0|40.5|56|32|0|2.2
Sadr|20|22.2|40|15|0|2.2
Mizar|13|23.9|54|56|0|2.23
Enif|21|44.2|9|52|0|2.4
Markab|23|4.8|15|12|0|2.5
Albireo|19|30.7|27|58|0|3.1
"""

def _build():
    """Parse the Messier/NGC/IC and bright-star tables above into lists of dicts (id, name, kind, type, ra, dec in degrees, magnitude, size in arcminutes). Runs once when the module loads."""
    dso = []
    for line in _M.strip().splitlines():
        i, name, typ, rh, rm, dd, dm, neg, mag, size = line.split("|")
        dso.append({"id": i.replace("NGC", "NGC ").replace("IC", "IC ") if i[0] in "NI" else i,
                    "name": name or i, "kind": "dso", "dtype": typ,
                    "ra": _h(int(rh), float(rm)), "dec": _d(int(dd), float(dm), neg == "1"),
                    "mag": float(mag), "size": float(size)})
    stars = []
    for line in _S.strip().splitlines():
        n, rh, rm, dd, dm, neg, mag = line.split("|")
        stars.append({"id": n, "name": n, "kind": "star", "dtype": "star",
                      "ra": _h(int(rh), float(rm)), "dec": _d(int(dd), float(dm), neg == "1"),
                      "mag": float(mag), "size": 0.0})
    return dso, stars

DSO_OBJECTS, STARS = _build()


def _extend():
    """Add the bigger NGC/IC list (backend/catalog_ngc.json, built from OpenNGC) to the
    Messier list and showpieces above. Objects already present by id are skipped."""
    import json, os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog_ngc.json")
    try:
        with open(path, encoding="utf-8") as f:
            extra = json.load(f)
    except (OSError, ValueError):
        return
    have = {o["id"] for o in DSO_OBJECTS}
    for o in extra:
        if o["id"] not in have:
            DSO_OBJECTS.append(o)
            have.add(o["id"])


_extend()
