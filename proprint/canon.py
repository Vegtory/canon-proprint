"""Canon PRO-10S knowledge, measured from the installed Canon IJ driver (Raster2CanonIJS).

Valid quality levels per media were found by feeding test rasters to the driver's filter:
invalid combinations do NOT error, they silently fall back to a different print mode,
so we only offer the combinations the driver really honours.
Media marked art=True need a 30 mm "ArtPaper30" page size; otherwise the driver stops
the job with warning 008805.
"""
import re

QUALITY_LABELS = {0: "Highest", 5: "High", 10: "Standard", 15: "Fast"}
# Canon profile file names carry a quality digit (e.g. "GL1", "<SG> 1/2"): 1=Highest, 2=High, 3=Standard
QUALITY_DIGIT = {0: "1", 5: "2", 10: "3", 15: "3"}

SOURCE_LABELS = {7: "Rear Tray", 38: "Manual Feed (rear slot, fine art / thick media)"}

# code: (profile code in Canon ICC names, valid qualities, needs 30 mm art margins)
MEDIA = {
    51: ("PT", [0, 5, 10], False),    # Photo Paper Pro Platinum
    163: ("CR", [0, 5, 10], False),   # Photo Paper Pro Crystal Grade
    63: ("LU", [0, 5, 10], False),    # Photo Paper Pro Luster
    50: ("GL", [0, 5, 10], False),    # Photo Paper Plus Glossy II
    42: ("SG", [0, 5, 10], False),    # Photo Paper Plus Semi-gloss
    28: ("MP", [5, 10], False),       # Matte Photo Paper
    61: ("GD", [5], False),           # Other Glossy Paper
    64: ("GD", [5], True),            # Other Glossy Paper (Wide Margins)
    66: ("PMN", [5], True),           # Photo Paper Pro Premium Matte
    49: ("FB", [5, 10], True),        # Fine Art "Museum Etching"
    158: ("PFS", [5], True),          # Premium Fine Art Smooth
    169: ("PFR", [5], True),          # Premium Fine Art Rough
    58: ("FD", [5], True),            # Other Fine Art Paper 1
    59: ("FE", [5], True),            # Other Fine Art Paper 2
    45: (None, [5], True),            # Canvas
    0: (None, [5, 10, 15], False),    # Plain Paper
}
MEDIA_ORDER = [51, 163, 63, 50, 42, 28, 61, 64, 66, 49, 158, 169, 58, 59, 45, 0]


def default_source(media):
    return 38 if MEDIA[media][2] else 7


def is_art_size(name):
    return "ArtPaper30" in name or "_ART_30" in name


def size_allowed(media, page_name):
    if MEDIA[media][2]:
        return is_art_size(page_name)
    return True


def pick_profile_id(media, quality, ppd_profiles):
    """ppd_profiles: list of dicts {id, file, path, description}. Returns (id, entry)."""
    code = MEDIA[media][0]
    generic = next((p for p in ppd_profiles if "PRO-10S" not in p["file"]), ppd_profiles[0] if ppd_profiles else None)
    if not code:
        return (generic["id"], generic) if generic else (1, None)
    digit = QUALITY_DIGIT[quality]
    matches = []
    for p in ppd_profiles:
        m = re.search(r"series ([A-Z]+)(\d)\.icc$", p["file"])
        if m and m.group(1) == code:
            d = re.search(r">\s*([\d/]+)", p.get("description", ""))
            digits = d.group(1).split("/") if d else [m.group(2)]
            matches.append((digit in digits, p))
    for ok, p in matches:
        if ok:
            return p["id"], p
    if matches:
        return matches[0][1]["id"], matches[0][1]
    return (generic["id"], generic) if generic else (1, None)
