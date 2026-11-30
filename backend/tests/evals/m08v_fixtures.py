"""Fresh development cases with scripted vector ranks and separate relevance labels."""

from dataclasses import dataclass
import math

from tests.evals.adapters import FixtureEmbedding


@dataclass(frozen=True)
class Case:
    name: str
    question: str
    passages: tuple[tuple[str, str, str], ...]
    relevant: tuple[str, ...]

    @property
    def evidence(self):
        return {
            key: {"doc_id": source, "filename": f"{source}.pdf", "page": page, "text": text}
            for page, (key, source, text) in enumerate(self.passages, 1)
        }


def filler(source, label, count):
    return tuple((f"filler-{i}", source, f"{label} The operator initialed log section {i}.")
                 for i in range(1, count + 1))


CASES = (
    Case(
        "paraphrase", "Compare the kiln preheating duration from both sources.",
        (
            ("shop", "workshop", "The kiln preheating duration is eighteen minutes."),
            *filler("workshop", "Kiln preheating duration log.", 5),
            ("vendor", "supplier", "Allow twenty-two minutes for the ceramic oven to warm up."),
        ), ("shop", "vendor"),
    ),
    Case(
        "lexical-distractor", "Compare the rover battery endurance from both sources.",
        (
            ("shop", "trial-log", "Rover battery endurance was six hours."),
            *filler("trial-log", "Rover battery endurance trial.", 5),
            ("vendor", "datasheet", "The mobile platform runs eight hours on a charge."),
            ("index", "admin-notes", "The rover battery endurance worksheet was renamed in the filing index."),
        ), ("shop", "vendor"),
    ),
    Case(
        "short-comparison", "Compare torque.",
        (
            ("shop", "assembly", "Clamp torque is nine newton-metres."),
            *filler("assembly", "Clamp maintenance log.", 5),
            ("vendor", "service", "Clamp torque is fourteen newton-metres."),
        ), ("shop", "vendor"),
    ),
    Case(
        "same-document", "Contrast the warehouse humidity limits.",
        (
            ("rule-a", "storage", "Warehouse humidity limits allow a maximum of 48 percent."),
            *filler("storage", "Warehouse records archive.", 4),
            ("rule-b", "storage", "During storage, never exceed 55 percent relative humidity."),
            ("inspection", "inspections", "The warehouse safety inspection is monthly."),
        ), ("rule-a", "rule-b"),
    ),
    Case(
        "named-sources", "Compare riverside.pdf and hilltop.pdf.",
        (
            ("outside", "map", "The survey marker is brass."),
            ("river", "riverside", "The bird count was eleven at dawn."),
            ("hill", "hilltop", "The bird count was nineteen at dawn."),
        ), ("river", "hill"),
    ),
    Case(
        "exact-id", "Compare clamp settings for GH-281.",
        (
            ("prefix-only", "clamps", "Clamp settings GH-2810 use the blue dial."),
            *filler("clamps", "Clamp settings register.", 5),
            ("stock", "supply", "Clamp settings index shipped on Monday."),
            ("exact", "reference", "Use the green dial for clamp settings GH-281."),
        ), ("exact",),
    ),
    Case(
        "missing-id", "Compare filter settings for NM-919.",
        (
            ("near-code", "filters", "Filter settings for NM-9191 use the first insert."),
            *filler("filters", "Filter settings daily log.", 5),
            ("variant", "parts", "Filter settings are documented in the parts catalog."),
        ), (),
    ),
    Case(
        "lookup-control", "When does the delivery desk open?",
        (
            ("opening", "schedule", "The delivery desk opens at 8 a.m."),
            *filler("schedule", "Delivery desk weekly schedule.", 5),
            ("distractor", "returns", "Returns are arranged at the loading ramp."),
        ), ("opening",),
    ),
)


class OrderedVectors(FixtureEmbedding):
    """Synthetic scores by position. Vector construction sees neither text nor labels."""

    model_id = "m08v-position-cosine-dev"

    async def embed_page(self, text, position):
        similarity = 1 / (position + 1)
        return [similarity, math.sqrt(1 - similarity ** 2), *([0] * (self.dimensions - 2))]

    async def embed_query(self, text):
        return [1, *([0] * (self.dimensions - 1))]
