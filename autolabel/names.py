"""
Known home-village object names, used to snap noisy OCR text to a clean
class name ("Infemo Towr" -> "inferno_tower").

The list does not have to be complete: a name that matches nothing is kept
as-is (slugified) and flagged "unknown_name" in the record, so new buildings
from future updates still get collected - just add them here to clean up.
"""

KNOWN_NAMES = [
    # core
    "Town Hall", "Clan Castle", "Builder's Hut", "Wall",
    # defenses
    "Cannon", "Archer Tower", "Mortar", "Air Defense", "Wizard Tower",
    "Air Sweeper", "Hidden Tesla", "Bomb Tower", "X-Bow", "Inferno Tower",
    "Eagle Artillery", "Scattershot", "Spell Tower", "Monolith",
    "Multi-Archer Tower", "Ricochet Cannon", "Firespitter", "Multi-Gear Tower",
    "Firecracker Tower", "Spiky Tower", "Cake-a-Pult",
    # traps (only visible in your own village)
    "Bomb", "Spring Trap", "Giant Bomb", "Air Bomb", "Seeking Air Mine",
    "Skeleton Trap", "Tornado Trap", "Giga Bomb",
    # resources
    "Gold Mine", "Elixir Collector", "Dark Elixir Drill",
    "Gold Storage", "Elixir Storage", "Dark Elixir Storage",
    # army
    "Army Camp", "Barracks", "Dark Barracks", "Laboratory", "Spell Factory",
    "Dark Spell Factory", "Workshop", "Pet House", "Blacksmith", "Hero Hall",
    # heroes (standing on their altars / in the hero hall area)
    "Barbarian King", "Archer Queen", "Grand Warden", "Royal Champion",
    "Minion Prince",
]


def slug(name):
    out = []
    for ch in name.lower():
        if ch in "'’`":          # builder's -> builders
            continue
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "_":
            out.append("_")
    return "".join(out).strip("_")


KNOWN_SLUGS = {slug(n): n for n in KNOWN_NAMES}
